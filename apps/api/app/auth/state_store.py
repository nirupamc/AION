"""Persistent OAuth state store bound to AION browser sessions.

Each OAuth attempt is persisted in the database and associated with the
initiating session, so the callback can consume it exactly once without
depending on a browser cookie.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from app.models import OAuthAttempt

OAUTH_STATE_TTL_MINUTES = 10


def make_state() -> str:
    return secrets.token_urlsafe(24)


def put(db: DbSession, *, state: str, code_verifier: str, session_id: int) -> OAuthAttempt:
    """Persist an OAuth attempt bound to a session."""
    attempt = OAuthAttempt(
        state=state,
        code_verifier=code_verifier,
        session_id=session_id,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=OAUTH_STATE_TTL_MINUTES),
    )
    db.add(attempt)
    db.flush()
    return attempt


def pop(db: DbSession, state: str) -> Optional[Tuple[str, int]]:
    """Retrieve and consume an OAuth attempt exactly once.

    Returns (code_verifier, session_id) if found and valid, else None.
    Expired attempts are removed and treated as invalid.
    """
    attempt = db.execute(
        select(OAuthAttempt).where(OAuthAttempt.state == state)
    ).scalar_one_or_none()

    if attempt is None:
        return None

    expires_at = attempt.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at < datetime.now(timezone.utc):
        db.delete(attempt)
        db.flush()
        return None

    verifier = attempt.code_verifier
    session_id = attempt.session_id
    db.delete(attempt)
    db.flush()
    return verifier, session_id