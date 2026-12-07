"""Manual playlist drafts and exports.

This domain is intentionally separate from Smart Flow: positions are supplied
by the user and are never scored or automatically sorted.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.library import _music_character_for_attrs, _parse_raw_metadata, musical_attributes_for
from app.models import (
    MusicAccount,
    OAuthToken,
    PlaylistDraft,
    PlaylistDraftExport,
    PlaylistDraftTrack,
    ProviderTrack,
    Track,
)


def _provider_track(
    session: Session, track_id: int, *, session_id: Optional[int] = None
) -> Optional[ProviderTrack]:
    stmt = select(ProviderTrack).where(ProviderTrack.track_id == track_id)
    if session_id is not None:
        stmt = stmt.where(ProviderTrack.session_id == session_id)
    return session.execute(
        stmt.order_by(ProviderTrack.provider.asc(), ProviderTrack.id.asc())
    ).scalars().first()


def _track_payload(
    session: Session, track_id: int, *, session_id: Optional[int] = None
) -> Optional[dict[str, Any]]:
    track = session.get(Track, track_id)
    if not track:
        return None
    pt_stmt = select(ProviderTrack).where(
        ProviderTrack.track_id == track_id,
        ProviderTrack.provider == "spotify",
    )
    if session_id is not None:
        pt_stmt = pt_stmt.where(ProviderTrack.session_id == session_id)
    pt = session.execute(
        pt_stmt.order_by(ProviderTrack.id.asc())
    ).scalars().first() or _provider_track(
        session, track_id, session_id=session_id
    )
    if session_id is not None and pt is None:
        # The track exists canonically but is not in this session's library.
        return None
    raw = _parse_raw_metadata(pt.raw_metadata) if pt else {}
    artists = pt.artist_display if pt and pt.artist_display else ", ".join(
        a.get("name", "") for a in (raw.get("artists") or []) if isinstance(a, dict)
    )
    attrs = musical_attributes_for(session, [track_id]).get(track_id, {})
    character = _music_character_for_attrs(attrs)
    camelot = attrs.get("camelot") or {}
    key = attrs.get("musical_key") or {}
    energy = attrs.get("energy") or {}
    bpm = attrs.get("tempo_bpm") or {}
    isrc = None
    for ident in track.identifiers:
        if ident.identifier_type == "isrc":
            isrc = ident.identifier_value
            break
    return {
        "track_id": track.id,
        "title": (pt.raw_title if pt and pt.raw_title else track.canonical_title) or "(untitled)",
        "artist": artists or "Unknown artist",
        "album": pt.album_name if pt else None,
        "duration_ms": pt.duration_ms if pt else track.duration_ms,
        "spotify_url": pt.provider_url if pt and pt.provider == "spotify" else None,
        "spotify_uri": pt.provider_uri if pt and pt.provider == "spotify" else None,
        "isrc": isrc,
        "bpm": bpm.get("value"),
        "key": key.get("value"),
        "camelot": camelot.get("value"),
        "energy": energy.get("value"),
        "mood": character.get("dominant_mood") if character else None,
        "vibe": character.get("dominant_vibe") if character else None,
    }


def _export_payload(e: PlaylistDraftExport) -> dict[str, Any]:
    return {
        "id": e.id,
        "provider": e.provider,
        "external_playlist_id": e.external_playlist_id,
        "external_playlist_url": e.external_playlist_url,
        "exported_track_count": e.exported_track_count,
        "skipped_track_count": e.skipped_track_count,
        "skipped_tracks": json.loads(e.skipped_tracks_json) if e.skipped_tracks_json else [],
        "status": e.status,
        "error_summary": e.error_summary,
        "created_at": e.created_at.isoformat() if e.created_at else None,
    }


def _summary(draft: PlaylistDraft) -> dict[str, Any]:
    return {
        "id": draft.id,
        "name": draft.name,
        "description": draft.description,
        "created_at": draft.created_at.isoformat() if draft.created_at else None,
        "updated_at": draft.updated_at.isoformat() if draft.updated_at else None,
        "track_count": len(draft.tracks or []),
        "status": draft.status,
    }


def _detail(session: Session, draft: PlaylistDraft) -> dict[str, Any]:
    entries = sorted(draft.tracks or [], key=lambda x: x.position)
    return {
        **_summary(draft),
        "tracks": [
            {"id": e.id, "position": e.position, "track": _track_payload(session, e.track_id, session_id=draft.session_id)}
            for e in entries
        ],
        "exports": [_export_payload(e) for e in sorted(draft.exports or [], key=lambda x: x.created_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)],
    }


def _normalize_ids(
    session: Session, track_ids: list[int], *, session_id: Optional[int] = None
) -> tuple[list[int], list[int]]:
    ordered: list[int] = []
    missing: list[int] = []
    seen: set[int] = set()
    for raw_id in track_ids:
        track_id = int(raw_id)
        if track_id in seen:
            continue
        seen.add(track_id)
        if not session.get(Track, track_id):
            missing.append(track_id)
            continue
        if session_id is not None:
            in_library = session.execute(
                select(ProviderTrack.id).where(
                    ProviderTrack.track_id == track_id,
                    ProviderTrack.session_id == session_id,
                ).limit(1)
            ).first()
            if in_library is None:
                missing.append(track_id)
                continue
        ordered.append(track_id)
    return ordered, missing


def create_draft(session: Session, *, name: str, description: Optional[str], track_ids: list[int], session_id: Optional[int] = None) -> PlaylistDraft:
    ordered, missing = _normalize_ids(session, track_ids, session_id=session_id)
    if missing:
        raise ValueError(f"track not found: {missing[0]}")
    draft = PlaylistDraft(name=name.strip(), description=description, session_id=session_id)
    session.add(draft)
    session.flush()
    draft.tracks = [PlaylistDraftTrack(track_id=tid, position=i + 1) for i, tid in enumerate(ordered)]
    session.commit()
    session.refresh(draft)
    return draft


def list_drafts(session: Session, *, session_id: Optional[int] = None) -> list[dict[str, Any]]:
    stmt = select(PlaylistDraft).order_by(PlaylistDraft.updated_at.desc(), PlaylistDraft.id.desc())
    if session_id is not None:
        stmt = stmt.where(PlaylistDraft.session_id == session_id)
    drafts = session.execute(stmt).scalars().all()
    return [_summary(d) for d in drafts]


def get_draft(session: Session, draft_id: int, *, session_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    draft = session.get(PlaylistDraft, draft_id)
    if not draft:
        return None
    if session_id is not None and draft.session_id != session_id:
        return None
    return _detail(session, draft)


def update_draft(session: Session, draft_id: int, *, name: str, description: Optional[str], session_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    draft = session.get(PlaylistDraft, draft_id)
    if not draft:
        return None
    if session_id is not None and draft.session_id != session_id:
        return None
    draft.name = name.strip()
    draft.description = description
    session.commit()
    session.refresh(draft)
    return _summary(draft)


def delete_draft(session: Session, draft_id: int, *, session_id: Optional[int] = None) -> bool:
    draft = session.get(PlaylistDraft, draft_id)
    if not draft:
        return False
    if session_id is not None and draft.session_id != session_id:
        return False
    session.delete(draft)
    session.commit()
    return True


def add_tracks(session: Session, draft_id: int, track_ids: list[int], *, session_id: Optional[int] = None) -> dict[str, Any]:
    draft = session.get(PlaylistDraft, draft_id)
    if not draft:
        raise ValueError("playlist not found")
    if session_id is not None and draft.session_id != session_id:
        raise ValueError("playlist not found")
    ordered, missing = _normalize_ids(
        session, track_ids, session_id=draft.session_id
    )
    if missing:
        raise ValueError(f"track not found: {missing[0]}")
    existing = {e.track_id for e in draft.tracks}
    added: list[int] = []
    skipped: list[int] = []
    for tid in ordered:
        if tid in existing:
            skipped.append(tid)
            continue
        added.append(tid)
        existing.add(tid)
    start = len(draft.tracks)
    draft.tracks.extend(PlaylistDraftTrack(track_id=tid, position=start + i + 1) for i, tid in enumerate(added))
    session.commit()
    return {"added": len(added), "skipped_duplicates": len(skipped), "skipped_track_ids": skipped, "playlist": _detail(session, draft)}


def remove_track(session: Session, draft_id: int, track_id: int, *, session_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    draft = session.get(PlaylistDraft, draft_id)
    if not draft:
        return None
    if session_id is not None and draft.session_id != session_id:
        return None
    entry = next((e for e in draft.tracks if e.track_id == track_id), None)
    if entry:
        draft.tracks.remove(entry)
        session.delete(entry)
        session.flush()
        _reindex(session, draft)
        session.commit()
    return _detail(session, draft)


def reorder(session: Session, draft_id: int, track_ids: list[int], *, session_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    draft = session.get(PlaylistDraft, draft_id)
    if not draft:
        return None
    if session_id is not None and draft.session_id != session_id:
        return None
    current = {e.track_id for e in draft.tracks}
    requested, missing = _normalize_ids(
        session, track_ids, session_id=draft.session_id
    )
    if missing or set(requested) != current or len(requested) != len(current):
        raise ValueError("order must contain each draft track exactly once")
    by_track = {entry.track_id: entry for entry in draft.tracks}
    for i, entry in enumerate(draft.tracks, 1):
        entry.position = -i
    session.flush()
    for i, tid in enumerate(requested, 1):
        by_track[tid].position = i
    session.commit()
    return _detail(session, draft)


def _reindex(session: Session, draft: PlaylistDraft) -> None:
    entries = sorted(draft.tracks, key=lambda x: x.position)
    for i, entry in enumerate(entries, 1):
        entry.position = i


def export_text(session: Session, draft_id: int) -> Optional[str]:
    draft = session.get(PlaylistDraft, draft_id)
    if not draft:
        return None
    lines = ["AION PLAYLIST", draft.name]
    if draft.description:
        lines.append(draft.description)
    lines.extend([f"{len(draft.tracks)} tracks", ""])
    for entry in sorted(draft.tracks, key=lambda x: x.position):
        t = _track_payload(session, entry.track_id, session_id=draft.session_id) or {"title": "(missing)", "artist": ""}
        lines.append(f"{entry.position:02d}. {t['artist']} — {t['title']}")
        meta = []
        if t.get("bpm") is not None: meta.append(f"{t['bpm']:g} BPM")
        if t.get("camelot"): meta.append(str(t["camelot"]))
        if t.get("mood"): meta.append(str(t["mood"]).title())
        if t.get("vibe"): meta.append(str(t["vibe"]).title())
        if meta: lines.append(f"    {' · '.join(meta)}")
        lines.append("")
    return "\n".join(lines)


def _duration(ms: Any) -> str:
    if ms is None: return ""
    total = round(float(ms) / 1000)
    return f"{total // 60}:{total % 60:02d}"


def export_csv(session: Session, draft_id: int) -> Optional[str]:
    draft = session.get(PlaylistDraft, draft_id)
    if not draft: return None
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(["position", "title", "artist", "album", "duration", "spotify_url", "isrc", "bpm", "key", "camelot", "energy", "mood", "vibe"])
    for entry in sorted(draft.tracks, key=lambda x: x.position):
        t = _track_payload(session, entry.track_id, session_id=draft.session_id) or {}
        writer.writerow([entry.position, t.get("title", ""), t.get("artist", ""), t.get("album", ""), _duration(t.get("duration_ms")), t.get("spotify_url", ""), t.get("isrc", ""), t.get("bpm", ""), t.get("key", ""), t.get("camelot", ""), t.get("energy", ""), t.get("mood", ""), t.get("vibe", "")])
    return buf.getvalue()


def export_json(session: Session, draft_id: int) -> Optional[dict[str, Any]]:
    return get_draft(session, draft_id)


def _sanitize_filename(name: str) -> str:
    return (re.sub(r"[^A-Za-z0-9._ -]", "", name).strip() or "aion-playlist")[:120]


async def export_spotify(session: Session, draft_id: int, *, playlist_name: str, description: str, is_public: bool, session_id: Optional[int] = None) -> dict[str, Any]:
    draft = session.get(PlaylistDraft, draft_id)
    if not draft: raise ValueError("playlist not found")
    if session_id is not None and draft.session_id != session_id:
        raise ValueError("playlist not found")
    acct_q = select(MusicAccount).where(MusicAccount.provider == "spotify")
    if session_id is not None:
        acct_q = acct_q.where(MusicAccount.session_id == session_id)
    account = session.execute(acct_q).scalar_one_or_none()
    token = session.execute(select(OAuthToken).where(OAuthToken.account_id == account.id)).scalar_one_or_none() if account else None
    if not account or not token: raise ValueError("no connected Spotify account")
    skipped: list[dict[str, Any]] = []
    spotify_items: list[tuple[int, str]] = []
    for entry in sorted(draft.tracks, key=lambda x: x.position):
        pt = session.execute(
            select(ProviderTrack).where(
                ProviderTrack.track_id == entry.track_id,
                ProviderTrack.provider == "spotify",
                *([ProviderTrack.session_id == draft.session_id] if draft.session_id is not None else []),
            ).limit(1)
        ).scalars().first()
        if pt and pt.provider_track_id:
            spotify_items.append((entry.track_id, pt.provider_track_id))
        else:
            skipped.append({"track_id": entry.track_id, "position": entry.position, "reason": "missing_spotify_mapping"})
    from app.providers.base.errors import ProviderAuthenticationError, ProviderPermissionError
    from app.providers.base.models import PlaylistRef
    from app.providers.spotify.provider import SpotifyProvider
    provider = SpotifyProvider(access_token=token.access_token)
    summary = None
    try:
        try:
            summary = await provider.create_playlist(name=playlist_name, description=description or f"AION playlist — {draft.name}", is_public=is_public)
        except (ProviderAuthenticationError, ProviderPermissionError):
            from app.api import _refresh_spotify_token
            new_token = await _refresh_spotify_token(session, account, token)
            provider = SpotifyProvider(access_token=new_token)
            summary = await provider.create_playlist(name=playlist_name, description=description or f"AION playlist — {draft.name}", is_public=is_public)
        added = 0
        for i in range(0, len(spotify_items), 100):
            batch_items = spotify_items[i:i + 100]
            batch = [provider_id for _, provider_id in batch_items]
            try:
                await provider.add_playlist_items(PlaylistRef(provider="spotify", provider_playlist_id=summary.provider_playlist_id), provider_track_ids=batch)
                added += len(batch)
            except Exception as exc:
                skipped.extend({"track_id": track_id, "reason": str(exc)} for track_id, _ in batch_items)
    finally:
        await provider.aclose()
    export = PlaylistDraftExport(draft_id=draft.id, provider="spotify", external_playlist_id=summary.provider_playlist_id if summary else None, external_playlist_url=summary.provider_url if summary else None, exported_track_count=added, skipped_track_count=len(skipped), skipped_tracks_json=json.dumps(skipped) if skipped else None, status="success" if not skipped else "partial")
    session.add(export)
    draft.status = "exported"
    session.commit()
    return {"provider": "spotify", "playlist_id": summary.provider_playlist_id, "playlist_url": summary.provider_url, "playlist_name": summary.name, "exported_track_count": added, "skipped_track_count": len(skipped), "skipped_tracks": skipped}
