"""Manual playlist draft CRUD and exports."""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import SessionRecord, get_session
from app.db import get_db
from app.manual_playlists import (
    _detail,
    _sanitize_filename,
    add_tracks,
    create_draft,
    delete_draft,
    export_csv,
    export_json,
    export_spotify,
    export_text,
    get_draft,
    list_drafts,
    remove_track,
    reorder,
    update_draft,
)

playlists_router = APIRouter(prefix="/playlists/manual", tags=["manual playlists"])


class DraftRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = Field(None, max_length=4000)
    track_ids: list[int] = Field(default_factory=list, max_length=1000)


class DraftUpdateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = Field(None, max_length=4000)


class TrackIdsRequest(BaseModel):
    track_ids: list[int] = Field(..., min_length=1, max_length=1000)


class SpotifyExportRequest(BaseModel):
    playlist_name: str = Field(..., min_length=1, max_length=255)
    description: str = Field("", max_length=4000)
    public: bool = False


def _not_found(result: Any) -> Any:
    if result is None:
        raise HTTPException(404, "playlist not found")
    return result


@playlists_router.post("")
def create(req: DraftRequest, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        draft = create_draft(db, name=req.name, description=req.description, track_ids=req.track_ids, session_id=session_record.id)
        return {"playlist": _detail(db, draft)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@playlists_router.get("")
def list_all(session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    drafts = list_drafts(db, session_id=session_record.id)
    return {"playlists": drafts, "count": len(drafts)}


@playlists_router.get("/{draft_id}")
def get_one(draft_id: int, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _not_found(get_draft(db, draft_id, session_id=session_record.id))


@playlists_router.patch("/{draft_id}")
def update(draft_id: int, req: DraftUpdateRequest, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _not_found(update_draft(db, draft_id, name=req.name, description=req.description, session_id=session_record.id))


@playlists_router.delete("/{draft_id}")
def delete(draft_id: int, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, str]:
    if not delete_draft(db, draft_id, session_id=session_record.id):
        raise HTTPException(404, "playlist not found")
    return {"status": "deleted"}


@playlists_router.post("/{draft_id}/tracks")
def add(draft_id: int, req: TrackIdsRequest, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return add_tracks(db, draft_id, req.track_ids, session_id=session_record.id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@playlists_router.delete("/{draft_id}/tracks/{track_id}")
def remove(draft_id: int, track_id: int, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _not_found(remove_track(db, draft_id, track_id, session_id=session_record.id))


@playlists_router.patch("/{draft_id}/order")
def set_order(draft_id: int, req: TrackIdsRequest, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return _not_found(reorder(db, draft_id, req.track_ids, session_id=session_record.id))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@playlists_router.get("/{draft_id}/export/text")
def text_export(draft_id: int, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> Response:
    if not get_draft(db, draft_id, session_id=session_record.id):
        raise HTTPException(404, "playlist not found")
    text = export_text(db, draft_id)
    if text is None: raise HTTPException(404, "playlist not found")
    draft = get_draft(db, draft_id)
    fname = _sanitize_filename(draft["name"] if draft else "aion-playlist")
    return Response(text, media_type="text/plain; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="aion-{fname}-{date.today().isoformat()}.txt"'})


@playlists_router.get("/{draft_id}/export/csv")
def csv_export(draft_id: int, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> Response:
    if not get_draft(db, draft_id, session_id=session_record.id):
        raise HTTPException(404, "playlist not found")
    content = export_csv(db, draft_id)
    if content is None: raise HTTPException(404, "playlist not found")
    draft = get_draft(db, draft_id)
    fname = _sanitize_filename(draft["name"] if draft else "aion-playlist")
    return Response(content, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="aion-{fname}-{date.today().isoformat()}.csv"'})


@playlists_router.get("/{draft_id}/export/json")
def json_export(draft_id: int, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _not_found(get_draft(db, draft_id, session_id=session_record.id) and export_json(db, draft_id))


@playlists_router.post("/{draft_id}/export/spotify")
async def spotify_export(draft_id: int, req: SpotifyExportRequest, session_record: SessionRecord = Depends(get_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return await export_spotify(db, draft_id, playlist_name=req.playlist_name, description=req.description, is_public=req.public, session_id=session_record.id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, f"export failed: {exc}") from exc
