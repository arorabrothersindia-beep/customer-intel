"""When the database is down, people see what is wrong and what to do, not a bare 500."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.main import create_app
from app.web import routes_auth


def test_a_stopped_database_says_so_and_how_to_start_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(*_: object, **__: object) -> None:
        raise OperationalError("SELECT 1", None, Exception("connection timeout expired"))

    monkeypatch.setattr(routes_auth, "sign_in", unreachable)
    client = TestClient(create_app(), raise_server_exceptions=False)
    page = client.post("/login", data={"email": "a@a.test", "password": "secret-password-1"})
    assert page.status_code == 503
    assert "can&#39;t reach its database" in page.text or "can't reach its database" in page.text
    assert "start.bat" in page.text
    assert "Something went wrong on our side" not in page.text
    api = client.post(
        "/login",
        data={"email": "a@a.test", "password": "x"},
        headers={"accept": "application/json"},
    )
    assert api.status_code == 503
