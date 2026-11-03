"""Command palette lookup (D72): customers and lists by name, inside the signed-in workspace,
with company-level fields only."""

import pytest

from tests.factories import add_user, seed_tenant
from tests.test_calls import briefed, signed_in
from tests.test_research_queue import make_batch

pytestmark = pytest.mark.usefixtures("db_clean")


def test_lookup_finds_customers_and_lists_in_this_workspace_only() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    [customer_id] = briefed(seed, 1)  # "Co 0" in list "f.csv"
    make_batch(seed_tenant("B", "b@b.test"), 1)  # another workspace's own "Co 0"

    rep = signed_in("rep@a.test")
    found = rep.get("/lookup?q=co").json()["results"]
    assert [r["href"] for r in found] == [f"/customers/{customer_id}/report"]
    assert found[0]["label"] == "Co 0"
    assert set(found[0]) == {"label", "detail", "href"}  # nothing personal

    lists = rep.get("/lookup?q=f.cs").json()["results"]
    assert [r["detail"] for r in lists] == ["List"]  # this workspace's list only

    assert rep.get("/lookup?q=").status_code == 422
    assert rep.get("/lookup?q=%25").json()["results"] == []  # wildcards are not a search


def test_lookup_needs_a_session() -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    assert TestClient(create_app(), follow_redirects=False).get("/lookup?q=co").status_code in (
        303,
        401,
    )
