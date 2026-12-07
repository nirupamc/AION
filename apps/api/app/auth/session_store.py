"""Persistent server-side session store helpers.

Uses the SQLAlchemy database. Only hashes of tokens are stored.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session as Sess

from app.models import Session as SessionModel


def revoke_session(db: Sess, *, token_hash: str) -> None:
    """Revoke/invalidate a session by setting its expiry to past."""
    session = db.execute(
        select(SessionModel).where(SessionModel.token_hash == token_hash)
    ).scalar_one_or_none()
    if session is not None:
        session.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
        db.flush()