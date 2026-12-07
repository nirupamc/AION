"""Explicit one-time legacy claim and no-implicit-adoption tests."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth.claim_store import ClaimError, claim_legacy, create_claim
from app.main import app
from app.models import (
    LegacyClaim,
    MusicAccount,
    OAuthToken,
    PlaylistDraft,
    ProviderTrack,
    SavedFlow,
    Session as SessionModel,
    Track,
)


def _session(db, raw: str) -> SessionModel:
    sess = SessionModel(
        token_hash=hashlib.sha256(raw.encode()).hexdigest(),
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    )
    db.add(sess)
    db.flush()
    return sess


def _client(raw: str) -> TestClient:
    client = TestClient(app)
    client.cookies.set("aion_session", raw)
    return client


def _legacy_data(db):
    """Create the pre-session rows exactly as a legacy DB would hold them."""
    track = Track(canonical_title="Neru track")
    db.add(track)
    db.flush()
    db.add(
        ProviderTrack(
            track_id=track.id,
            session_id=None,
            provider="spotify",
            provider_track_id="legacy-sp-1",
            raw_title="Neru track",
        )
    )
    account = MusicAccount(
        provider="spotify",
        provider_user_id="neru-spotify",
        display_name="neru",
        session_id=None,
        is_active=True,
    )
    db.add(account)
    db.flush()
    db.add(
        OAuthToken(
            account_id=account.id,
            access_token="legacy-access",
            refresh_token="legacy-refresh",
            token_type="Bearer",
            scope="user-library-read",
        )
    )
    db.add(
        SavedFlow(
            name="Neru flow",
            target_track_count=1,
            energy_shape="maintain",
            session_id=None,
        )
    )
    db.add(PlaylistDraft(name="Neru draft", session_id=None))
    db.commit()
    return account, track


def test_new_session_cannot_auto_adopt_unassigned_account(session, monkeypatch):
    """Logging into an unowned Spotify account must not assign it implicitly."""
    raw = "brand-new-session"
    _session(session, raw)
    session.add(
        MusicAccount(
            provider="spotify",
            provider_user_id="legacy-user",
            display_name="Legacy",
            session_id=None,
            is_active=True,
        )
    )
    session.commit()

    async def fake_exchange(code, code_verifier):
        return {
            "access_token": "access",
            "refresh_token": "refresh",
            "expires_in": 3600,
            "scope": "s",
            "token_type": "Bearer",
        }

    class FakeProvider:
        async def get_current_user(self):
            return type(
                "U",
                (),
                {
                    "provider": "spotify",
                    "provider_user_id": "legacy-user",
                    "display_name": "Legacy",
                },
            )()

        async def aclose(self):
            pass

    monkeypatch.setattr("app.api.oauth.exchange_code", fake_exchange)
    monkeypatch.setattr("app.api.SpotifyProvider", lambda *a, **k: FakeProvider())

    client = _client(raw)
    state = client.get("/auth/spotify/login").json()["state"]
    r = client.get(
        "/auth/spotify/callback", params={"code": "abc", "state": state}
    )

    assert r.status_code == 409
    account = session.execute(
        select(MusicAccount).where(MusicAccount.provider_user_id == "legacy-user")
    ).scalar_one()
    assert account.session_id is None


def test_claim_assigns_only_unowned_rows_and_is_single_use(session):
    raw_owner = "original-aion-session"
    owner = _session(session, raw_owner)
    other = _session(session, "someone-else")
    session.commit()

    account, owned_track = _legacy_data(session)

    # Another session already owns a canonical track; the claim must not touch it.
    other_track = Track(canonical_title="Other user track")
    session.add(other_track)
    session.flush()
    session.add(
        ProviderTrack(
            track_id=other_track.id,
            session_id=other.id,
            provider="spotify",
            provider_track_id="other-sp-1",
        )
    )
    session.commit()

    _claim, raw_token = create_claim(session, ttl_minutes=60)

    client = _client(raw_owner)
    bad = client.post("/auth/claim/legacy", json={"token": "x" * 40})
    assert bad.status_code == 400

    ok = client.post("/auth/claim/legacy", json={"token": raw_token})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["accounts"] == 1
    assert body["provider_tracks"] == 1
    assert body["saved_flows"] == 1
    assert body["playlist_drafts"] == 1

    session.expire_all()
    assert session.get(MusicAccount, account.id).session_id == owner.id
    assert session.get(ProviderTrack, 1).session_id == owner.id
    assert (
        session.execute(
            select(ProviderTrack.session_id).where(
                ProviderTrack.provider_track_id == "other-sp-1"
            )
        ).scalar_one()
        == other.id
    )
    assert session.execute(
        select(SavedFlow.session_id).where(SavedFlow.name == "Neru flow")
    ).scalar_one() == owner.id
    assert session.execute(
        select(PlaylistDraft.session_id).where(
            PlaylistDraft.name == "Neru draft"
        )
    ).scalar_one() == owner.id

    # Existing OAuth secrets are preserved untouched.
    token = session.execute(select(OAuthToken)).scalar_one()
    assert token.access_token == "legacy-access"
    assert token.refresh_token == "legacy-refresh"

    # Exactly once.
    again = client.post("/auth/claim/legacy", json={"token": raw_token})
    assert again.status_code == 400

    # The other session cannot see the claimed library.
    other_client = _client("someone-else")
    assert other_client.get("/tracks").json()["total"] == 1


def test_expired_claim_token_is_rejected(session):
    raw = "expired-claim-session"
    owner = _session(session, raw)
    _legacy_data(session)

    _claim, raw_token = create_claim(session)
    claim = session.execute(select(LegacyClaim)).scalar_one()
    claim.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    session.commit()

    with pytest.raises(ClaimError, match="expired"):
        claim_legacy(session, raw_token=raw_token, session_id=owner.id)


def test_claim_without_legacy_data_is_refused(session):
    with pytest.raises(ClaimError, match="no legacy"):
        create_claim(session)
