"""Tests for the shared enrichment batch runner (CLI + Modal entrypoint).

Every provider interaction is faked; no network calls are made.
"""

from __future__ import annotations

import inspect
from datetime import datetime, timezone

import httpx
import pytest

from app.enrichment import EnrichmentResult
from app.enrichment import runner
from app.models import ProviderTrack, Track, TrackAttribute, TrackIdentifier


class FakeSource:
    """Provider stub returning a scripted list of results."""

    name = "soundcharts"

    def __init__(self, results):
        self._results = list(results)
        self.queries = []

    async def lookup(self, query):
        self.queries.append(query)
        return self._results.pop(0)


class RecordingSessionFactory:
    def __init__(self, session):
        self._session = session
        self.closed = False

    def __call__(self):
        outer = self

        class _Proxy:
            def __getattr__(self, name):
                return getattr(outer._session, name)

            def close(self):
                outer.closed = True

        return _Proxy()


def _seed(session, n: int = 1, *, isrc: str | None = "USUM71119189") -> Track:
    track = Track(canonical_title=f"Track {n}")
    session.add(track)
    session.flush()
    session.add(
        ProviderTrack(
            track_id=track.id,
            provider="spotify",
            provider_track_id=f"sp-{n}",
            raw_title=f"Track {n}",
            artist_display=f"Artist {n}",
            duration_ms=180000 + n,
            raw_metadata='{"artists": [{"name": "Artist %d"}]}' % n,
        )
    )
    if isrc:
        session.add(
            TrackIdentifier(
                track_id=track.id,
                identifier_type="isrc",
                identifier_value=isrc,
            )
        )
    session.commit()
    return track


def _matched(track_id: int, **overrides) -> EnrichmentResult:
    """A matched provider result (track_id is carried by the query, not the result)."""
    values = dict(
        source="soundcharts",
        status="matched",
        tempo_bpm=126.82,
        musical_key="F# minor",
        time_signature=4,
        energy=0.68,
        danceability=0.69,
        valence=0.97,
        confidence=None,
        match_evidence={"observed_at": datetime.now(timezone.utc)},
    )
    values.update(overrides)
    return EnrichmentResult(**values)


def test_source_is_required():
    with pytest.raises(ValueError, match="source is required"):
        import asyncio

        asyncio.run(runner.run_enrichment_batch(source_name=""))


def test_unknown_source_is_rejected():
    with pytest.raises(runner.UnsupportedEnrichmentSource):
        import asyncio

        asyncio.run(runner.run_enrichment_batch(source_name="acousticbrainz"))


def test_runner_defaults_and_bounds():
    params = inspect.signature(runner.run_enrichment_batch).parameters
    assert params["limit"].default == 25
    assert params["force"].default is False
    assert runner.MAX_LIMIT == 500

    assert runner.normalize_limit(25) == 25
    with pytest.raises(ValueError):
        runner.normalize_limit(0)
    with pytest.raises(ValueError):
        runner.normalize_limit(501)
    with pytest.raises(ValueError):
        runner.normalize_limit("many")


def test_missing_credentials_report_blocked_without_network(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "", raising=False)

    def _explode(*args, **kwargs):
        raise AssertionError("provider must not be constructed when unconfigured")

    monkeypatch.setattr(runner, "SoundchartsEnrichmentSource", _explode)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts", session_factory=runner.get_session_factory()
        )
    )
    assert result["status"] == "blocked"
    assert "SOUNDCHARTS_CLIENT_ID" in result["missing_env_vars"]
    assert "duration_ms" in result


def test_default_limit_is_applied_and_summary_is_structured(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1)
    source = FakeSource([_matched(1)])

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=source,
        )
    )

    assert result["status"] == "ok"
    assert result["source"] == "soundcharts"
    assert result["limit"] == 25
    assert result["force"] is False
    assert result["queried"] == 1
    assert result["matched"] == 1
    assert result["no_match"] == 0
    assert result["error"] == 0
    assert result["persisted_tracks"] == 1
    assert result["attributes_inserted"] == 6
    assert result["attribute_present"]["bpm_present"] == 1
    assert result["attribute_present"]["energy_present"] == 1
    assert result["error_breakdown"] == {}

    rows = session.query(TrackAttribute).all()
    assert {r.attribute_type for r in rows} >= {"tempo_bpm", "musical_key", "energy"}
    assert all(r.source_name == "soundcharts" for r in rows)


def test_dry_run_makes_no_calls_and_writes_nothing(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1)

    def _explode(*args, **kwargs):
        raise AssertionError("dry run must not look up or persist")

    monkeypatch.setattr(runner, "persist_enrichment", _explode)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            dry_run=True,
            session_factory=runner.get_session_factory(),
        )
    )
    assert result["status"] == "dry_run"
    assert result["to_query"] == 1
    assert result["rows_in_scope"] == 1
    assert session.query(TrackAttribute).count() == 0


def test_provider_errors_are_not_collapsed_into_no_match(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1)
    source = FakeSource(
        [
            EnrichmentResult(
                source="soundcharts",
                status="error",
                error_type="plan_permission",
                error="403 plan does not include by-isrc",
                http_status=403,
            )
        ]
    )

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=source,
        )
    )
    assert result["error"] == 1
    assert result["no_match"] == 0
    assert result["matched"] == 0
    assert result["error_breakdown"] == {"plan_permission": 1}
    assert result["error_samples"][0]["http_status"] == 403
    assert result["attributes_inserted"] == 0


def test_partial_failure_still_persists_matches(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1, isrc="AAAA11111111")
    _seed(session, 2, isrc="BBBB22222222")
    source = FakeSource(
        [
            _matched(1),
            EnrichmentResult(
                source="soundcharts",
                status="error",
                error_type="rate_limit",
                http_status=429,
            ),
        ]
    )

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=source,
        )
    )
    assert result["queried"] == 2
    assert result["matched"] == 1
    assert result["error"] == 1
    assert result["persisted_tracks"] == 1
    assert result["error_breakdown"] == {"rate_limit": 1}
    assert session.query(TrackAttribute).count() > 0


def test_already_enriched_tracks_are_skipped_unless_forced(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1)

    import asyncio

    first = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=FakeSource([_matched(1)]),
        )
    )
    assert first["attributes_inserted"] > 0

    second = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=FakeSource([]),
        )
    )
    assert second["skipped_already_enriched"] == 1
    assert second["to_query"] == 0
    assert second["queried"] == 0

    third = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            force=True,
            session_factory=runner.get_session_factory(),
            source=FakeSource([_matched(1)]),
        )
    )
    assert third["to_query"] == 1
    assert third["attributes_inserted"] == 0
    assert third["attributes_updated"] == 6


def test_session_is_always_closed(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1)
    factory = RecordingSessionFactory(session)

    import asyncio

    asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts", session_factory=factory, source=FakeSource([_matched(1)])
        )
    )
    assert factory.closed is True


def test_no_provider_http_calls_in_tests(session, monkeypatch):
    """Injected sources must not touch httpx at all."""
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1)

    def _explode(*args, **kwargs):
        raise AssertionError("no HTTP client should be constructed")

    monkeypatch.setattr(httpx, "AsyncClient", _explode)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=FakeSource([_matched(1)]),
        )
    )
    assert result["matched"] == 1


def test_empty_library_returns_zeroes(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=FakeSource([]),
        )
    )
    assert result["status"] == "ok"
    assert result["rows_in_scope"] == 0
    assert result["queried"] == 0
    assert result["attributes_inserted"] == 0


# ---------------------------------------------------------------------------
# Phase 1 regression tests
# ---------------------------------------------------------------------------


def _seed_tracks(session, n, *, enriched_count=0, source="soundcharts", version="m4c-soundcharts-v1"):
    from datetime import datetime, timedelta, timezone

    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(n):
        t = Track(canonical_title=f"Track {i}")
        session.add(t)
        session.flush()
        session.add(
            ProviderTrack(
                track_id=t.id,
                provider="spotify",
                provider_track_id=f"sp-{i}",
                raw_title=f"Track {i}",
                artist_display=f"Artist {i}",
                duration_ms=180000 + i,
                raw_metadata='{"artists": [{"name": "Artist %d"}]}' % i,
                saved_at=base + timedelta(days=i),
            )
        )
    session.commit()

    if enriched_count:
        newest_pts = (
            session.query(ProviderTrack)
            .order_by(ProviderTrack.saved_at.desc().nullslast(), ProviderTrack.id.desc())
            .limit(enriched_count)
            .all()
        )
        for pt in newest_pts:
            session.add(
                TrackAttribute(
                    track_id=pt.track_id,
                    attribute_type="tempo_bpm",
                    value_json="120.0",
                    source_type="catalog_api",
                    source_name=source,
                    analysis_version=version,
                    is_current=True,
                )
            )
        session.commit()


def test_batch_progresses_past_already_enriched_tracks(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed_tracks(session, 40, enriched_count=25)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            limit=25,
            dry_run=True,
            session_factory=runner.get_session_factory(),
            source=FakeSource([]),
        )
    )

    assert result["status"] == "dry_run"
    assert result["skipped_already_enriched"] == 25
    assert result["to_query"] == 15
    assert result["rows_in_scope"] == 40


def test_batch_empty_library_returns_zero_candidates_phase1(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            limit=25,
            dry_run=True,
            session_factory=runner.get_session_factory(),
            source=FakeSource([]),
        )
    )
    assert result["rows_in_scope"] == 0
    assert result["skipped_already_enriched"] == 0
    assert result["to_query"] == 0


def test_batch_all_enriched_returns_zero_candidates(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed_tracks(session, 10, enriched_count=10)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            limit=25,
            dry_run=True,
            session_factory=runner.get_session_factory(),
            source=FakeSource([]),
        )
    )
    assert result["to_query"] == 0
    assert result["skipped_already_enriched"] == 10


def test_batch_fewer_eligible_than_limit(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed_tracks(session, 10, enriched_count=3)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            limit=25,
            dry_run=True,
            session_factory=runner.get_session_factory(),
            source=FakeSource([]),
        )
    )
    assert result["skipped_already_enriched"] == 3
    assert result["to_query"] == 7


def test_batch_more_eligible_than_limit(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed_tracks(session, 40, enriched_count=0)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            limit=10,
            dry_run=True,
            session_factory=runner.get_session_factory(),
            source=FakeSource([]),
        )
    )
    assert result["to_query"] == 10
    assert result["rows_in_scope"] == 40


def test_batch_force_marks_enriched_tracks_eligible(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed_tracks(session, 40, enriched_count=25)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            limit=25,
            force=True,
            dry_run=True,
            session_factory=runner.get_session_factory(),
            source=FakeSource([]),
        )
    )
    assert result["force"] is True
    assert result["to_query"] == 25
    assert result["skipped_already_enriched"] == 0


def test_batch_candidate_ordering_is_deterministic(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed_tracks(session, 40, enriched_count=25)

    class NoMatchSource:
        name = "soundcharts"

        def __init__(self):
            self.queries = []

        async def lookup(self, query):
            self.queries.append(query)
            return EnrichmentResult(source="soundcharts", status="no_match")

    source = NoMatchSource()
    import asyncio

    asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            limit=25,
            dry_run=False,
            session_factory=runner.get_session_factory(),
            source=source,
        )
    )
    queried_ids = [q.track_id for q in source.queries]
    assert len(queried_ids) == 15
    assert queried_ids == sorted(queried_ids, reverse=True)


def test_candidate_dedupes_canonical_track_with_multiple_provider_rows(session):
    track = Track(canonical_title="Dup")
    session.add(track)
    session.flush()
    session.add(ProviderTrack(track_id=track.id, provider="spotify", provider_track_id="a", raw_title="Dup"))
    session.add(ProviderTrack(track_id=track.id, provider="spotify", provider_track_id="b", raw_title="Dup"))
    session.commit()

    rows, candidates, skipped = runner._build_candidates(
        session,
        source_name="getsongbpm",
        limit=25,
        force=True,
        analysis_version="m4b-getsongbpm-v1",
    )
    assert len(candidates) == 1
    assert candidates[0][0].track_id == track.id


def test_candidate_two_distinct_tracks_produce_two_candidates(session):
    t1 = Track(canonical_title="One")
    t2 = Track(canonical_title="Two")
    session.add_all([t1, t2])
    session.flush()
    session.add(ProviderTrack(track_id=t1.id, provider="spotify", provider_track_id="a", raw_title="One"))
    session.add(ProviderTrack(track_id=t2.id, provider="spotify", provider_track_id="b", raw_title="Two"))
    session.commit()

    rows, candidates, skipped = runner._build_candidates(
        session,
        source_name="getsongbpm",
        limit=25,
        force=True,
        analysis_version="m4b-getsongbpm-v1",
    )
    assert len(candidates) == 2
    assert {c[0].track_id for c in candidates} == {t1.id, t2.id}


def test_candidate_dedup_prefers_richer_metadata(session):
    track = Track(canonical_title="Dup")
    session.add(track)
    session.flush()
    from datetime import datetime, timedelta, timezone

    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    session.add(
        ProviderTrack(
            track_id=track.id,
            provider="spotify",
            provider_track_id="sparse",
            raw_title=None,
            artist_display=None,
            duration_ms=None,
            saved_at=base + timedelta(days=1),
        )
    )
    session.add(
        ProviderTrack(
            track_id=track.id,
            provider="spotify",
            provider_track_id="rich",
            raw_title="Better Title",
            artist_display="Better Artist",
            duration_ms=200000,
            saved_at=base,
        )
    )
    session.commit()

    rows, candidates, skipped = runner._build_candidates(
        session,
        source_name="getsongbpm",
        limit=25,
        force=True,
        analysis_version="m4b-getsongbpm-v1",
    )
    assert len(candidates) == 1
    assert candidates[0][1].title == "Better Title"


def test_candidate_dedup_across_providers(session):
    track = Track(canonical_title="Dup")
    session.add(track)
    session.flush()
    session.add(ProviderTrack(track_id=track.id, provider="spotify", provider_track_id="a", raw_title="Dup"))
    session.add(ProviderTrack(track_id=track.id, provider="soundcharts", provider_track_id="b", raw_title="Dup"))
    session.commit()

    rows, candidates, skipped = runner._build_candidates(
        session,
        source_name="getsongbpm",
        limit=25,
        force=True,
        analysis_version="m4b-getsongbpm-v1",
    )
    assert len(candidates) == 1


def test_persisted_tracks_zero_when_match_has_no_attributes(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1)

    class EmptyMatchSource:
        name = "soundcharts"

        async def lookup(self, query):
            return EnrichmentResult(source="soundcharts", status="matched")

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=EmptyMatchSource(),
        )
    )
    assert result["matched"] == 1
    assert result["persisted_tracks"] == 0
    assert result["attributes_inserted"] == 0
    assert result["attributes_updated"] == 0
    assert session.query(TrackAttribute).count() == 0


def test_persisted_tracks_one_when_attributes_inserted(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=FakeSource([_matched(1)]),
        )
    )
    assert result["matched"] == 1
    assert result["persisted_tracks"] == 1
    assert result["attributes_inserted"] == 6
    assert session.query(TrackAttribute).count() == 6


def test_persisted_tracks_one_when_attributes_updated(session, monkeypatch):
    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)
    _seed(session, 1)

    import asyncio

    asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=FakeSource([_matched(1)]),
        )
    )
    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            force=True,
            session_factory=runner.get_session_factory(),
            source=FakeSource([_matched(1)]),
        )
    )
    assert result["persisted_tracks"] == 1
    assert result["attributes_inserted"] == 0
    assert result["attributes_updated"] == 6


def test_persisted_tracks_zero_on_persistence_error(session, monkeypatch):
    from sqlalchemy import text
    from datetime import datetime, timezone

    monkeypatch.setattr(runner.settings, "soundcharts_client_id", "id", raising=False)
    monkeypatch.setattr(runner.settings, "soundcharts_client_secret", "secret", raising=False)

    now = datetime.now(timezone.utc).isoformat()
    session.execute(
        text(
            "INSERT INTO provider_tracks (track_id, provider, provider_track_id, raw_title, imported_at) "
            "VALUES (999, 'spotify', 'ghost', 'Ghost', :now)"
        ),
        {"now": now},
    )
    session.commit()

    class GhostSource:
        name = "soundcharts"

        async def lookup(self, query):
            return _matched(1)

    import asyncio

    result = asyncio.run(
        runner.run_enrichment_batch(
            source_name="soundcharts",
            session_factory=runner.get_session_factory(),
            source=GhostSource(),
        )
    )
    assert result["matched"] == 1
    assert result["persisted_tracks"] == 0
    assert result["persist_errors"] == 1
    assert session.query(TrackAttribute).count() == 0


def test_artists_preserve_comma_in_structured_metadata():
    pt = ProviderTrack(
        track_id=1,
        provider="spotify",
        provider_track_id="x",
        raw_title="September",
        artist_display="Earth, Wind & Fire",
        raw_metadata='{"artists": [{"name": "Earth, Wind & Fire"}]}',
    )
    assert runner.artists_from_provider_track(pt) == ["Earth, Wind & Fire"]


def test_artists_parses_multiple_structured_artists():
    pt = ProviderTrack(
        track_id=1,
        provider="spotify",
        provider_track_id="x",
        raw_title="T",
        raw_metadata='{"artists": [{"name": "A"}, {"name": "B"}]}',
    )
    assert runner.artists_from_provider_track(pt) == ["A", "B"]


def test_artists_falls_back_to_artist_display():
    pt = ProviderTrack(
        track_id=1,
        provider="spotify",
        provider_track_id="x",
        raw_title="T",
        artist_display="A, B",
        raw_metadata=None,
    )
    assert runner.artists_from_provider_track(pt) == ["A", "B"]


def test_artists_handles_malformed_metadata():
    pt = ProviderTrack(
        track_id=1,
        provider="spotify",
        provider_track_id="x",
        raw_title="T",
        artist_display="Fallback",
        raw_metadata="{not json",
    )
    assert runner.artists_from_provider_track(pt) == ["Fallback"]


def test_artists_empty_when_no_metadata():
    pt = ProviderTrack(
        track_id=1,
        provider="spotify",
        provider_track_id="x",
        raw_title="T",
    )
    assert runner.artists_from_provider_track(pt) == []
