"""Reusable enrichment batch runner.

This module is the single implementation of a bounded library-enrichment run.
Both the operator CLI (``python -m app.cli enrich-library``) and the manually
invoked Modal function (``modal_app.py::enrich``) call
:func:`run_enrichment_batch`; there is no second copy of the lookup/persistence
logic.

The runner never performs network I/O itself. Provider traffic happens inside
the injected/selected :class:`~app.enrichment.EnrichmentSource`, exactly as it
did before this module existed.
"""

from __future__ import annotations

import json
import time
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.db import get_session_factory
from app.enrichment import EnrichmentQuery
from app.enrichment.persistence import already_enriched, persist_enrichment
from app.enrichment.sources.getsongbpm import GetSongBPMEnrichmentSource
from app.enrichment.sources.soundcharts import SoundchartsEnrichmentSource
from app.models import ProviderTrack, TrackIdentifier

DEFAULT_LIMIT = 25
MAX_LIMIT = 500
ALLOWED_SOURCES: tuple[str, ...] = ("soundcharts", "getsongbpm")

class UnsupportedEnrichmentSource(ValueError):
    """Raised when a caller requests a provider that is not wired."""


class EnrichmentSourceNotConfigured(RuntimeError):
    """Raised when the selected provider is missing required credentials."""

    def __init__(self, source_name: str, missing_env_vars: list[str]) -> None:
        self.source_name = source_name
        self.missing_env_vars = list(missing_env_vars)
        super().__init__(
            f"{source_name} is not configured; missing {', '.join(self.missing_env_vars)}"
        )


def normalize_limit(limit: Any) -> int:
    """Validate a batch size and return it as an int.

    Bounds are 1..MAX_LIMIT so a single invocation stays a bounded batch.
    """
    try:
        value = int(limit)
    except (TypeError, ValueError):
        raise ValueError(f"limit must be an integer between 1 and {MAX_LIMIT}") from None
    if value < 1 or value > MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")
    return value


def normalize_source_name(source_name: Optional[str]) -> str:
    """Require an explicit, known provider. There is deliberately no default."""
    if source_name is None or not str(source_name).strip():
        raise ValueError(
            "enrichment source is required; pass one of: " + ", ".join(ALLOWED_SOURCES)
        )
    name = str(source_name).strip().lower()
    if name not in ALLOWED_SOURCES:
        raise UnsupportedEnrichmentSource(
            f"unsupported enrichment source '{name}'; expected one of: "
            + ", ".join(ALLOWED_SOURCES)
        )
    return name


def resolve_source(source_name: str) -> tuple[Any, str, str]:
    """Build the configured provider adapter for ``source_name``.

    Returns ``(source, source_type, analysis_version)``. Raises
    :class:`EnrichmentSourceNotConfigured` before any network I/O when
    credentials are absent.
    """
    name = normalize_source_name(source_name)
    if name == "soundcharts":
        missing = [
            env
            for env, value in (
                ("SOUNDCHARTS_CLIENT_ID", settings.soundcharts_client_id),
                ("SOUNDCHARTS_CLIENT_SECRET", settings.soundcharts_client_secret),
            )
            if not value
        ]
        if missing:
            raise EnrichmentSourceNotConfigured(name, missing)
        source = SoundchartsEnrichmentSource(
            client_id=settings.soundcharts_client_id,
            client_secret=settings.soundcharts_client_secret,
        )
        return source, "catalog_api", settings.soundcharts_analysis_version

    if not settings.getsongbpm_ready:
        raise EnrichmentSourceNotConfigured(name, ["GETSONGBPM_API_KEY"])
    source = GetSongBPMEnrichmentSource(api_key=settings.getsongbpm_api_key)
    return source, "catalog_api", settings.getsongbpm_analysis_version


def artists_from_provider_track(pt: ProviderTrack) -> list[str]:
    """Best-effort artist name list from a ProviderTrack row.

    Structured metadata (``raw_metadata.artists``) is preferred because it
    preserves artist names that themselves contain commas, such as
    "Earth, Wind & Fire". ``artist_display`` is a comma-joined string and is
    only used as a fallback when structured metadata is absent or unusable.
    """
    if pt.raw_metadata:
        try:
            data = json.loads(pt.raw_metadata)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            artists = data.get("artists") or []
            names = [
                a.get("name")
                for a in artists
                if isinstance(a, dict) and a.get("name")
            ]
            names = [str(n).strip() for n in names if str(n).strip()]
            if names:
                return names

    if pt.artist_display:
        names = [a.strip() for a in pt.artist_display.split(",") if a.strip()]
        if names:
            return names
    return []


def _empty_present_counts() -> dict[str, int]:
    return {
        "bpm_present": 0,
        "key_present": 0,
        "both_present": 0,
        "time_signature_present": 0,
        "energy_present": 0,
        "danceability_present": 0,
        "valence_present": 0,
        "acousticness_present": 0,
        "instrumentalness_present": 0,
        "liveness_present": 0,
        "loudness_present": 0,
        "speechiness_present": 0,
    }


def _count_present(present: dict[str, int], result: Any) -> None:
    """Increment per-attribute presence counters for one provider result."""
    if result.tempo_bpm is not None:
        present["bpm_present"] += 1
    if result.musical_key is not None:
        present["key_present"] += 1
    if result.tempo_bpm is not None and result.musical_key is not None:
        present["both_present"] += 1
    for attr, key in (
        ("time_signature", "time_signature_present"),
        ("energy", "energy_present"),
        ("danceability", "danceability_present"),
        ("valence", "valence_present"),
        ("acousticness", "acousticness_present"),
        ("instrumentalness", "instrumentalness_present"),
        ("liveness", "liveness_present"),
        ("loudness_db", "loudness_present"),
        ("speechiness", "speechiness_present"),
    ):
        if getattr(result, attr, None) is not None:
            present[key] += 1


def _provider_track_score(pt: ProviderTrack) -> tuple[int, int, int, int, float, int]:
    """Deterministic quality score for choosing one ProviderTrack per Track.

    Higher is better. Structured metadata and completeness win over newer-but-
    sparser rows; ties break on newer ``saved_at`` then higher ``id``.
    """
    return (
        1 if (pt.raw_title or "").strip() else 0,
        1 if (pt.artist_display or "").strip() else 0,
        1 if pt.duration_ms is not None else 0,
        1 if pt.raw_metadata else 0,
        float(pt.saved_at.timestamp()) if getattr(pt.saved_at, "timestamp", None) else 0.0,
        int(pt.id or 0),
    )


def _build_candidates(
    db: Session,
    *,
    source_name: str,
    limit: int,
    force: bool,
    analysis_version: str,
) -> tuple[list[ProviderTrack], list[tuple[ProviderTrack, EnrichmentQuery]], int]:
    """Select up to ``limit`` eligible canonical tracks and build lookup queries.

    Selection is deterministic (newest ProviderTrack first, then id) and
    paginated so a bounded run can progress past already-enriched tracks
    instead of re-selecting them forever. Each canonical Track is represented
    at most once, using the highest-scoring ProviderTrack row for its metadata.

    ``rows`` in the return value is the list of ProviderTrack rows actually
    scanned (possibly more than ``limit`` when skipping enriched tracks).
    """
    best_by_track: dict[int, ProviderTrack] = {}
    track_order: list[int] = []
    scanned: list[ProviderTrack] = []

    enriched_cache: dict[int, bool] = {}

    def is_enriched(track_id: int) -> bool:
        if track_id not in enriched_cache:
            enriched_cache[track_id] = already_enriched(
                db,
                track_id=track_id,
                source_name=source_name,
                analysis_version=analysis_version,
            )
        return enriched_cache[track_id]

    page_size = max(limit, 100)
    offset = 0
    has_more = True
    while has_more:
        page = db.execute(
            select(ProviderTrack)
            .order_by(ProviderTrack.saved_at.desc().nullslast(), ProviderTrack.id.desc())
            .offset(offset)
            .limit(page_size)
        ).scalars().all()
        if not page:
            has_more = False
            break
        offset += len(page)
        has_more = len(page) == page_size

        for pt in page:
            scanned.append(pt)
            tid = pt.track_id
            if tid not in best_by_track:
                best_by_track[tid] = pt
                track_order.append(tid)
            elif _provider_track_score(pt) > _provider_track_score(best_by_track[tid]):
                best_by_track[tid] = pt

        # Stop scanning once enough eligible tracks have been found.
        eligible_so_far = 0
        for tid in track_order:
            if force or not is_enriched(tid):
                eligible_so_far += 1
                if eligible_so_far >= limit:
                    break
        if eligible_so_far >= limit:
            has_more = False

    # Choose the eligible tracks (up to ``limit``), in deterministic order.
    selected_tids: list[int] = []
    skipped = 0
    for tid in track_order:
        if len(selected_tids) >= limit:
            break
        if (not force) and is_enriched(tid):
            skipped += 1
            continue
        selected_tids.append(tid)

    # Preload ISRCs for the selected tracks in one query (Soundcharts only).
    isrc_by_track: dict[int, str] = {}
    if source_name == "soundcharts" and selected_tids:
        isrc_rows = db.execute(
            select(TrackIdentifier.track_id, TrackIdentifier.identifier_value).where(
                TrackIdentifier.track_id.in_(selected_tids),
                TrackIdentifier.identifier_type == "isrc",
            )
        ).all()
        isrc_by_track = {tid: val for tid, val in isrc_rows}

    candidates: list[tuple[ProviderTrack, EnrichmentQuery]] = []
    for tid in selected_tids:
        pt = best_by_track[tid]
        candidates.append(
            (
                pt,
                EnrichmentQuery(
                    track_id=pt.track_id,
                    isrc=isrc_by_track.get(pt.track_id),
                    title=pt.raw_title,
                    artists=artists_from_provider_track(pt),
                    duration_ms=pt.duration_ms,
                ),
            )
        )

    return scanned, candidates, skipped



async def run_enrichment_batch(
    *,
    source_name: Optional[str],
    limit: Any = DEFAULT_LIMIT,
    force: bool = False,
    dry_run: bool = False,
    session_factory: Optional[sessionmaker[Session]] = None,
    source: Any = None,
) -> dict[str, Any]:
    """Run one bounded enrichment batch and return a structured summary.

    Args:
        source_name: Explicit provider name (``soundcharts`` or ``getsongbpm``).
            There is no default provider.
        limit: Batch size, 1..MAX_LIMIT.
        force: Re-query tracks already enriched for this source/version.
        dry_run: Build the plan and skip all provider calls and writes.
        session_factory: Optional injectable SQLAlchemy session factory (tests).
        source: Optional pre-built provider adapter (tests). When omitted the
            adapter is resolved from configuration.

    Returns:
        A JSON-serialisable summary. ``status`` is ``ok``, ``dry_run`` or
        ``blocked``. Provider failures are counted separately from
        ``no_match`` and broken down by ``error_type``.

    The caller owns the process-wide engine; this function opens exactly one
    session and always closes it.
    """
    started = time.monotonic()
    name = normalize_source_name(source_name)
    batch_limit = normalize_limit(limit)
    force = bool(force)

    summary: dict[str, Any] = {
        "status": "ok",
        "source": name,
        "limit": batch_limit,
        "force": force,
        "dry_run": bool(dry_run),
    }

    if source is None:
        try:
            source, source_type, analysis_version = resolve_source(name)
        except EnrichmentSourceNotConfigured as exc:
            summary.update(
                {
                    "status": "blocked",
                    "blocked_reason": str(exc),
                    "missing_env_vars": exc.missing_env_vars,
                    "duration_ms": round((time.monotonic() - started) * 1000, 1),
                }
            )
            return summary
    else:
        source_type = "catalog_api"
        analysis_version = (
            settings.soundcharts_analysis_version
            if name == "soundcharts"
            else settings.getsongbpm_analysis_version
        )

    summary["source_type"] = source_type
    summary["analysis_version"] = analysis_version

    factory = session_factory or get_session_factory()
    db = factory()
    try:
        rows, candidates, skipped = _build_candidates(
            db,
            source_name=name,
            limit=batch_limit,
            force=force,
            analysis_version=analysis_version,
        )
        summary.update(
            {
                "rows_in_scope": len(rows),
                "skipped_already_enriched": skipped,
                "to_query": len(candidates),
            }
        )

        if dry_run:
            summary["status"] = "dry_run"
            summary["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
            return summary

        counts = {
            "queried": 0,
            "matched": 0,
            "no_match": 0,
            "ambiguous": 0,
            "error": 0,
            "deferred": 0,
        }
        present = _empty_present_counts()
        error_breakdown: dict[str, int] = {}
        error_samples: list[dict[str, Any]] = []
        attributes_inserted = 0
        attributes_updated = 0
        persisted_tracks = 0
        persist_errors = 0

        for pt, query in candidates:
            result = await source.lookup(query)
            counts["queried"] += 1
            counts[result.status] = counts.get(result.status, 0) + 1
            _count_present(present, result)

            if result.status == "error":
                # Keep provider failures distinguishable; never fold into no_match.
                error_type = str(result.error_type or "unexpected_error")
                error_breakdown[error_type] = error_breakdown.get(error_type, 0) + 1
                if len(error_samples) < 10:
                    error_samples.append(
                        {
                            "track_id": pt.track_id,
                            "error_type": error_type,
                            "http_status": result.http_status,
                            "message": (result.error or "")[:200] or None,
                        }
                    )

            if result.status == "matched":
                stats = persist_enrichment(
                    db,
                    track_id=pt.track_id,
                    result=result,
                    source_type=source_type,
                    source_name=name,
                    analysis_version=analysis_version,
                )
                if stats.errors:
                    persist_errors += 1
                elif stats.inserted or stats.updated:
                    db.commit()
                    persisted_tracks += 1
                    attributes_inserted += stats.inserted
                    attributes_updated += stats.updated
                else:
                    # Matched result produced no usable attributes: nothing was
                    # persisted, so do not count it as a persisted track.
                    pass

        summary.update(
            {
                **counts,
                "persisted_tracks": persisted_tracks,
                "attributes_inserted": attributes_inserted,
                "attributes_updated": attributes_updated,
                "persist_errors": persist_errors,
                "attribute_present": present,
                "error_breakdown": error_breakdown,
                "error_samples": error_samples,
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
            }
        )
        return summary
    finally:
        db.close()
