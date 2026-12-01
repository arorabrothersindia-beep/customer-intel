"""Sign-in, sessions and login rate limiting. Sessions are server-side and revocable."""

import datetime as dt
import hashlib
import secrets
import uuid
from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import audit
from app.auth.passwords import (
    WeakPasswordError,
    hash_password,
    needs_rehash,
    rehash,
    verify_password,
)
from app.config import Settings
from app.models import Customer, LoginAttempt, Role, User, UserSession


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
    must_change_password: bool = False  # someone else set it; change before anything else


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
    # Keyed on the account and the address together (audit M2): five wrong passwords from one
    # place block that place, not the account, so knowing someone's email no longer locks them
    # out. A much higher cap per account across all addresses still stops slow, spread guessing.
    same_place = LoginAttempt.ip == ip if ip else LoginAttempt.ip.is_(None)
    by_email_here = db.scalar(failed.where(LoginAttempt.email == email, same_place)) or 0
    by_email = db.scalar(failed.where(LoginAttempt.email == email)) or 0
    by_ip = db.scalar(failed.where(LoginAttempt.ip == ip)) or 0 if ip else 0
    return (
        by_email_here >= settings.login_max_failures_per_email
        or by_ip >= settings.login_max_failures_per_ip
        or by_email >= settings.login_max_failures_per_account
    )


def sign_in(
    db: Session, settings: Settings, *, email: str, password: str, ip: str | None
) -> tuple[str, AuthContext] | None:
    """Return (session token, context) or None. Raises RateLimitedError when throttled.

    `db` must be a system session: the user's tenant is unknown until the lookup.
    """
    email = normalize_email(email)
    _one_attempt_at_a_time(db, email)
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
        user.password_hash = rehash(password)
    token, session_row = _new_session(db, settings, user, ip=ip)
    db.commit()
    return token, _context(user, session_row)


def _one_attempt_at_a_time(db: Session, email: str) -> None:
    """Serialise sign-in attempts per address until this transaction ends (sec-6). Counting
    failures and then recording one is not atomic: a burst of parallel requests all saw the
    old count and got far more guesses than the limit allows."""
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"login:{email}"))))


def _context(user: User, row: UserSession) -> AuthContext:
    return AuthContext(
        user.id,
        user.tenant_id,
        user.email,
        user.role,
        row.csrf_token,
        must_change_password=user.must_change_password,
    )


def _new_session(
    db: Session, settings: Settings, user: User, *, ip: str | None
) -> tuple[str, UserSession]:
    """Create a signed-in session."""
    now = _now()
    lifetime = dt.timedelta(hours=settings.session_absolute_hours)
    token = secrets.token_urlsafe(32)
    row = UserSession(
        token_hash=_token_hash(token),
        tenant_id=user.tenant_id,
        user_id=user.id,
        csrf_token=secrets.token_urlsafe(32),
        expires_at=now + lifetime,
        last_seen_at=now,
        ip=ip,
    )
    db.add(row)
    user.last_login_at = now
    audit.record(db, tenant_id=user.tenant_id, user_id=user.id, action="auth.signed_in", ip=ip)
    return token, row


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
    return _context(user, row)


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
    display_name: str | None = None,
) -> User:
    email = normalize_email(email)
    exists = db.scalar(
        select(User.id).where(User.email == email).execution_options(all_tenants=True)
    )
    if exists is not None:
        raise UserExistsError("A user with this email already exists")
    user = User(
        tenant_id=tenant_id,
        email=email,
        display_name=clean_display_name(display_name),
        password_hash=hash_password(password, email),
        role=role,
        # An admin chose it, so the user replaces it at first sign-in. Bootstrap (CLI) doesn't.
        must_change_password=created_by is not None,
    )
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
        # Their customers go back to everyone (feat-4): left assigned, they dropped out of
        # every other rep's queue, follow-ups included.
        for customer in db.scalars(select(Customer).where(Customer.owner_id == user.id)):
            customer.owner_id = None
            audit.record(
                db, tenant_id=customer.tenant_id, user_id=changed_by, action="customer.assigned",
                target=str(customer.id), ip=ip, details={"owner": None, "reason": "deactivated"},
            )  # fmt: skip
    audit.record(
        db,
        tenant_id=user.tenant_id,
        user_id=changed_by,
        action="user.activated" if active else "user.deactivated",
        target=str(user.id),
        ip=ip,
    )


class LastAdminError(ValueError):
    pass


def clean_display_name(name: str | None) -> str | None:
    return " ".join((name or "").split())[:120] or None


def change_role(
    db: Session, *, user: User, role: Role, changed_by: uuid.UUID, ip: str | None
) -> bool:
    """Give a user another role; returns False if nothing changed. A workspace always keeps
    one active admin, so demoting the last one raises LastAdminError."""
    if user.role == role:
        return False
    if user.role == "admin" and user.active:
        admins = db.scalar(
            select(func.count())
            .select_from(User)
            .where(User.tenant_id == user.tenant_id, User.role == "admin", User.active.is_(True))
        )
        if (admins or 0) <= 1:
            raise LastAdminError(
                "Keep at least one active sales admin. Make someone else one first."
            )
    previous, user.role = user.role, role
    audit.record(
        db,
        tenant_id=user.tenant_id,
        user_id=changed_by,
        action="user.role_changed",
        target=str(user.id),
        ip=ip,
        details={"from": previous, "to": role},
    )
    return True


def set_display_name(
    db: Session, *, user: User, name: str, changed_by: uuid.UUID, ip: str | None
) -> None:
    user.display_name = clean_display_name(name)
    audit.record(
        db, tenant_id=user.tenant_id, user_id=changed_by, action="user.renamed",
        target=str(user.id), ip=ip,
    )  # fmt: skip


class WrongPasswordError(ValueError):
    pass


def change_password(
    db: Session, *, user: User, current: str, new: str, keep_token: str | None, ip: str | None
) -> None:
    """Replace the password and sign out every other session. Raises WrongPasswordError or
    WeakPasswordError (from hash_password)."""
    if not verify_password(user.password_hash, current):
        audit.record(
            db,
            tenant_id=user.tenant_id,
            user_id=user.id,
            action="auth.password_change_failed",
            ip=ip,
        )
        raise WrongPasswordError("Your current password is not right.")
    if new == current:
        raise WeakPasswordError("Choose a password different from the current one.")
    user.password_hash = hash_password(new, user.email)
    user.must_change_password = False
    others = delete(UserSession).where(UserSession.user_id == user.id)
    if keep_token:
        others = others.where(UserSession.token_hash != _token_hash(keep_token))
    db.execute(others)
    audit.record(
        db, tenant_id=user.tenant_id, user_id=user.id, action="auth.password_changed", ip=ip
    )


def reset_password(db: Session, *, user: User, changed_by: uuid.UUID, ip: str | None) -> str:
    """Admin reset: a fresh temporary password (shown once), all sessions ended, and the user
    must choose their own at next sign-in."""
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    temporary = "-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(3))
    user.password_hash = hash_password(temporary)
    user.must_change_password = True
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))
    audit.record(
        db,
        tenant_id=user.tenant_id,
        user_id=changed_by,
        action="auth.password_reset",
        target=str(user.id),
        ip=ip,
    )
    return temporary
