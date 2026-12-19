"""Authentication and role/ownership authorisation API and dependencies."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.auth_db import (
    ItineraryOwner,
    ItineraryShare,
    UserAccount,
    UserListOwner,
    UserSession,
    generate_session_token,
    get_auth_session_factory,
    hash_password,
    hash_token,
    init_auth_db,
    verify_password,
)
from app.config import Settings, get_settings
from app.timeutil import utcnow

SESSION_COOKIE_NAME = "sheikah_session"

router = APIRouter(prefix="/auth", tags=["auth"])


def get_auth_db():
    init_auth_db()
    session = get_auth_session_factory()()
    try:
        yield session
    finally:
        session.close()


AuthDbSession = Annotated[Session, Depends(get_auth_db)]


def get_settings_dep() -> Settings:
    return get_settings()


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


class RegisterIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=6, max_length=128)

    @field_validator("email")
    @classmethod
    def _clean_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@", 1)[-1]:
            raise ValueError("enter a valid email address")
        return cleaned

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name is required")
        return cleaned


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _clean_email(cls, value: str) -> str:
        return value.strip().lower()


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    name: str
    role: str
    is_active: bool
    created_at: datetime


class AuthOut(BaseModel):
    user: UserOut
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class UserPatchIn(BaseModel):
    role: Literal["traveler", "admin"] | None = None
    is_active: bool | None = None


def extract_session_token(request: Request) -> str | None:
    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if cookie_token:
        return cookie_token
    return None


def _issue_session(auth_session: Session, user: UserAccount, settings: Settings) -> str:
    raw_token = generate_session_token()
    now = utcnow()
    row = UserSession(
        token_hash=hash_token(raw_token),
        user_id=user.id,
        created_at=now,
        expires_at=now + timedelta(hours=max(1, settings.session_ttl_hours)),
        revoked=False,
    )
    auth_session.add(row)
    auth_session.commit()
    return raw_token


def _set_session_cookie(response: Response, raw_token: str, settings: Settings) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        max_age=max(1, settings.session_ttl_hours) * 3600,
        path="/",
    )


def resolve_optional_user(
    request: Request,
    auth_session: AuthDbSession,
    settings: SettingsDep,
) -> UserAccount | None:
    """Resolve authenticated DB user when credentials are sent or REQUIRE_AUTH is enabled."""
    raw_token = extract_session_token(request)
    if not raw_token:
        if settings.require_auth:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="authentication required",
            )
        return None

    # Allow ADMIN_TOKEN bearer header to coexist cleanly with session lookup when no user matches.
    sess = auth_session.get(UserSession, hash_token(raw_token))
    if sess is None or sess.revoked or sess.expires_at <= utcnow():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or expired session token",
        )
    user = auth_session.get(UserAccount, sess.user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="session user not found",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="user account is disabled",
        )
    return user


def require_current_user(
    request: Request,
    auth_session: AuthDbSession,
    settings: SettingsDep,
) -> UserAccount:
    """Always require an authenticated, active user account."""
    raw_token = extract_session_token(request)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required",
        )
    user = resolve_optional_user(request, auth_session, settings)
    assert user is not None
    return user


def require_admin_user(
    current_user: Annotated[UserAccount, Depends(require_current_user)],
) -> UserAccount:
    """Enforce admin role for privileged endpoints."""
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="admin role required",
        )
    return current_user


OptionalUserDep = Annotated[UserAccount | None, Depends(resolve_optional_user)]
CurrentUserDep = Annotated[UserAccount, Depends(require_current_user)]
AdminUserDep = Annotated[UserAccount, Depends(require_admin_user)]


def record_itinerary_owner(
    auth_session: Session, itinerary_id: int, user: UserAccount | None
) -> None:
    if user is None:
        return
    if auth_session.get(ItineraryOwner, itinerary_id) is None:
        auth_session.add(ItineraryOwner(itinerary_id=itinerary_id, owner_user_id=user.id))
        auth_session.commit()


def authorize_itinerary_access(
    auth_session: Session, itinerary_id: int, user: UserAccount | None
) -> None:
    owner = auth_session.get(ItineraryOwner, itinerary_id)
    if owner is None:
        return
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required for this itinerary",
        )
    if user.role != "admin" and owner.owner_user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="not authorized to access this itinerary",
        )


def owned_itinerary_ids(auth_session: Session, user: UserAccount) -> list[int] | None:
    if user.role == "admin":
        return None
    rows = (
        auth_session.query(ItineraryOwner)
        .filter(ItineraryOwner.owner_user_id == user.id)
        .all()
    )
    return [row.itinerary_id for row in rows]


def record_user_list_owner(
    auth_session: Session, list_id: int, user: UserAccount | None
) -> None:
    if user is None:
        return
    if auth_session.get(UserListOwner, list_id) is None:
        auth_session.add(UserListOwner(list_id=list_id, owner_user_id=user.id))
        auth_session.commit()


def authorize_user_list_access(
    auth_session: Session, list_id: int, user: UserAccount | None
) -> None:
    owner = auth_session.get(UserListOwner, list_id)
    if owner is None:
        return
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required for this user list",
        )
    if user.role != "admin" and owner.owner_user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="not authorized to access this user list",
        )


def filter_visible_list_ids(
    auth_session: Session, list_ids: list[int], user: UserAccount | None
) -> set[int]:
    if not list_ids:
        return set()
    if user is not None and user.role == "admin":
        return set(list_ids)
    owners = {
        row.list_id: row.owner_user_id
        for row in auth_session.query(UserListOwner)
        .filter(UserListOwner.list_id.in_(list_ids))
        .all()
    }
    visible: set[int] = set()
    for list_id in list_ids:
        owner_id = owners.get(list_id)
        if owner_id is None:
            visible.add(list_id)
        elif user is not None and owner_id == user.id:
            visible.add(list_id)
    return visible


def get_or_create_itinerary_share(
    auth_session: Session, itinerary_id: int, user: UserAccount | None
) -> ItineraryShare:
    existing = (
        auth_session.query(ItineraryShare)
        .filter(ItineraryShare.itinerary_id == itinerary_id)
        .one_or_none()
    )
    if existing is not None:
        return existing
    row = ItineraryShare(
        share_token=generate_session_token(),
        itinerary_id=itinerary_id,
        owner_user_id=user.id if user is not None else None,
    )
    auth_session.add(row)
    auth_session.commit()
    auth_session.refresh(row)
    return row


def resolve_share_token(auth_session: Session, share_token: str) -> ItineraryShare | None:
    token = (share_token or "").strip()
    if not token:
        return None
    return auth_session.get(ItineraryShare, token)


@router.post("/register", response_model=AuthOut, status_code=status.HTTP_201_CREATED)
def register_user(
    payload: RegisterIn,
    response: Response,
    auth_session: AuthDbSession,
    settings: SettingsDep,
) -> AuthOut:
    existing = (
        auth_session.query(UserAccount)
        .filter(UserAccount.email == payload.email)
        .one_or_none()
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="an account with this email already exists",
        )
    user = UserAccount(
        email=payload.email,
        name=payload.name,
        password_hash=hash_password(payload.password),
        role="traveler",
        is_active=True,
    )
    auth_session.add(user)
    auth_session.commit()
    auth_session.refresh(user)
    token = _issue_session(auth_session, user, settings)
    _set_session_cookie(response, token, settings)
    return AuthOut(user=UserOut.model_validate(user), access_token=token)


@router.post("/login", response_model=AuthOut)
def login_user(
    payload: LoginIn,
    response: Response,
    auth_session: AuthDbSession,
    settings: SettingsDep,
) -> AuthOut:
    user = (
        auth_session.query(UserAccount)
        .filter(UserAccount.email == payload.email)
        .one_or_none()
    )
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid email or password",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="user account is disabled",
        )
    token = _issue_session(auth_session, user, settings)
    _set_session_cookie(response, token, settings)
    return AuthOut(user=UserOut.model_validate(user), access_token=token)


@router.post("/logout")
def logout_user(
    request: Request,
    response: Response,
    auth_session: AuthDbSession,
    _current_user: CurrentUserDep,
) -> dict:
    raw_token = extract_session_token(request)
    if raw_token:
        sess = auth_session.get(UserSession, hash_token(raw_token))
        if sess is not None:
            sess.revoked = True
            auth_session.commit()
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"status": "ok"}


@router.get("/me", response_model=UserOut)
def get_me(current_user: CurrentUserDep) -> UserOut:
    return UserOut.model_validate(current_user)


@router.get("/users", response_model=list[UserOut])
def list_users(
    _admin: AdminUserDep,
    auth_session: AuthDbSession,
) -> list[UserOut]:
    rows = auth_session.query(UserAccount).order_by(UserAccount.id).all()
    return [UserOut.model_validate(row) for row in rows]


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: UserPatchIn,
    _admin: AdminUserDep,
    auth_session: AuthDbSession,
) -> UserOut:
    user = auth_session.get(UserAccount, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    if payload.role is not None:
        user.role = payload.role
    if payload.is_active is not None:
        user.is_active = payload.is_active
        if not payload.is_active:
            auth_session.query(UserSession).filter(UserSession.user_id == user.id).update(
                {"revoked": True}
            )
    auth_session.commit()
    auth_session.refresh(user)
    return UserOut.model_validate(user)
