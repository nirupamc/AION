"""M12 manual playlist draft, ordering, exports, and Spotify reuse tests."""

from __future__ import annotations

import csv
import io

import pytest

from app.manual_playlists import (
    add_tracks,
    create_draft,
    delete_draft,
    export_csv,
    export_spotify,
    export_text,
    get_draft,
    remove_track,
    reorder,
    update_draft,
)
from app.models import MusicAccount, OAuthToken, PlaylistDraftExport, ProviderTrack, Track
from app.providers.base.models import ProviderPlaylistSummary


def _track(session, n: int, *, spotify: bool = True, session_id=None) -> Track:
    track = Track(canonical_title=f"Track {n}", duration_ms=180000 + n)
    session.add(track); session.flush()
    if spotify:
        session.add(ProviderTrack(track_id=track.id, session_id=session_id, provider="spotify", provider_track_id=f"sp-{n}", provider_uri=f"spotify:track:sp-{n}", provider_url=f"https://open.spotify.com/track/sp-{n}", raw_title=f"Track {n}", artist_display=f"Artist {n}", album_name=f"Album {n}"))
    session.commit()
    return track


def test_create_preserves_selection_order_and_deduplicates(session):
    tracks = [_track(session, n) for n in range(3)]
    draft = create_draft(session, name="Manual", description=None, track_ids=[tracks[2].id, tracks[0].id, tracks[2].id, tracks[1].id])
    detail = get_draft(session, draft.id)
    assert [x["track"]["track_id"] for x in detail["tracks"]] == [tracks[2].id, tracks[0].id, tracks[1].id]
    assert [x["position"] for x in detail["tracks"]] == [1, 2, 3]


def test_add_tracks_reports_duplicates_and_appends(session):
    a, b, c = [_track(session, n) for n in range(3)]
    draft = create_draft(session, name="Manual", description=None, track_ids=[a.id])
    result = add_tracks(session, draft.id, [a.id, c.id, b.id])
    assert result["added"] == 2
    assert result["skipped_duplicates"] == 1
    assert [x["track"]["track_id"] for x in result["playlist"]["tracks"]] == [a.id, c.id, b.id]


def test_remove_reindexes_without_gaps(session):
    tracks = [_track(session, n) for n in range(4)]
    draft = create_draft(session, name="Manual", description=None, track_ids=[t.id for t in tracks])
    detail = remove_track(session, draft.id, tracks[1].id)
    assert [x["position"] for x in detail["tracks"]] == [1, 2, 3]
    assert [x["track"]["track_id"] for x in detail["tracks"]] == [tracks[0].id, tracks[2].id, tracks[3].id]


def test_reorder_requires_exact_track_set(session):
    tracks = [_track(session, n) for n in range(3)]
    draft = create_draft(session, name="Manual", description=None, track_ids=[t.id for t in tracks])
    detail = reorder(session, draft.id, [tracks[2].id, tracks[0].id, tracks[1].id])
    assert [x["track"]["track_id"] for x in detail["tracks"]] == [tracks[2].id, tracks[0].id, tracks[1].id]
    with pytest.raises(ValueError):
        reorder(session, draft.id, [tracks[0].id])


def test_crud_and_cascade(session):
    track = _track(session, 1)
    draft = create_draft(session, name="Old", description=None, track_ids=[track.id])
    assert update_draft(session, draft.id, name="New", description="Description")["name"] == "New"
    assert delete_draft(session, draft.id)
    assert get_draft(session, draft.id) is None


def test_text_csv_json_metadata_without_transition_scores(session):
    track = _track(session, 1)
    draft = create_draft(session, name="Late Night", description="Dark picks", track_ids=[track.id])
    text = export_text(session, draft.id)
    assert "AION PLAYLIST" in text and "Artist 1 — Track 1" in text
    assert "transition" not in text.lower()
    rows = list(csv.DictReader(io.StringIO(export_csv(session, draft.id))))
    assert rows[0]["position"] == "1" and rows[0]["spotify_url"].endswith("sp-1")


@pytest.mark.asyncio
async def test_spotify_partial_export_preserves_order_and_history(session, monkeypatch):
    a, missing, c = _track(session, 1), _track(session, 2, spotify=False), _track(session, 3)
    draft = create_draft(session, name="Manual", description=None, track_ids=[c.id, missing.id, a.id])
    account = MusicAccount(provider="spotify", provider_user_id="user")
    session.add(account); session.flush()
    session.add(OAuthToken(account_id=account.id, access_token="secret-token", refresh_token="secret-refresh")); session.commit()
    captured = []

    class FakeProvider:
        def __init__(self, access_token):
            assert access_token == "secret-token"
        async def create_playlist(self, **kwargs):
            return ProviderPlaylistSummary(provider="spotify", provider_playlist_id="playlist-1", name=kwargs["name"], provider_url="https://open.spotify.com/playlist/playlist-1")
        async def add_playlist_items(self, playlist, *, provider_track_ids, position=None):
            captured.extend(provider_track_ids); return "snapshot"
        async def aclose(self): pass

    monkeypatch.setattr("app.providers.spotify.provider.SpotifyProvider", FakeProvider)
    result = await export_spotify(session, draft.id, playlist_name="Manual", description="", is_public=False)
    assert captured == ["sp-3", "sp-1"]
    assert result["exported_track_count"] == 2 and result["skipped_track_count"] == 1
    assert result["skipped_tracks"][0]["reason"] == "missing_spotify_mapping"
    assert "secret-token" not in str(result) and "secret-refresh" not in str(result)
    history = session.query(PlaylistDraftExport).filter_by(draft_id=draft.id).one()
    assert history.status == "partial" and history.exported_track_count == 2


def test_manual_playlist_api_crud(session):
    from datetime import datetime, timedelta, timezone
    import hashlib
    from fastapi.testclient import TestClient
    from app.main import app
    from app.models import Session as SessionModel

    raw = "manual-api-session"
    sess = SessionModel(
        token_hash=hashlib.sha256(raw.encode()).hexdigest(),
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    )
    session.add(sess)
    session.flush()
    tracks = [_track(session, n, session_id=sess.id) for n in range(2)]
    client = TestClient(app)
    client.cookies.set("aion_session", raw)
    response = client.post("/playlists/manual", json={"name": "API Manual", "track_ids": [tracks[1].id, tracks[0].id]})
    assert response.status_code == 200
    playlist = response.json()["playlist"]
    assert [x["track"]["track_id"] for x in playlist["tracks"]] == [tracks[1].id, tracks[0].id]
    assert client.get(f"/playlists/manual/{playlist['id']}/export/json").status_code == 200
