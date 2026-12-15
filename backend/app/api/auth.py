"""Sign in and out, who am I, users (admin) and the audit trail (admin).

    POST  /api/v1/auth/login    {email, password} -> the user; sets the session cookie
    POST  /api/v1/auth/logout   revokes the session
    GET   /api/v1/auth/me       the signed-in user, and whether logins are on
    GET   /api/v1/users         (admin) every user
    POST  /api/v1/users         (admin) {email, name, role, password} -> 201
    PATCH /api/v1/users/{id}    (admin) {role?, active?}
    GET   /api/v1/audit         (admin) the latest events, newest first
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import AuditEvent, User, UserSession
from app.database.session import get_db
from app.security import auth
from app.security.auth import Actor, current_actor, needs
from app.security.masking import mask, mask_deep

router = APIRouter(prefix="/api/v1", tags=["auth"])
Role = Literal["viewer", "engineer", "admin"]


class Login(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1000)


class Me(BaseModel):
    email: str
    name: str
    role: Role
    auth_enabled: bool


class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")
    name: str = Field(min_length=1, max_length=120)
    role: Role = "viewer"
    password: str = Field(min_length=1, max_length=1000)


class UserChange(BaseModel):
    role: Role | None = None
    active: bool | None = None


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    name: str
    role: Role
    active: bool
    created_at: datetime


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    at: datetime
    actor: str
    action: str
    target_type: str | None
    target_id: str | None
    detail: dict | None
    ip: str | None


#: What a failed login records instead of text that is not an email address: people type their
#: password into the email field, and the audit trail must never keep it (P3 audit, 15 Dec).
NOT_AN_EMAIL = "(not an email address)"


#: An email address as people write one: a domain with a dot and a letter top-level domain. Stricter
#: than UserCreate's rule on purpose: "Hunter@2024" is a password, not an address.
_EMAIL = re.compile(r"[^@\s]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}")


def _recorded_email(typed: str) -> str:
    """The email a failed login is recorded under: as typed (normalised) if it reads as an email
    address (_EMAIL), else NOT_AN_EMAIL."""
    email = auth.normal_email(typed)[:254]
    return email if _EMAIL.fullmatch(email) else NOT_AN_EMAIL


@router.post("/auth/login", response_model=Me)
def login(body: Login, request: Request, response: Response, db: Session = Depends(get_db)) -> Me:
    if not settings.auth_enabled:
        return Me(email=auth.LOCAL.email, name=auth.LOCAL.name, role="admin", auth_enabled=False)
    signed = auth.sign_in(db, body.email, body.password)
    if signed is None:
        typed = _recorded_email(body.email)
        auth.audit(db, None, "login_failed", detail={"email": typed}, request=request, email=typed)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, auth.WRONG)
    user, token = signed
    auth.set_cookie(response, token)
    auth.audit(db, Actor(user.id, user.email, user.name, user.role), "login", request=request)
    return Me(email=user.email, name=user.name, role=user.role, auth_enabled=True)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> Response:
    found = auth.session_for(db, auth._token(request)) if settings.auth_enabled else None
    if found is not None:
        session, user = found
        session.revoked = True
        db.commit()
        auth.audit(db, Actor(user.id, user.email, user.name, user.role), "logout", request=request)
    auth.clear_cookie(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/auth/me", response_model=Me)
def me(actor: Actor = Depends(current_actor)) -> Me:
    return Me(email=actor.email, name=actor.name, role=actor.role, auth_enabled=not actor.local)


@router.get("/users", response_model=list[UserOut])
def list_users(db: Session = Depends(get_db), actor: Actor = Depends(needs("admin"))) -> list[User]:
    return list(db.scalars(select(User).order_by(User.email)).all())


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(body: UserCreate, request: Request, db: Session = Depends(get_db),
                actor: Actor = Depends(needs("admin"))) -> User:
    try:
        auth.check_password_rules(body.password)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    user = User(email=auth.normal_email(body.email), name=body.name.strip(), role=body.role,
                password_hash=auth.hash_password(body.password), active=True, failed_logins=0)
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A user with that email already exists.") from None
    auth.audit(db, actor, "user_created", target_type="user", target_id=user.id,
               detail={"email": user.email, "role": user.role}, request=request)
    return user


@router.patch("/users/{user_id}", response_model=UserOut)
def change_user(user_id: uuid.UUID, body: UserChange, request: Request, db: Session = Depends(get_db),
                actor: Actor = Depends(needs("admin"))) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    if actor.id == user.id and (body.active is False or (body.role and body.role != "admin")):
        raise HTTPException(status.HTTP_409_CONFLICT, "You cannot remove your own admin access.")
    changes = body.model_dump(exclude_none=True)
    for key, value in changes.items():
        setattr(user, key, value)
    if body.active is False:   # a deactivated user is signed out everywhere
        db.execute(update(UserSession).where(UserSession.user_id == user.id).values(revoked=True))
    db.commit()
    auth.audit(db, actor, "user_changed", target_type="user", target_id=user.id, detail=changes, request=request)
    return user


@router.get("/audit", response_model=list[AuditOut])
def audit_trail(limit: int = Query(100, ge=1, le=1000), db: Session = Depends(get_db),
                actor: Actor = Depends(needs("admin"))) -> list[AuditOut]:
    """Newest first. Details hold names, counts and statuses by design; they are masked again on the
    way out all the same (P3, 15 Dec), so an older row is never shown with a credential in it."""
    rows = db.scalars(select(AuditEvent).order_by(AuditEvent.at.desc()).limit(limit)).all()
    shown = []
    for row in rows:
        out = AuditOut.model_validate(row)
        who, detail = out.actor, out.detail
        if out.action == "login_failed":      # rows from before _recorded_email: never show what was typed
            who = _recorded_email(who) if who != NOT_AN_EMAIL else who
            if isinstance(detail, dict) and isinstance(detail.get("email"), str) and detail["email"] != NOT_AN_EMAIL:
                detail = {**detail, "email": _recorded_email(detail["email"])}
        shown.append(out.model_copy(update={"actor": mask(who) or "", "target_id": mask(out.target_id),
                                            "detail": mask_deep(detail)}))
    return shown
