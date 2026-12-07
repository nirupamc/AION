"""FastAPI HTTP routes.

M0 multi-user/browser isolation:
- Every route that accesses user data must receive a session via get_session.
- The /status endpoint returns only the current session's connected accounts.
- OAuth attempts are bound to the initiating session.
- All data queries scope to the session's MusicAccount.
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import state_store
from app.auth.deps import SessionRecord, get_session
from app.auth import upsert_account, upsert_token
from app.auth.claim_store import ClaimError, claim_legacy
from app.core.config import settings
from app.db import get_db
from app.models import (
    MusicAccount,
    OAuthToken,
    Playlist,
    PlaylistTrack,
    ProviderTrack,
    Track,
    TrackIdentifier,
    Session as DbSession,
)
from app.providers.base.errors import (
    ProviderAuthenticationError,
    ProviderPermissionError,
    ProviderRateLimitError,
    ProviderReauthRequiredError,
)
from app.providers.spotify import oauth
from app.providers.spotify.provider import SpotifyProvider
from app.tracks import (
    ImportStats,
    count_local_provider_tracks,
    import_provider_tracks,
    latest_local_saved_at,
)
from app.api import library as library_routes
from app.api import flows as flows_routes
from app.api import playlists as playlists_routes
from app.api import enrichment as enrichment_routes

from app.auth.deps import get_session as _get_session

log = logging.getLogger(__name__)

router = APIRouter()
router.include_router(library_routes.library_router)
router.include_router(flows_routes.flows_router)
router.include_router(playlists_routes.playlists_router)
router.include_router(enrichment_routes.enrichment_router)


# ---- auth ----

class LegacyClaimRequest(BaseModel):
    token: str = Field(..., min_length=16, max_length=512)


@router.post("/auth/claim/legacy")
def claim_legacy_data(
    req: LegacyClaimRequest,
    session_record: SessionRecord = Depends(get_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Consume a one-time legacy ownership token for this session.

    Only rows with a NULL ``session_id`` are assigned. Anything already
    owned by another session is never touched.
    """
    try:
        counts = claim_legacy(
            db, raw_token=req.token, session_id=session_record.id
        )
    except ClaimError as exc:
        raise HTTPException(400, str(exc)) from exc
    log.info(
        "legacy_claim completed session_id=%d accounts=%d provider_tracks=%d saved_flows=%d drafts=%d",
        session_record.id,
        counts["accounts"],
        counts["provider_tracks"],
        counts["saved_flows"],
        counts["playlist_drafts"],
    )
    return {"status": "claimed", **counts}


@router.get("/auth/spotify/login")
def spotify_login(
    session_record: SessionRecord = Depends(get_session),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    verifier, challenge = oauth.make_pkce_pair()
    state = secrets.token_urlsafe(24)
    state_store.put(db, state=state, code_verifier=verifier, session_id=session_record.id)
    db.commit()
    return {
        "authorization_url": oauth.build_authorization_url(
            state=state, code_challenge=challenge
        ),
        "state": state,
    }


@router.get("/auth/spotify/callback")
async def spotify_callback(
    code: str = Query(...),
    state: str = Query(...),
    db: Session = Depends(get_db),
) -> Any:
    result = state_store.pop(db, state)
    if result is None:
        raise HTTPException(400, "invalid or expired state")
    verifier, session_id = result

    try:
        token_payload = await oauth.exchange_code(code=code, code_verifier=verifier)
    except oauth.SpotifyOAuthError as e:
        raise HTTPException(400, f"token exchange failed: {e}") from e

    access_token = token_payload["access_token"]
    refresh_token = token_payload.get("refresh_token")
    expires_in = token_payload.get("expires_in")
    scope = token_payload.get("scope")
    token_type = token_payload.get("token_type", "Bearer")

    provider = SpotifyProvider(access_token=access_token)
    try:
        user = await provider.get_current_user()
    finally:
        await provider.aclose()

    try:
        account = upsert_account(
            db,
            provider=user.provider,
            provider_user_id=user.provider_user_id,
            display_name=user.display_name,
            session_id=session_id,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    upsert_token(
        db,
        account=account,
        access_token=access_token,
        refresh_token=refresh_token,
        token_type=token_type,
        scope=scope,
        expires_in=expires_in,
    )
    db.commit()

    # Production returns directly to the configured frontend.
    frontend_url = settings.frontend_url.split(",", 1)[0].strip().rstrip("/")
    if frontend_url:
        return RedirectResponse(url=frontend_url, status_code=303)
    return {
        "provider": user.provider,
        "provider_user_id": user.provider_user_id,
        "display_name": user.display_name,
    }


async def _refresh_spotify_token(db: Session, account: MusicAccount, token: OAuthToken) -> str:
    from app.auth import upsert_token

    if not token.refresh_token:
        raise ProviderReauthRequiredError("Reconnect Spotify")
    try:
        new_data = await oauth.refresh_tokens(refresh_token=token.refresh_token)
    except oauth.SpotifyOAuthError:
        raise ProviderReauthRequiredError("Reconnect Spotify")
    upsert_token(
        db,
        account=account,
        access_token=new_data["access_token"],
        refresh_token=new_data.get("refresh_token"),
        token_type=new_data.get("token_type", "Bearer"),
        scope=new_data.get("scope"),
        expires_in=new_data.get("expires_in"),
    )
    db.commit()
    return new_data["access_token"]


# ---- status / counts ----

@router.get("/status")
def status(
    session_record: SessionRecord = Depends(get_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    accounts = db.execute(
        select(MusicAccount).where(MusicAccount.session_id == session_record.id)
    ).scalars().all()

    session_track_ids = select(ProviderTrack.track_id).where(
        ProviderTrack.session_id == session_record.id
    ).distinct()
    track_total = db.scalar(
        select(func.count(Track.id)).where(Track.id.in_(session_track_ids))
    ) or 0
    provider_tracks = db.scalar(
        select(func.count(ProviderTrack.id)).where(
            ProviderTrack.session_id == session_record.id
        )
    ) or 0
    isrc_count = db.scalar(
        select(func.count(TrackIdentifier.id)).where(
            TrackIdentifier.identifier_type == "isrc",
            TrackIdentifier.track_id.in_(session_track_ids),
        )
    ) or 0
    playlists = db.scalar(
        select(func.count(Playlist.id)).join(
            MusicAccount, Playlist.owner_music_account_id == MusicAccount.id
        ).where(MusicAccount.session_id == session_record.id)
    ) or 0

    return {
        "connected_accounts": [
            {
                "id": a.id,
                "provider": a.provider,
                "provider_user_id": a.provider_user_id,
                "display_name": a.display_name,
                "is_active": a.is_active,
            }
            for a in accounts
        ],
        "tracks": track_total,
        "provider_tracks": provider_tracks,
        "isrc_identifiers": isrc_count,
        "playlists": playlists,
    }


# ---- liked songs import ----

@router.post("/import/liked-songs")
async def import_liked_songs(
    max_pages: int | None = Query(None, ge=1, le=2000),
    force: bool = Query(False),
    session_record: SessionRecord = Depends(get_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = db.execute(
        select(MusicAccount).where(
            MusicAccount.provider == "spotify",
            MusicAccount.session_id == session_record.id,
        )
    ).scalar_one_or_none()

    if account is None:
        raise HTTPException(404, "no connected spotify account for this session")

    token = db.execute(
        select(OAuthToken).where(OAuthToken.account_id == account.id)
    ).scalar_one_or_none()
    if token is None:
        raise HTTPException(400, "no token for account; reconnect")

    started = time.monotonic()
    provider = SpotifyProvider(access_token=token.access_token)
    try:
        try:
            remote_total, remote_latest_saved_at = await provider.peek_saved_tracks()
        except ProviderAuthenticationError as exc:
            try:
                new_access_token = await _refresh_spotify_token(db, account, token)
            except ProviderReauthRequiredError as reauth_exc:
                raise HTTPException(401, str(reauth_exc)) from reauth_exc
            provider = SpotifyProvider(access_token=new_access_token)
            remote_total, remote_latest_saved_at = await provider.peek_saved_tracks()
        except ProviderPermissionError as exc:
            raise HTTPException(
                403, f"spotify permission denied: {exc.message}"
            ) from exc
        except ProviderRateLimitError as exc:
            retry_after = exc.retry_after
            headers = {"Retry-After": str(int(retry_after or 1))} if retry_after else None
            raise HTTPException(
                429, f"spotify rate limited: {exc.message}", headers=headers
            ) from exc

        local_total = count_local_provider_tracks(
            db, provider="spotify", session_id=session_record.id
        )
        local_latest_saved_at = latest_local_saved_at(
            db, provider="spotify", session_id=session_record.id
        )

        if (
            not force
            and max_pages is None
            and local_total == remote_total
            and _saved_at_equals(local_latest_saved_at, remote_latest_saved_at)
        ):
            stats = ImportStats(
                local_total=local_total,
                remote_total=remote_total,
                short_circuited=True,
            )
            log.info(
                "import_liked_songs short_circuited local_total=%d remote_total=%d elapsed_ms=%.1f",
                local_total, remote_total,
                (time.monotonic() - started) * 1000,
            )
            return stats.as_dict()

        items: list = []
        pages_fetched = 0
        page_cap = max_pages if max_pages is not None else 10_000
        try:
            async for t in provider.iter_saved_tracks(limit=50):
                items.append(t)
                if len(items) % 50 == 0:
                    pages_fetched += 1
                if pages_fetched >= page_cap:
                    break
        except ProviderAuthenticationError as exc:
            try:
                new_access_token = await _refresh_spotify_token(db, account, token)
            except ProviderReauthRequiredError as reauth_exc:
                raise HTTPException(401, str(reauth_exc)) from reauth_exc
            provider = SpotifyProvider(access_token=new_access_token)
            async for t in provider.iter_saved_tracks(limit=50):
                items.append(t)
                if len(items) % 50 == 0:
                    pages_fetched += 1
                if pages_fetched >= page_cap:
                    break
        except ProviderPermissionError as exc:
            raise HTTPException(
                403, f"spotify permission denied: {exc.message}"
            ) from exc
        except ProviderRateLimitError as exc:
            retry_after = exc.retry_after
            headers = {"Retry-After": str(int(retry_after or 1))} if retry_after else None
            raise HTTPException(
                429, f"spotify rate limited: {exc.message}", headers=headers
            ) from exc

        stats = import_provider_tracks(
            db, items, session_id=session_record.id
        )
        stats.pages_fetched = pages_fetched
        stats.remote_total = remote_total
        stats.local_total = local_total
        log.info(
            "import_liked_songs completed fetched=%d created=%d existing=%d pages=%d elapsed_ms=%.1f",
            stats.fetched, stats.provider_tracks_created,
            stats.provider_tracks_existing, stats.pages_fetched,
            (time.monotonic() - started) * 1000,
        )
    finally:
        await provider.aclose()
    return stats.as_dict()


def _saved_at_equals(a: Any, b: Any) -> bool:
    """Compare two saved_at values, tolerating timezone / naive mismatches."""
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    a_n = _to_naive_utc(a)
    b_n = _to_naive_utc(b)
    if a_n is None or b_n is None:
        return False
    return a_n == b_n


def _to_naive_utc(value: Any) -> Optional[Any]:
    if value is None:
        return None
    tz = getattr(value, "tzinfo", None)
    if tz is not None:
        try:
            from datetime import timezone
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        except Exception:
            return None
    return value


def _to_iso(value: Any) -> Optional[str]:
    if isinstance(value, str):
        return value
    iso = getattr(value, "isoformat", None)
    if callable(iso):
        try:
            return iso()
        except Exception:
            return None
    return None


# ---- disposable test playlist (for the reality probe) ----

@router.post("/probe/playlist")
async def probe_create_playlist(
    session_record: SessionRecord = Depends(get_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    account = db.execute(
        select(MusicAccount).where(
            MusicAccount.provider == "spotify",
            MusicAccount.session_id == session_record.id,
        )
    ).scalar_one_or_none()

    if account is None:
        raise HTTPException(404, "no connected spotify account for this session")

    token = db.execute(
        select(OAuthToken).where(OAuthToken.account_id == account.id)
    ).scalar_one_or_none()
    if token is None:
        raise HTTPException(400, "no token for account; reconnect")

    provider = SpotifyProvider(access_token=token.access_token)
    try:
        try:
            summary = await provider.create_playlist(
                name="Music Intelligence M0 Test",
                description="Disposable test playlist created by the M0 reality probe.",
                is_public=False,
            )
        except ProviderAuthenticationError as exc:
            try:
                new_access_token = await _refresh_spotify_token(db, account, token)
            except ProviderReauthRequiredError as reauth_exc:
                raise HTTPException(401, str(reauth_exc)) from reauth_exc
            provider = SpotifyProvider(access_token=new_access_token)
            summary = await provider.create_playlist(
                name="Music Intelligence M0 Test",
                description="Disposable test playlist created by the M0 reality probe.",
                is_public=False,
            )
        except ProviderPermissionError as exc:
            raise HTTPException(
                403, f"spotify permission denied: {exc.message}"
            ) from exc
        except ProviderRateLimitError as exc:
            retry_after = exc.retry_after
            headers = {"Retry-After": str(int(retry_after or 1))} if retry_after else None
            raise HTTPException(
                429, f"spotify rate limited: {exc.message}", headers=headers
            ) from exc

        spotify_ids = [
            pid
            for (pid,) in db.execute(
                select(ProviderTrack.provider_track_id)
                .where(
                    ProviderTrack.provider == "spotify",
                    ProviderTrack.session_id == session_record.id,
                )
                .limit(3)
            ).all()
        ]
        snapshot = ""
        if spotify_ids:
            from app.providers.base.models import PlaylistRef

            try:
                snapshot = await provider.add_playlist_items(
                    PlaylistRef(
                        provider="spotify",
                        provider_playlist_id=summary.provider_playlist_id,
                    ),
                    provider_track_ids=spotify_ids,
                )
            except ProviderAuthenticationError as exc:
                try:
                    new_access_token = await _refresh_spotify_token(db, account, token)
                except ProviderReauthRequiredError as reauth_exc:
                    raise HTTPException(401, str(reauth_exc)) from reauth_exc
                provider = SpotifyProvider(access_token=new_access_token)
                snapshot = await provider.add_playlist_items(
                    PlaylistRef(
                        provider="spotify",
                        provider_playlist_id=summary.provider_playlist_id,
                    ),
                    provider_track_ids=spotify_ids,
                )
            except ProviderPermissionError as exc:
                raise HTTPException(
                    403, f"spotify permission denied: {exc.message}"
                ) from exc
            except ProviderRateLimitError as exc:
                retry_after = exc.retry_after
                headers = {"Retry-After": str(int(retry_after or 1))} if retry_after else None
                raise HTTPException(
                    429, f"spotify rate limited: {exc.message}", headers=headers
                ) from exc
    finally:
        await provider.aclose()

    return {
        "created_playlist": {
            "id": summary.provider_playlist_id,
            "name": summary.name,
            "url": summary.provider_url,
        },
        "added_tracks": spotify_ids,
        "snapshot_id": snapshot,
    }


