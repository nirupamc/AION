"""Tests for the read-only GET /enrichment/status endpoint."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app
from app.models import ProviderTrack, Session as SessionModel, Track, TrackAttribute

_TEST_RAW = "enrichment-status-session"


def _test_session(session) -> SessionModel:
    token_hash = hashlib.sha256(_TEST_RAW.encode()).hexdigest()
    existing = session.query(SessionModel).filter_by(token_hash=token_hash).one_or_none()
    if existing is not None:
        return existing
    sess = SessionModel(
        token_hash=token_hash,
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    )
    session.add(sess)
    session.flush()
    session.commit()
    return sess


def _client() -> TestClient:
    c = TestClient(app)
    c.cookies.set("aion_session", _TEST_RAW)
    return c


def _track(session, name: str) -> Track:
    sess = _test_session(session)
    track = Track(canonical_title=name)
    session.add(track)
    session.flush()
    session.add(
        ProviderTrack(
            track_id=track.id,
            session_id=sess.id,
            provider="spotify",
            provider_track_id=f"pt-{name}",
        )
    )
    session.flush()
    session.commit()
    return track


def _attr(
    session,
    track: Track,
    attribute_type: str,
    value: str,
    *,
    source: str = "soundcharts",
    version: str = "m4c-soundcharts-v1",
    observed_at: datetime | None = None,
) -> TrackAttribute:
    row = TrackAttribute(
        track_id=track.id,
        attribute_type=attribute_type,
        value_json=value,
        source_type="catalog_api",
        source_name=source,
        analysis_version=version,
        observed_at=observed_at or datetime.now(timezone.utc),
        is_current=True,
    )
    session.add(row)
    session.commit()
    return row


def test_status_is_get_only(session):
    client = _client()
    assert client.post("/enrichment/status").status_code == 405


def test_status_empty_database_returns_zeroes(session):
    body = _client().get("/enrichment/status").json()

    assert body["total_tracks"] == 0
    assert body["attribute_rows"] == 0
    assert body["tracks_with_any_attribute"] == 0
    assert body["enriched_tracks"] == 0
    assert body["coverage"] == 0.0
    assert body["by_source"] == []
    assert body["latest_observed_at"] is None
    # Zero-data results must still enumerate every persisted attribute type.
    assert set(body["distinct_tracks_by_attribute"]) >= {
        "tempo_bpm",
        "musical_key",
        "energy",
        "danceability",
        "valence",
        "acousticness",
        "loudness_db",
    }
    assert all(value == 0 for value in body["distinct_tracks_by_attribute"].values())


def test_status_reports_distinct_track_coverage(session):
    first = _track(session, "One")
    second = _track(session, "Two")
    _track(session, "Three")  # intentionally unenriched

    _attr(session, first, "tempo_bpm", "126.82")
    _attr(session, first, "musical_key", '"F# minor"')
    _attr(session, first, "energy", "0.68")
    _attr(session, second, "tempo_bpm", "90.0", source="getsongbpm", version="m4b-getsongbpm-v1")

    body = _client().get("/enrichment/status").json()

    assert body["total_tracks"] == 3
    assert body["attribute_rows"] == 4
    assert body["enriched_tracks"] == 2
    assert body["coverage"] == round(2 / 3, 4)
    assert body["distinct_tracks_by_attribute"]["tempo_bpm"] == 2
    assert body["distinct_tracks_by_attribute"]["energy"] == 1
    assert body["distinct_tracks_by_attribute"]["valence"] == 0
    assert body["attribute_rows_by_type"]["tempo_bpm"] == 2
    assert body["latest_observed_at"] is not None

    sources = {row["source_name"]: row for row in body["by_source"]}
    assert sources["soundcharts"]["attribute_rows"] == 3
    assert sources["soundcharts"]["distinct_tracks"] == 1
    assert sources["getsongbpm"]["attribute_rows"] == 1


def test_status_counts_distinct_tracks_not_rows(session):
    track = _track(session, "One")
    _attr(session, track, "tempo_bpm", "120.0", source="soundcharts")
    _attr(session, track, "tempo_bpm", "121.0", source="getsongbpm", version="m4b-getsongbpm-v1")

    body = _client().get("/enrichment/status").json()
    assert body["attribute_rows_by_type"]["tempo_bpm"] == 2
    assert body["distinct_tracks_by_attribute"]["tempo_bpm"] == 1
    assert body["enriched_tracks"] == 1


def test_derived_attributes_are_not_reported_as_persisted(session):
    body = _client().get("/enrichment/status").json()

    for derived in ("mood", "vibe", "camelot", "set_role"):
        assert derived not in body["distinct_tracks_by_attribute"]
        assert derived not in body["attribute_rows_by_type"]
    assert body["derived_attributes"]["computed_at_read_time"] == [
        "mood",
        "vibe",
        "camelot",
        "set_role",
    ]
    assert "read time" in body["derived_attributes"]["note"]
    assert body["coverage_definition"].startswith("distinct canonical tracks with a tempo_bpm")
