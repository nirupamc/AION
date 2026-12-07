"""Tests for anonymous browser sessions and per-session data isolation."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import MusicAccount, OAuthToken, OAuthAttempt, Session as SessionModel, SavedFlow, PlaylistDraft
from app.auth.deps import _hash_token


def _make_session(db, raw_token: str) -> SessionModel:
    sess = SessionModel(
        token_hash=_hash_token(raw_token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    )
    db.add(sess)
    db.flush()
    return sess


def test_new_browser_gets_session():
    client = TestClient(app)
    r = client.get("/status")
    assert r.status_code == 200
    assert client.cookies.get("aion_session")


def test_same_browser_retains_session():
    client = TestClient(app)
    client.get("/status")
    token = client.cookies.get("aion_session")
    client.get("/status")
    assert client.cookies.get("aion_session") == token


def test_expired_session_is_rejected(session):
    raw = "expired-token"
    sess = _make_session(session, raw)
    session.commit()
    sess.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
    session.commit()

    client = TestClient(app)
    client.cookies.set("aion_session", raw)
    r = client.get("/status")
    assert r.status_code == 200
    new_token = r.cookies.get("aion_session")
    assert new_token is not None and new_token != raw


def test_session_token_not_exposed():
    client = TestClient(app)
    r = client.get("/status")
    assert "aion_session" not in r.text
    # raw token value must not appear
    token = client.cookies.get("aion_session")
    assert token not in r.text


def test_oauth_state_bound_to_session(session):
    raw = "oauth-session-token"
    sess = _make_session(session, raw)
    session.commit()

    client = TestClient(app)
    client.cookies.set("aion_session", raw)
    r = client.get("/auth/spotify/login")
    assert r.status_code == 200
    state = r.json()["state"]

    attempt = session.execute(
        select(OAuthAttempt).where(OAuthAttempt.state == state)
    ).scalar_one_or_none()
    assert attempt is not None
    assert attempt.session_id == sess.id


def test_oauth_state_one_time(session):
    from app.auth import state_store

    raw = "one-time-session"
    sess = _make_session(session, raw)
    session.commit()

    client = TestClient(app)
    client.cookies.set("aion_session", raw)
    r = client.get("/auth/spotify/login")
    state = r.json()["state"]

    first = state_store.pop(session, state)
    assert first is not None
    assert state_store.pop(session, state) is None


def test_oauth_state_expired(session):
    from app.auth import state_store

    raw = "expired-oauth-session"
    sess = _make_session(session, raw)
    session.commit()

    attempt = OAuthAttempt(
        state="expired-state-value",
        code_verifier="verifier",
        session_id=sess.id,
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    session.add(attempt)
    session.commit()

    assert state_store.pop(session, "expired-state-value") is None


def test_concurrent_oauth_attempts_do_not_interfere(session):
    raw_a = "concurrent-a"
    raw_b = "concurrent-b"
    sess_a = _make_session(session, raw_a)
    sess_b = _make_session(session, raw_b)
    session.commit()

    client_a = TestClient(app)
    client_b = TestClient(app)
    client_a.cookies.set("aion_session", raw_a)
    client_b.cookies.set("aion_session", raw_b)

    state_a = client_a.get("/auth/spotify/login").json()["state"]
    state_b = client_b.get("/auth/spotify/login").json()["state"]
    assert state_a != state_b

    from app.auth import state_store

    res_a = state_store.pop(session, state_a)
    res_b = state_store.pop(session, state_b)
    assert res_a is not None and res_a[1] == sess_a.id
    assert res_b is not None and res_b[1] == sess_b.id


def test_callback_associates_account_with_initiating_session(session, monkeypatch):
    raw = "callback-session"
    sess = _make_session(session, raw)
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
                "U", (), {"provider": "spotify", "provider_user_id": "sp-cb-1", "display_name": "CB"}
            )()

        async def aclose(self):
            pass

    monkeypatch.setattr("app.api.oauth.exchange_code", fake_exchange)
    monkeypatch.setattr("app.api.SpotifyProvider", lambda *a, **k: FakeProvider())

    client = TestClient(app)
    client.cookies.set("aion_session", raw)
    state = client.get("/auth/spotify/login").json()["state"]

    r = client.get("/auth/spotify/callback", params={"code": "abc", "state": state})
    assert r.status_code in (200, 303)

    acct = session.execute(
        select(MusicAccount).where(MusicAccount.provider_user_id == "sp-cb-1")
    ).scalar_one_or_none()
    assert acct is not None
    assert acct.session_id == sess.id


def test_callback_cannot_hijack_another_session(session, monkeypatch):
    raw_a = "hijack-a"
    raw_b = "hijack-b"
    sess_a = _make_session(session, raw_a)
    sess_b = _make_session(session, raw_b)
    # pre-existing account owned by session B
    existing = MusicAccount(
        provider="spotify",
        provider_user_id="sp-hijack",
        display_name="OwnedByB",
        session_id=sess_b.id,
        is_active=True,
    )
    session.add(existing)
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
                "U", (), {"provider": "spotify", "provider_user_id": "sp-hijack", "display_name": "OwnedByB"}
            )()

        async def aclose(self):
            pass

    monkeypatch.setattr("app.api.oauth.exchange_code", fake_exchange)
    monkeypatch.setattr("app.api.SpotifyProvider", lambda *a, **k: FakeProvider())

    client = TestClient(app)
    client.cookies.set("aion_session", raw_a)
    state = client.get("/auth/spotify/login").json()["state"]

    r = client.get("/auth/spotify/callback", params={"code": "abc", "state": state})
    assert r.status_code == 409


def test_status_scoped_to_session(session):
    raw_a = "status-a"
    raw_b = "status-b"
    sess_a = _make_session(session, raw_a)
    sess_b = _make_session(session, raw_b)
    session.add(MusicAccount(provider="spotify", provider_user_id="user-a", display_name="A", session_id=sess_a.id, is_active=True))
    session.add(MusicAccount(provider="spotify", provider_user_id="user-b", display_name="B", session_id=sess_b.id, is_active=True))
    session.commit()

    client_a = TestClient(app)
    client_b = TestClient(app)
    client_a.cookies.set("aion_session", raw_a)
    client_b.cookies.set("aion_session", raw_b)

    sa = client_a.get("/status").json()["connected_accounts"]
    sb = client_b.get("/status").json()["connected_accounts"]
    assert [a["provider_user_id"] for a in sa] == ["user-a"]
    assert [a["provider_user_id"] for a in sb] == ["user-b"]


def test_browser_a_cannot_modify_browser_b_flow(session):
    raw_a = "flow-a"
    raw_b = "flow-b"
    sess_a = _make_session(session, raw_a)
    sess_b = _make_session(session, raw_b)
    flow = SavedFlow(name="B flow", session_id=sess_b.id, target_track_count=1, energy_shape="maintain")
    session.add(flow)
    session.commit()
    fid = flow.id

    client_a = TestClient(app)
    client_a.cookies.set("aion_session", raw_a)
    r = client_a.get(f"/flows/{fid}")
    assert r.status_code == 404
    r = client_a.delete(f"/flows/{fid}")
    assert r.status_code == 404


def test_browser_a_cannot_modify_browser_b_draft(session):
    raw_a = "draft-a"
    raw_b = "draft-b"
    sess_a = _make_session(session, raw_a)
    sess_b = _make_session(session, raw_b)
    draft = PlaylistDraft(name="B draft", session_id=sess_b.id)
    session.add(draft)
    session.commit()
    did = draft.id

    client_a = TestClient(app)
    client_a.cookies.set("aion_session", raw_a)
    r = client_a.get(f"/playlists/manual/{did}")
    assert r.status_code == 404


def test_export_to_other_session_account_fails(session):
    raw_a = "export-a"
    sess_a = _make_session(session, raw_a)
    # no account for A
    session.commit()

    client_a = TestClient(app)
    client_a.cookies.set("aion_session", raw_a)
    # create a flow owned by A with a track id that exists? Use 1
    r = client_a.post("/flows", json={
        "name": "A flow", "flow_response": {"sequence": [], "energy_shape": "maintain", "target_track_count": 0}, "request_params": {"target_track_count": 0, "energy_shape": "maintain"}
    })
    assert r.status_code == 200
    fid = r.json()["id"]
    r2 = client_a.post(f"/flows/{fid}/export/spotify", json={"playlist_name": "X"})
    assert r2.status_code in (400, 404, 500)
