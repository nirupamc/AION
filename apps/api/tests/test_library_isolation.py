"""Two independent browser sessions must never see or modify each other's library."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import (
    MusicAccount,
    OAuthToken,
    ProviderTrack,
    Session as SessionModel,
    Track,
)
from app.providers.base.models import (
    ArtistRef,
    ProviderAlbumRef,
    ProviderTrack as IncomingProviderTrack,
)
from app.tracks import import_provider_tracks


def _session(db, raw: str) -> SessionModel:
    sess = SessionModel(
        token_hash=hashlib.sha256(raw.encode()).hexdigest(),
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    )
    db.add(sess)
    db.flush()
    return sess


def _incoming(spotify_id: str, title: str) -> IncomingProviderTrack:
    return IncomingProviderTrack(
        provider="spotify",
        provider_track_id=spotify_id,
        title=title,
        artists=[ArtistRef(provider_artist_id="a1", name="Artist")],
        album=ProviderAlbumRef(
            provider_album_id="al1", name="Album", image_url=None
        ),
        duration_ms=200000,
        isrc=None,
        provider_uri=f"spotify:track:{spotify_id}",
        provider_url=f"https://open.spotify.com/track/{spotify_id}",
    )


@pytest.fixture
def two_browsers(session):
    raw_a = "isolation-a"
    raw_b = "isolation-b"
    sess_a = _session(session, raw_a)
    sess_b = _session(session, raw_b)
    session.add(
        MusicAccount(
            provider="spotify",
            provider_user_id="spotify-user-a",
            display_name="A",
            session_id=sess_a.id,
            is_active=True,
        )
    )
    session.add(
        MusicAccount(
            provider="spotify",
            provider_user_id="spotify-user-b",
            display_name="B",
            session_id=sess_b.id,
            is_active=True,
        )
    )
    session.commit()

    import_provider_tracks(
        session,
        [_incoming("a-1", "A one"), _incoming("a-2", "A two")],
        session_id=sess_a.id,
    )
    import_provider_tracks(
        session,
        [_incoming("b-1", "B one")],
        session_id=sess_b.id,
    )

    client_a = TestClient(app)
    client_a.cookies.set("aion_session", raw_a)
    client_b = TestClient(app)
    client_b.cookies.set("aion_session", raw_b)
    return client_a, client_b, sess_a, sess_b


def test_tracks_and_counts_are_isolated(two_browsers):
    client_a, client_b, _, _ = two_browsers

    a = client_a.get("/tracks").json()
    b = client_b.get("/tracks").json()

    assert a["total"] == 2
    assert {item["provider_track_id"] for item in a["items"]} == {"a-1", "a-2"}
    assert b["total"] == 1
    assert {item["provider_track_id"] for item in b["items"]} == {"b-1"}

    summary_a = client_a.get("/library/summary").json()
    summary_b = client_b.get("/library/summary").json()
    assert summary_a["provider_occurrences"] == 2
    assert summary_b["provider_occurrences"] == 1


def test_detail_and_analytics_are_isolated(two_browsers, session):
    client_a, client_b, sess_a, sess_b = two_browsers

    a_track_id = session.execute(
        select(ProviderTrack.track_id).where(ProviderTrack.session_id == sess_a.id)
    ).scalars().first()

    # A can read its own track detail; B must get 404.
    assert client_a.get(f"/tracks/{a_track_id}").status_code == 200
    assert client_b.get(f"/tracks/{a_track_id}").status_code == 404

    dna_a = client_a.get("/library/dna").json()
    dna_b = client_b.get("/library/dna").json()
    assert dna_a["filtered_tracks"] == 2
    assert dna_b["filtered_tracks"] == 1


def test_same_spotify_track_has_shared_canonical_metadata_but_separate_membership(
    two_browsers, session
):
    client_a, client_b, sess_a, sess_b = two_browsers

    # B imports a track A already has.
    import_provider_tracks(
        session, [_incoming("a-1", "A one")], session_id=sess_b.id
    )

    a_rows = session.execute(
        select(ProviderTrack).where(ProviderTrack.session_id == sess_a.id)
    ).scalars().all()
    b_rows = session.execute(
        select(ProviderTrack).where(ProviderTrack.session_id == sess_b.id)
    ).scalars().all()

    a_row = next(r for r in a_rows if r.provider_track_id == "a-1")
    b_row = next(r for r in b_rows if r.provider_track_id == "a-1")
    # Same canonical Track, separate membership rows.
    assert a_row.track_id == b_row.track_id
    assert a_row.id != b_row.id
    assert client_a.get("/tracks").json()["total"] == 2
    assert client_b.get("/tracks").json()["total"] == 2


def test_cross_session_manual_playlist_add_is_rejected(two_browsers, session):
    client_a, client_b, sess_a, sess_b = two_browsers

    b_track_id = session.execute(
        select(ProviderTrack.track_id).where(ProviderTrack.session_id == sess_b.id)
    ).scalars().first()

    created = client_a.post(
        "/playlists/manual", json={"name": "A only", "track_ids": []}
    )
    assert created.status_code == 200
    draft_id = created.json()["playlist"]["id"]
    draft = created.json()["playlist"]
    assert draft["track_count"] == 0

    # B's track id is unknown to A.
    r = client_a.post(
        f"/playlists/manual/{draft_id}/tracks", json={"track_ids": [b_track_id]}
    )
    assert r.status_code == 400


def test_import_does_not_overwrite_other_sessions_membership(two_browsers, session):
    _, _, sess_a, sess_b = two_browsers

    a_ids_before = set(
        session.execute(
            select(ProviderTrack.id).where(
                ProviderTrack.provider_track_id == "a-1",
                ProviderTrack.session_id == sess_a.id,
            )
        ).scalars().all()
    )

    # Re-importing the same Spotify track for B must not move or replace A's
    # row: each session keeps its own membership row for the shared Track.
    import_provider_tracks(session, [_incoming("a-1", "A one")], session_id=sess_b.id)

    a_ids_after = set(
        session.execute(
            select(ProviderTrack.id).where(
                ProviderTrack.provider_track_id == "a-1",
                ProviderTrack.session_id == sess_a.id,
            )
        ).scalars().all()
    )
    b_ids = set(
        session.execute(
            select(ProviderTrack.id).where(
                ProviderTrack.provider_track_id == "a-1",
                ProviderTrack.session_id == sess_b.id,
            )
        ).scalars().all()
    )

    assert a_ids_before == a_ids_after
    assert a_ids_before.isdisjoint(b_ids)
    assert len(b_ids) == 1
