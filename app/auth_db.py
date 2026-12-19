"""Separate SQLite auth database, password hashing, and session/ownership models."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime
from pathlib import Path

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    create_engine,
    event,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.config import get_settings
from app.timeutil import utcnow

PBKDF2_ITERATIONS = 200_000


class AuthBase(DeclarativeBase):
    pass


class UserAccount(AuthBase):
    __tablename__ = "user_account"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String, unique=True, index=True)
    name: Mapped[str] = mapped_column(String)
    password_hash: Mapped[str] = mapped_column(String)
    role: Mapped[str] = mapped_column(String, default="traveler")  # traveler | admin
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UserSession(AuthBase):
    __tablename__ = "user_session"

    token_hash: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class ItineraryOwner(AuthBase):
    __tablename__ = "itinerary_owner"

    itinerary_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ItineraryShare(AuthBase):
    __tablename__ = "itinerary_share"

    token: Mapped[str] = mapped_column(String, primary_key=True)
    itinerary_id: Mapped[int] = mapped_column(Integer, index=True)
    created_by: Mapped[int] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class UserListOwner(AuthBase):
    __tablename__ = "user_list_owner"

    list_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


def hash_password(password: str) -> str:
    """Hash a password using salted PBKDF2-HMAC-SHA256."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    digest_b64 = base64.b64encode(digest).decode("ascii")
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt_b64}${digest_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2 hash in constant time."""
    try:
        scheme, iter_text, salt_b64, digest_b64 = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_text)
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(digest_b64.encode("ascii"))
    except Exception:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, expected)


def hash_token(raw_token: str) -> str:
    """Derive a deterministic SHA-256 lookup key for a bearer/cookie session token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_session_token() -> str:
    """Generate an opaque URL-safe session token."""
    return secrets.token_urlsafe(32)


_auth_engine: Engine | None = None
_auth_engine_path: Path | None = None
_auth_session_factory: sessionmaker[Session] | None = None


def _enable_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def reset_auth_db() -> None:
    """Dispose cached auth engine/session factory (used by tests when DB paths change)."""
    global _auth_engine, _auth_engine_path, _auth_session_factory
    if _auth_engine is not None:
        _auth_engine.dispose()
    _auth_engine = None
    _auth_engine_path = None
    _auth_session_factory = None


def get_auth_engine() -> Engine:
    global _auth_engine, _auth_engine_path, _auth_session_factory
    target = get_settings().resolved_auth_db_path
    if _auth_engine is None or _auth_engine_path != target:
        if _auth_engine is not None:
            _auth_engine.dispose()
        target.parent.mkdir(parents=True, exist_ok=True)
        _auth_engine = create_engine(
            f"sqlite:///{target}",
            connect_args={"check_same_thread": False},
        )
        event.listen(_auth_engine, "connect", _enable_sqlite_pragmas)
        AuthBase.metadata.create_all(_auth_engine)
        _auth_engine_path = target
        _auth_session_factory = None
    return _auth_engine


def get_auth_session_factory() -> sessionmaker[Session]:
    global _auth_session_factory
    engine = get_auth_engine()
    if _auth_session_factory is None:
        _auth_session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    return _auth_session_factory


def init_auth_db() -> None:
    engine = get_auth_engine()
    AuthBase.metadata.create_all(engine)
