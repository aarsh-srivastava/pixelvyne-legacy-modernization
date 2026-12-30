"""Logins, roles and the audit trail.

* **Passwords**: scrypt (Python's standard library, no new dependency): N=2^14, r=8, p=1, a
  16-byte random salt, compared in constant time. At least 12 characters. Never stored or logged.
* **Sessions**: a random 256-bit token in an HttpOnly, SameSite=Strict cookie (``pv_session``,
  Secure outside development), or ``Authorization: Bearer <token>`` for scripts. Only its
  SHA-256 is stored; it expires after SESSION_HOURS and logout revokes it.
* **Lockout**: 5 wrong passwords in a row lock the account for 15 minutes. The answer is the
  same for an unknown email and a wrong password, and takes the same work.
* **Roles**: viewer reads; engineer also uploads, starts runs and submits fixes; admin also
  manages users and reads the audit trail. ``access`` applies this to every route by method.
* **Off** only with PV_ENV=development (config.py refuses otherwise): then every request is the
  built-in "local developer" admin, so the local demo needs no login.
* **Audit**: ``audit()`` records who did what, when, from where; never code or secrets.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import AuditEvent, User, UserSession
from app.database.session import get_db

COOKIE = "pv_session"
MIN_PASSWORD = 12
MAX_FAILED = 5
LOCK_MINUTES = 15
RANK = {"viewer": 0, "engineer": 1, "admin": 2}
_N, _R, _P = 2 ** 14, 8, 1
WRONG = "The email or password is wrong, or the account is locked for a while."


@dataclass(frozen=True)
class Actor:
    """Who is making the request."""

    id: uuid.UUID | None
    email: str
    name: str
    role: str
    local: bool = False          # the built-in developer when logins are off


LOCAL = Actor(id=None, email="local-developer", name="Local developer", role="admin", local=True)


# ------------------------------------------------------------------ passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return "scrypt$%d$%d$%d$%s$%s" % (_N, _R, _P, base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


_DUMMY = hash_password(secrets.token_urlsafe(16))   # equal work when the email is unknown


def check_password_rules(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"A password needs at least {MIN_PASSWORD} characters.")


def normal_email(email: str) -> str:
    return email.strip().lower()


# ------------------------------------------------------------------ sessions

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def sign_in(db: Session, email: str, password: str) -> tuple[User, str] | None:
    """The user and a new session token, or None (unknown, wrong, inactive or locked)."""
    now = datetime.now(timezone.utc)
    user = db.scalar(select(User).where(User.email == normal_email(email)))
    if user is None:
        verify_password(password, _DUMMY)
        return None
    if user.locked_until is not None and user.locked_until > now:
        verify_password(password, _DUMMY)
        return None
    if not verify_password(password, user.password_hash) or not user.active:
        user.failed_logins += 1
        if user.failed_logins >= MAX_FAILED:
            user.locked_until, user.failed_logins = now + timedelta(minutes=LOCK_MINUTES), 0
        db.commit()
        return None
    user.failed_logins, user.locked_until = 0, None
    token = secrets.token_urlsafe(32)
    db.add(UserSession(user_id=user.id, token_sha256=_token_hash(token),
                       expires_at=now + timedelta(hours=settings.SESSION_HOURS)))
    db.commit()
    return user, token


def set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=settings.SESSION_HOURS * 3600, httponly=True, samesite="strict",
                        secure=settings.COOKIE_SECURE if settings.COOKIE_SECURE is not None
                        else settings.PV_ENV != "development", path="/api")


def clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/api")


def _token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return request.cookies.get(COOKIE)


def session_for(db: Session, token: str | None) -> tuple[UserSession, User] | None:
    if not token:
        return None
    found = db.scalar(select(UserSession).where(UserSession.token_sha256 == _token_hash(token)))
    if found is None or found.revoked or found.expires_at <= datetime.now(timezone.utc):
        return None
    user = db.get(User, found.user_id)
    if user is None or not user.active:
        return None
    return found, user


def current_actor(request: Request, db: Session = Depends(get_db)) -> Actor:
    """FastAPI dependency: who is asking. 401 when logins are on and there is no valid session."""
    if not settings.auth_enabled:
        return LOCAL
    found = session_for(db, _token(request))
    if found is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in first.", headers={"WWW-Authenticate": "Bearer"})
    _, user = found
    return Actor(id=user.id, email=user.email, name=user.name, role=user.role)


def needs(role: str):
    """Dependency: the actor must have at least ``role``."""
    def check(actor: Actor = Depends(current_actor)) -> Actor:
        if RANK[actor.role] < RANK[role]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"This needs the {role} role.")
        return actor
    return check


def access(request: Request, actor: Actor = Depends(current_actor)) -> Actor:
    """Router-wide rule: reading needs viewer; anything that changes something needs engineer."""
    needed = "viewer" if request.method in ("GET", "HEAD", "OPTIONS") else "engineer"
    if RANK[actor.role] < RANK[needed]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"This needs the {needed} role.")
    return actor


# ------------------------------------------------------------------ audit

def audit(db: Session, actor: Actor | None, action: str, *, target_type: str | None = None,
          target_id: Any = None, detail: dict[str, Any] | None = None, request: Request | None = None,
          email: str | None = None) -> None:
    """Record one event and commit. ``detail``: names, counts, statuses; never code or secrets."""
    db.add(audit_event(actor, action, target_type=target_type, target_id=target_id, detail=detail, request=request,
                       email=email))
    db.commit()


def audit_event(actor: Actor | None, action: str, *, target_type: str | None = None, target_id: Any = None,
                detail: dict[str, Any] | None = None, request: Request | None = None,
                email: str | None = None) -> AuditEvent:
    """The event, not yet added: for a change that must be recorded in the same transaction as itself.
    ``at`` is the moment of the insert, not of the transaction's start: of two changes that waited for
    each other, the later one must also look later (migration 0007 trusts a project's latest event)."""
    ip = request.client.host if request is not None and request.client else None
    return AuditEvent(user_id=actor.id if actor else None, actor=(actor.email if actor else email) or "anonymous",
                      action=action, target_type=target_type, target_id=str(target_id) if target_id is not None else None,
                      detail=detail, ip=ip, at=func.clock_timestamp())
