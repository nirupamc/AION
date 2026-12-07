"""One-time, explicit ownership claim for pre-session AION data.

Existing rows created before browser sessions existed have a NULL
``session_id`` (music_accounts, provider_tracks, saved_flows,
playlist_drafts). A brand-new browser session must never adopt them
implicitly. Instead:

1. An operator runs ``python -m app.cli claim-token`` locally.
2. The CLI prints a high-entropy token once and stores only its hash.
3. The browser session that should own the legacy data POSTs that token to
   ``/auth/claim/legacy``.
4. The claim assigns *unowned* rows only, then is marked used.

Only aggregates are returned. No token is ever logged or persisted raw.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    LegacyClaim,
    MusicAccount,
    PlaylistDraft,
    ProviderTrack,
    SavedFlow,
)

CLAIM_TTL_MINUTES = 60


class ClaimError(ValueError):
    """Raised when a legacy claim cannot be created or consumed."""


def hash_claim_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode()).hexdigest()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def has_legacy_data(db: Session) -> bool:
    """Return True when any unowned legacy row still exists."""
    for model in (MusicAccount, ProviderTrack, SavedFlow, PlaylistDraft):
        exists = db.execute(
            select(model.id).where(model.session_id.is_(None)).limit(1)
        ).first()
        if exists is not None:
            return True
    return False


def legacy_counts(db: Session) -> dict[str, int]:
    """Aggregate unowned legacy rows. Never returns row contents."""
    return {
        "accounts": db.scalar(
            select(func.count(MusicAccount.id)).where(
                MusicAccount.session_id.is_(None)
            )
        )
        or 0,
        "provider_tracks": db.scalar(
            select(func.count(ProviderTrack.id)).where(
                ProviderTrack.session_id.is_(None)
            )
        )
        or 0,
        "saved_flows": db.scalar(
            select(func.count(SavedFlow.id)).where(SavedFlow.session_id.is_(None))
        )
        or 0,
        "playlist_drafts": db.scalar(
            select(func.count(PlaylistDraft.id)).where(
                PlaylistDraft.session_id.is_(None)
            )
        )
        or 0,
    }


def create_claim(
    db: Session, *, ttl_minutes: int = CLAIM_TTL_MINUTES
) -> tuple[LegacyClaim, str]:
    """Create a one-time claim and return ``(row, raw_token)``.

    The raw token is returned once to the caller and never persisted.
    """
    if not has_legacy_data(db):
        raise ClaimError("no legacy AION data to claim")

    raw_token = secrets.token_urlsafe(48)
    claim = LegacyClaim(
        token_hash=hash_claim_token(raw_token),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes),
    )
    db.add(claim)
    db.commit()
    db.refresh(claim)
    return claim, raw_token


def claim_legacy(db: Session, *, raw_token: str, session_id: int) -> dict[str, int]:
    """Consume a claim token and assign unowned rows to ``session_id``.

    Raises ``ClaimError`` for unknown, expired, or already-used tokens.
    """
    token_hash = hash_claim_token(raw_token)
    claim = db.execute(
        select(LegacyClaim).where(LegacyClaim.token_hash == token_hash)
    ).scalar_one_or_none()
    if claim is None:
        raise ClaimError("invalid claim token")

    now = datetime.now(timezone.utc)
    if claim.used_at is not None:
        raise ClaimError("claim token already used")
    if _as_utc(claim.expires_at) < now:
        raise ClaimError("claim token expired")

    counts: dict[str, int] = {}

    accounts = (
        db.execute(
            select(MusicAccount).where(MusicAccount.session_id.is_(None))
        )
        .scalars()
        .all()
    )
    for account in accounts:
        account.session_id = session_id
    counts["accounts"] = len(accounts)

    provider_tracks = (
        db.execute(
            select(ProviderTrack).where(ProviderTrack.session_id.is_(None))
        )
        .scalars()
        .all()
    )
    for provider_track in provider_tracks:
        provider_track.session_id = session_id
    counts["provider_tracks"] = len(provider_tracks)

    flows = (
        db.execute(select(SavedFlow).where(SavedFlow.session_id.is_(None)))
        .scalars()
        .all()
    )
    for flow in flows:
        flow.session_id = session_id
    counts["saved_flows"] = len(flows)

    drafts = (
        db.execute(
            select(PlaylistDraft).where(PlaylistDraft.session_id.is_(None))
        )
        .scalars()
        .all()
    )
    for draft in drafts:
        draft.session_id = session_id
    counts["playlist_drafts"] = len(drafts)

    claim.used_at = now
    claim.claimed_by_session_id = session_id
    db.commit()
    return counts
