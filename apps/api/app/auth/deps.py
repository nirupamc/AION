"""Dependency injection helpers for anonymous browser sessions.

Provides `get_session` which reads the session cookie from the request,
looks up the session in the database, and sets the cookie on the response
when creating a new session. Only a hash of the token is persisted.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Session as DbSessionModel


SESSION_COOKIE_NAME = "aion_session"
SESSION_TTL_DAYS = 30


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode()).hexdigest()


def _set_cookie(response: Response, *, token: str, expires_at: datetime, secure: bool = True) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=secure,
        samesite="lax",
        expires=expires_at,
        max_age=60 * 60 * 24 * SESSION_TTL_DAYS,
        path="/",
    )


class SessionRecord:
    def __init__(self, session, token_hash: str, raw_token: str, new_session: bool):
        self.session = session
        self.token_hash = token_hash
        self.raw_token = raw_token
        self.new_session = new_session

    @property
    def id(self) -> int:
        return self.session.id

    @property
    def expires_at(self) -> datetime:
        return self.session.expires_at

    def is_expired(self) -> bool:
        return self.session.expires_at < datetime.now(timezone.utc)

    def revoke(self, db: Session) -> None:
        from app.auth.session_store import revoke_session

        revoke_session(db, token_hash=self.token_hash)


def get_session(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> SessionRecord:
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)

    now = datetime.now(timezone.utc)

    def _is_secure() -> bool:
        scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
        return str(scheme).lower() == "https"

    if cookie_token:
        token_hash = _hash_token(cookie_token)
        session = db.execute(
            select(DbSessionModel).where(DbSessionModel.token_hash == token_hash)
        ).scalar_one_or_none()
        if session is not None:
            expires_at = session.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at >= now:
                return SessionRecord(
                    session=session,
                    token_hash=token_hash,
                    raw_token=cookie_token,
                    new_session=False,
                )

    # Create a new session
    raw_token = secrets.token_urlsafe(48)
    token_hash = _hash_token(raw_token)
    expires_at = now + timedelta(days=SESSION_TTL_DAYS)
    session = DbSessionModel(token_hash=token_hash, expires_at=expires_at)
    db.add(session)
    db.flush()
    db.commit()
    _set_cookie(response, token=raw_token, expires_at=expires_at, secure=_is_secure())
    return SessionRecord(
        session=session, token_hash=token_hash, raw_token=raw_token, new_session=True
    )