import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import mfa, totp
from app.config import get_settings
from app.db.session import system_session
from app.main import create_app
from app.models import AuditLog, User
from app.web.deps import get_cipher
from tests.factories import PASSWORD, add_user, seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")


@pytest.fixture
def enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REQUIRE_ADMIN_2FA", "true")
    get_settings.cache_clear()


def _client() -> TestClient:
    return TestClient(create_app(), follow_redirects=False)


def _login(client: TestClient, email: str) -> str:
    response = client.post("/login", data={"email": email, "password": PASSWORD})
    assert response.status_code == 303, response.text
    return response.headers["location"]


def _csrf(text: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', text)
    assert match
    return match.group(1)


def _enroll(client: TestClient) -> tuple[str, int, list[str]]:
    page = client.get("/account/2fa")
    assert page.status_code == 200
    match = re.search(r"<code>([A-Z2-7]+)</code>", page.text)
    assert match
    assert 'src="data:image/svg+xml' in page.text
    secret = match.group(1)
    wrong = client.post("/account/2fa", data={"csrf_token": _csrf(page.text), "code": "000000"})
    assert wrong.status_code == 400
    counter = totp.counter_now()
    code = totp.code_at(secret, counter)
    done = client.post("/account/2fa", data={"csrf_token": _csrf(page.text), "code": code})
    assert done.status_code == 200
    assert "Save your recovery codes" in done.text
    codes = re.findall(r"\b[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}\b", done.text)
    assert len(codes) == 10
    return secret, counter, codes


def _logout(client: TestClient) -> None:
    client.post("/logout")
    client.cookies.clear()


@pytest.mark.usefixtures("enforced")
def test_admin_must_enroll_then_signs_in_with_code() -> None:
    seed = seed_tenant("A", "admin@a.test")
    client = _client()

    assert _login(client, seed.admin_email) == "/dashboard"
    assert client.get("/batches").headers["location"] == "/account/2fa"
    assert client.get("/admin/users").headers["location"] == "/account/2fa"
    secret, counter, codes = _enroll(client)
    assert client.get("/batches").status_code == 200

    _logout(client)
    assert _login(client, seed.admin_email) == "/login/2fa"
    assert client.get("/batches").headers["location"].startswith("/login")  # pending grants nothing
    assert client.get("/login/2fa").status_code == 200
    replay = totp.code_at(secret, counter)  # the code used at enrollment
    assert client.post("/login/2fa", data={"code": replay}).status_code == 401
    following = totp.code_at(secret, counter + 1)
    assert client.post("/login/2fa", data={"code": following}).headers["location"] == "/dashboard"
    assert client.get("/batches").status_code == 200

    # A recovery code works once.
    _logout(client)
    _login(client, seed.admin_email)
    assert client.post("/login/2fa", data={"code": codes[0].upper()}).status_code == 303
    _logout(client)
    _login(client, seed.admin_email)
    assert client.post("/login/2fa", data={"code": codes[0]}).status_code == 401

    with system_session() as db:
        user = db.get(User, seed.admin_id)
        assert user is not None
        assert len(user.recovery_hashes) == 9
        assert user.totp_secret_enc is not None
        assert secret.encode() not in user.totp_secret_enc
        actions = set(db.scalars(select(AuditLog.action)))
    assert {"auth.2fa_enabled", "auth.2fa_failed", "auth.recovery_code_used"} <= actions


@pytest.mark.usefixtures("enforced")
def test_reps_are_not_forced_and_wrong_codes_are_rate_limited() -> None:
    seed = seed_tenant("A", "admin@a.test")
    add_user(seed, "rep@a.test", "rep")
    rep = _client()
    _login(rep, "rep@a.test")
    assert rep.get("/batches").status_code == 200

    client = _client()
    _login(client, seed.admin_email)
    _enroll(client)
    _logout(client)
    _login(client, seed.admin_email)
    statuses = [client.post("/login/2fa", data={"code": "123456"}).status_code for _ in range(6)]
    assert statuses[-1] == 429
    assert set(statuses[:-1]) <= {401, 429}


def test_admin_resets_another_users_two_factor() -> None:
    seed = seed_tenant("A", "admin@a.test")
    other_id = add_user(seed, "admin2@a.test", "admin")
    with system_session() as db:
        other = db.get(User, other_id)
        assert other is not None
        secret = mfa.start_enrollment(db, get_cipher(), other)
        assert mfa.confirm_enrollment(
            db, get_cipher(), other, totp.code_at(secret, totp.counter_now()), ip=None
        )
        db.commit()

    client = _client()
    _login(client, seed.admin_email)
    page = client.get("/admin/users")
    assert "Reset two-step" in page.text
    response = client.post(
        f"/admin/users/{other_id}/reset-2fa",
        data={"csrf_token": _csrf(page.text), "confirm": "yes"},
    )
    assert response.status_code == 303
    with system_session() as db:
        other = db.get(User, other_id)
        assert other is not None
        assert other.totp_enabled_at is None
        assert other.recovery_hashes == []
    assert _login(_client(), "admin2@a.test") == "/dashboard"
