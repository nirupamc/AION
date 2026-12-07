"""Read-only enrichment observability.

``GET /enrichment/status`` reports what is actually persisted in
``track_attributes``. It performs no provider requests and no writes, and it
does not invent job/progress state: AION has no enrichment job tracker, so the
only honest signal is the stored attribute data plus its timestamps.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from app.auth.deps import SessionRecord, get_session
from app.db import get_db
from app.enrichment import SOUNDCHARTS_ATTRIBUTE_NAMES
from app.models import ProviderTrack, TrackAttribute

enrichment_router = APIRouter()

# Persisted attribute types. Mood, vibe, Camelot and set_role are derived at
# read time and are intentionally absent here.
PERSISTED_ATTRIBUTE_TYPES: tuple[str, ...] = SOUNDCHARTS_ATTRIBUTE_NAMES

COVERAGE_DEFINITION = (
    "distinct canonical tracks with a tempo_bpm TrackAttribute "
    "divided by total canonical tracks"
)


@enrichment_router.get("/enrichment/status")
def enrichment_status(
    session_record: SessionRecord = Depends(get_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return session-scoped persisted enrichment coverage (read-only)."""
    session_track_ids = (
        select(ProviderTrack.track_id)
        .where(ProviderTrack.session_id == session_record.id)
        .distinct()
    )
    total_tracks = db.scalar(
        select(func.count(func.distinct(ProviderTrack.track_id))).where(
            ProviderTrack.session_id == session_record.id
        )
    ) or 0
    attribute_rows = db.scalar(
        select(func.count(TrackAttribute.id)).where(
            TrackAttribute.track_id.in_(session_track_ids)
        )
    ) or 0

    rows_by_type: dict[str, int] = {}
    tracks_by_type: dict[str, int] = {}
    for attribute_type, row_count, track_count in db.execute(
        select(
            TrackAttribute.attribute_type,
            func.count(TrackAttribute.id),
            func.count(distinct(TrackAttribute.track_id)),
        )
        .where(TrackAttribute.track_id.in_(session_track_ids))
        .group_by(TrackAttribute.attribute_type)
    ).all():
        rows_by_type[str(attribute_type)] = int(row_count or 0)
        tracks_by_type[str(attribute_type)] = int(track_count or 0)

    distinct_attributes: dict[str, int] = {
        name: tracks_by_type.get(name, 0) for name in PERSISTED_ATTRIBUTE_TYPES
    }
    attribute_row_counts: dict[str, int] = {
        name: rows_by_type.get(name, 0) for name in PERSISTED_ATTRIBUTE_TYPES
    }

    tracks_with_any_attribute = db.scalar(
        select(func.count(distinct(TrackAttribute.track_id))).where(
            TrackAttribute.track_id.in_(session_track_ids)
        )
    ) or 0
    enriched_tracks = distinct_attributes["tempo_bpm"]

    by_source = [
        {
            "source_name": str(source_name),
            "attribute_rows": int(row_count or 0),
            "distinct_tracks": int(track_count or 0),
        }
        for source_name, row_count, track_count in db.execute(
            select(
                TrackAttribute.source_name,
                func.count(TrackAttribute.id),
                func.count(distinct(TrackAttribute.track_id)),
            )
            .where(TrackAttribute.track_id.in_(session_track_ids))
            .group_by(TrackAttribute.source_name)
            .order_by(TrackAttribute.source_name)
        ).all()
    ]

    latest_observed_at = db.scalar(
        select(func.max(TrackAttribute.observed_at)).where(
            TrackAttribute.track_id.in_(session_track_ids)
        )
    )

    coverage = round(enriched_tracks / total_tracks, 4) if total_tracks else 0.0

    return {
        "total_tracks": int(total_tracks),
        "attribute_rows": int(attribute_rows),
        "tracks_with_any_attribute": int(tracks_with_any_attribute),
        "enriched_tracks": int(enriched_tracks),
        "coverage": coverage,
        "coverage_definition": COVERAGE_DEFINITION,
        "distinct_tracks_by_attribute": distinct_attributes,
        "attribute_rows_by_type": attribute_row_counts,
        "by_source": by_source,
        "latest_observed_at": (
            latest_observed_at.isoformat() if latest_observed_at else None
        ),
        "derived_attributes": {
            "note": (
                "mood, vibe, camelot and set_role are computed at read time "
                "from persisted attributes and are not stored as TrackAttribute rows"
            ),
            "computed_at_read_time": ["mood", "vibe", "camelot", "set_role"],
        },
    }
