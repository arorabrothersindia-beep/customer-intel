"""Sign-in, sessions and login rate limiting. Sessions are server-side and revocable."""

import datetime as dt
import hashlib
import secrets
import uuid
from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import audit
from app.auth.passwords import hash_password, needs_rehash, verify_password
from app.config import Settings
from app.models import LoginAttempt, Role, User, UserSession


class RateLimitedError(Exception):
    pass


class UserExistsError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AuthContext:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    role: Role
    csrf_token: str


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_email(email: str) -> str:
    return email.strip().casefold()


def _recent_failures(db: Session, settings: Settings, *, email: str, ip: str | None) -> bool:
    since = _now() - dt.timedelta(minutes=settings.login_window_minutes)
    failed = (
        select(func.count())
        .select_from(LoginAttempt)
        .where(LoginAttempt.succeeded.is_(False), LoginAttempt.attempted_at >= since)
    )
    by_email = db.scalar(failed.where(LoginAttempt.email == email)) or 0
    by_ip = 0
    if ip:
        by_ip = db.scalar(failed.where(LoginAttempt.ip == ip)) or 0
    return (
        by_email >= settings.login_max_failures_per_email
        or by_ip >= settings.login_max_failures_per_ip
    )


def sign_in(
    db: Session, settings: Settings, *, email: str, password: str, ip: str | None
) -> tuple[str, AuthContext] | None:
    """Return (session token, context) or None. Raises RateLimitedError when throttled.

    `db` must be a system session: the user's tenant is unknown until the lookup.
    """
    email = normalize_email(email)
    if _recent_failures(db, settings, email=email, ip=ip):
        raise RateLimitedError
    user = db.scalar(select(User).where(User.email == email))
    ok = verify_password(user.password_hash if user else None, password)
    db.add(LoginAttempt(email=email, ip=ip, succeeded=ok and user is not None and user.active))
    if user is None or not ok or not user.active:
        if user is not None:
            audit.record(db, tenant_id=user.tenant_id, user_id=user.id, action="auth.failed", ip=ip)
        db.commit()
        return None

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    now = _now()
    user.last_login_at = now
    token = secrets.token_urlsafe(32)
    session_row = UserSession(
        token_hash=_token_hash(token),
        tenant_id=user.tenant_id,
        user_id=user.id,
        csrf_token=secrets.token_urlsafe(32),
        expires_at=now + dt.timedelta(hours=settings.session_absolute_hours),
        last_seen_at=now,
        ip=ip,
    )
    db.add(session_row)
    audit.record(db, tenant_id=user.tenant_id, user_id=user.id, action="auth.signed_in", ip=ip)
    db.commit()
    return token, AuthContext(
        user.id, user.tenant_id, user.email, user.role, session_row.csrf_token
    )


def resolve_session(db: Session, settings: Settings, token: str) -> AuthContext | None:
    """Look up a session token (system session). Expired or idle sessions are deleted."""
    row = db.get(UserSession, _token_hash(token))
    if row is None:
        return None
    now = _now()
    idle_limit = row.last_seen_at + dt.timedelta(minutes=settings.session_idle_minutes)
    user = db.get(User, row.user_id)
    if now >= row.expires_at or now >= idle_limit or user is None or not user.active:
        db.delete(row)
        db.commit()
        return None
    if now - row.last_seen_at > dt.timedelta(minutes=1):
        row.last_seen_at = now
        db.commit()
    return AuthContext(user.id, user.tenant_id, user.email, user.role, row.csrf_token)


def sign_out(db: Session, token: str) -> None:
    db.execute(delete(UserSession).where(UserSession.token_hash == _token_hash(token)))
    db.commit()


def create_user(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    email: str,
    password: str,
    role: Role,
    created_by: uuid.UUID | None,
    ip: str | None = None,
) -> User:
    email = normalize_email(email)
    exists = db.scalar(
        select(User.id).where(User.email == email).execution_options(all_tenants=True)
    )
    if exists is not None:
        raise UserExistsError("A user with this email already exists")
    user = User(tenant_id=tenant_id, email=email, password_hash=hash_password(password), role=role)
    db.add(user)
    db.flush()
    audit.record(
        db,
        tenant_id=tenant_id,
        user_id=created_by,
        action="user.created",
        target=str(user.id),
        ip=ip,
        details={"role": role},
    )
    return user


def set_active(
    db: Session, *, user: User, active: bool, changed_by: uuid.UUID, ip: str | None
) -> None:
    user.active = active
    if not active:
        db.execute(delete(UserSession).where(UserSession.user_id == user.id))
    audit.record(
        db,
        tenant_id=user.tenant_id,
        user_id=changed_by,
        action="user.activated" if active else "user.deactivated",
        target=str(user.id),
        ip=ip,
    )
