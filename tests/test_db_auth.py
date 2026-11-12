import datetime as dt
import hashlib

import pytest

from app.auth.service import (
    RateLimitedError,
    UserExistsError,
    create_user,
    resolve_session,
    set_active,
    sign_in,
)
from app.config import get_settings
from app.db.session import system_session
from app.models import User, UserSession
from tests.factories import PASSWORD, seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")


def _sign_in(email: str, password: str, ip: str = "10.0.0.1") -> str | None:
    with system_session() as db:
        result = sign_in(db, get_settings(), email=email, password=password, ip=ip)
    return result[0] if result else None


def test_sign_in_and_resolve_session() -> None:
    seed = seed_tenant("A", "admin@a.test")

    token = _sign_in(" Admin@A.test ", PASSWORD)

    assert token is not None
    with system_session() as db:
        ctx = resolve_session(db, get_settings(), token)
        stored = db.get(UserSession, hashlib.sha256(token.encode()).hexdigest())
        user = db.get(User, seed.admin_id)
    assert ctx is not None
    assert (ctx.tenant_id, ctx.role, ctx.email) == (seed.tenant_id, "admin", "admin@a.test")
    assert stored is not None  # only the hash is stored
    assert user is not None
    assert user.password_hash.startswith("$argon2id$")


@pytest.mark.parametrize(
    ("email", "password"), [("admin@a.test", "wrong"), ("nobody@a.test", PASSWORD)]
)
def test_bad_credentials_rejected(email: str, password: str) -> None:
    seed_tenant("A", "admin@a.test")

    assert _sign_in(email, password) is None


def test_rate_limit_after_repeated_failures() -> None:
    seed_tenant("A", "admin@a.test")
    for _ in range(get_settings().login_max_failures_per_email):
        assert _sign_in("admin@a.test", "wrong") is None

    with pytest.raises(RateLimitedError):
        _sign_in("admin@a.test", PASSWORD)


def test_deactivated_user_loses_sessions_and_access() -> None:
    seed = seed_tenant("A", "admin@a.test")
    token = _sign_in("admin@a.test", PASSWORD)
    assert token is not None

    with system_session() as db:
        user = db.get(User, seed.admin_id)
        assert user is not None
        set_active(db, user=user, active=False, changed_by=seed.admin_id, ip=None)
        db.commit()
        assert resolve_session(db, get_settings(), token) is None
    assert _sign_in("admin@a.test", PASSWORD) is None


def test_expired_session_rejected() -> None:
    seed_tenant("A", "admin@a.test")
    token = _sign_in("admin@a.test", PASSWORD)
    assert token is not None

    with system_session() as db:
        for row in db.query(UserSession):
            row.expires_at = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
        db.commit()
        assert resolve_session(db, get_settings(), token) is None


def test_email_unique_across_tenants() -> None:
    seed_tenant("A", "admin@a.test")
    b = seed_tenant("B", "admin@b.test")

    with system_session() as db, pytest.raises(UserExistsError):
        create_user(
            db,
            tenant_id=b.tenant_id,
            email="ADMIN@a.test",
            password=PASSWORD,
            role="rep",
            created_by=None,
        )


def test_failures_from_one_place_do_not_lock_the_account_elsewhere() -> None:
    """Audit M2: someone who knows the admin's email and keeps typing wrong passwords blocks
    only their own address; the admin still signs in from the office."""
    seed_tenant("A", "admin@a.test")
    for _ in range(get_settings().login_max_failures_per_email):
        assert _sign_in("admin@a.test", "wrong", ip="203.0.113.9") is None
    with pytest.raises(RateLimitedError):
        _sign_in("admin@a.test", PASSWORD, ip="203.0.113.9")
    assert _sign_in("admin@a.test", PASSWORD, ip="10.0.0.1") is not None


def test_slow_guessing_across_many_addresses_is_still_stopped() -> None:
    settings = get_settings()
    seed_tenant("A", "admin@a.test")
    per_place = settings.login_max_failures_per_email - 1  # each place stays under its limit
    for attempt in range(settings.login_max_failures_per_account):
        assert _sign_in("admin@a.test", "wrong", ip=f"198.51.100.{attempt // per_place}") is None
    with pytest.raises(RateLimitedError):
        _sign_in("admin@a.test", PASSWORD, ip="10.0.0.1")


@pytest.mark.parametrize(
    "password",
    [
        "Password2026!",
        "aaaaaaaaaaaa",
        "123456789012",
        "qwertyuiopas",
        "Diamonds!!2026",
        "admin.lgd2026",
    ],
)
def test_common_and_patterned_passwords_are_refused(password: str) -> None:
    """Audit L7: with two-step sign-in off (D90), the password is the only lock."""
    from app.auth.passwords import WeakPasswordError, check_strength

    with pytest.raises(WeakPasswordError):
        check_strength(password, "admin.lgd@lgd.test")


def test_a_long_unusual_password_passes_and_old_ones_still_sign_in() -> None:
    from app.auth.passwords import check_strength, rehash, verify_password

    check_strength("tidal-otter-lantern", "finn@lgd.test")
    old = rehash("password1234")  # set before the rules: re-hashing does not judge it
    assert verify_password(old, "password1234")


def test_a_sign_in_form_posted_from_another_site_is_refused() -> None:
    """Audit L6: no session yet, so no CSRF token; the browser's own headers say where the
    form came from."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    seed_tenant("A", "admin@a.test")
    client = TestClient(create_app(), follow_redirects=False)
    form = {"email": "admin@a.test", "password": PASSWORD}
    assert (
        client.post("/login", data=form, headers={"Sec-Fetch-Site": "cross-site"}).status_code
        == 403
    )
    assert (
        client.post("/login", data=form, headers={"Origin": "https://evil.test"}).status_code == 403
    )
    assert (
        client.post("/login", data=form, headers={"Origin": "http://testserver"}).status_code == 303
    )
    assert client.post("/login", data=form).status_code == 303  # no headers: a script, a test
