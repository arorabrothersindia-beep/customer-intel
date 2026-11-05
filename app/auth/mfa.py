"""Second factor for sign-in: authenticator-app codes plus single-use recovery codes.

The TOTP secret is stored encrypted with the PII vault key, bound to tenant and user.
Recovery codes are kept only as SHA-256 hashes and shown once, at enrollment.
"""

import datetime as dt
import uuid

import segno
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app import audit
from app.auth import totp
from app.models import User, UserSession
from app.pii.crypto import PiiCipher


def _context(user: User) -> bytes:
    return f"totp|{user.tenant_id}|{user.id}".encode()


def start_enrollment(db: Session, cipher: PiiCipher, user: User) -> str:
    """New pending secret; replaces any earlier unfinished enrollment."""
    secret = totp.new_secret()
    user.totp_pending_enc = cipher.encrypt(secret, context=_context(user))
    db.flush()
    return secret


def pending_secret(cipher: PiiCipher, user: User) -> str | None:
    if user.totp_pending_enc is None:
        return None
    return cipher.decrypt(user.totp_pending_enc, context=_context(user))


def confirm_enrollment(
    db: Session, cipher: PiiCipher, user: User, code: str, *, ip: str | None
) -> list[str] | None:
    """Turn 2FA on when `code` matches the pending secret. Returns the recovery codes."""
    secret = pending_secret(cipher, user)
    if secret is None:
        return None
    counter = totp.verify(secret, code, last_counter=None)
    if counter is None:
        return None
    codes = totp.new_recovery_codes()
    user.totp_secret_enc = user.totp_pending_enc
    user.totp_pending_enc = None
    user.totp_enabled_at = dt.datetime.now(dt.UTC)
    user.totp_last_counter = counter
    user.recovery_hashes = [totp.hash_recovery(c) for c in codes]
    audit.record(db, tenant_id=user.tenant_id, user_id=user.id, action="auth.2fa_enabled", ip=ip)
    return codes


def verify_factor(db: Session, cipher: PiiCipher, user: User, code: str) -> bool:
    """Check an authenticator code (no replays) or burn a recovery code."""
    if user.totp_secret_enc is None:
        return False
    secret = cipher.decrypt(user.totp_secret_enc, context=_context(user))
    counter = totp.verify(secret, code, last_counter=user.totp_last_counter)
    if counter is not None:
        user.totp_last_counter = counter
        return True
    hashed = totp.hash_recovery(code)
    if hashed in user.recovery_hashes:
        user.recovery_hashes = [h for h in user.recovery_hashes if h != hashed]
        audit.record(
            db,
            tenant_id=user.tenant_id,
            user_id=user.id,
            action="auth.recovery_code_used",
            details={"remaining": len(user.recovery_hashes)},
        )
        return True
    return False


def reset(db: Session, user: User, *, changed_by: uuid.UUID | None, ip: str | None) -> None:
    """Remove 2FA (lost device). The user must enroll again at next sign-in if required."""
    user.totp_secret_enc = None
    user.totp_pending_enc = None
    user.totp_enabled_at = None
    user.totp_last_counter = None
    user.recovery_hashes = []
    # Whoever holds a session now could enroll their own authenticator (sec-5): re-enrolling
    # starts from a fresh password sign-in, as after a password reset.
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))
    audit.record(
        db,
        tenant_id=user.tenant_id,
        user_id=changed_by,
        action="auth.2fa_reset",
        target=str(user.id),
        ip=ip,
    )


def qr_data_uri(uri: str) -> str:
    return segno.make(uri, error="m").svg_data_uri(scale=5, border=2)
