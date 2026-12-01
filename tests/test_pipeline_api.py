"""Steps 9-10: the priority score, and one customer's research as JSON."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.research.priority import score
from tests.factories import PASSWORD, add_customer, add_user, seed_tenant

TODAY = dt.date(2026, 10, 29)


def test_score_adds_up_reasons_and_caps_at_100() -> None:
    total, parts = score(
        last_sale=dt.date(2026, 3, 1), segment_kind="wholesaler", website_confirmed=True,
        trade={"lab_grown": True, "loose_diamonds": True, "bridal": True, "signals": True},
        web_facts=25, today=TODAY,
    )  # fmt: skip
    assert total == 95  # 25 + 10 + 10 + 15 + 10 + 10 + 5 + 10 (web facts count at most 10)
    reasons = [p["reason"] for p in parts["parts"]]
    assert reasons[0] == "ordered in the last two years"
    assert "already sells lab-grown diamonds" in reasons
    assert sum(p["points"] for p in parts["parts"]) == total

    low, low_parts = score(
        last_sale=None, segment_kind=None, website_confirmed=False, trade={}, web_facts=0,
        today=TODAY,
    )  # fmt: skip
    # No date and no proof the file said "none": unknown, not "never" (audit H2).
    assert (low, [p["reason"] for p in low_parts["parts"]]) == (10, ["order history not on file"])
    _, never_parts = score(
        last_sale=None, segment_kind=None, website_confirmed=False, trade={}, web_facts=0,
        today=TODAY, history="never",
    )  # fmt: skip
    assert [p["reason"] for p in never_parts["parts"]] == ["has never ordered"]


def _client(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


@pytest.mark.usefixtures("db_clean")
def test_one_customers_report_reads_as_json_in_its_own_workspace() -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    add_user(seed, "rep@lgd.test", "rep")
    customer_id = add_customer(seed, "Harbour Luxe")

    report = _client("rep@lgd.test").get(f"/customer/{customer_id}/report").json()
    assert (report["id"], report["company"], report["status"]) == (
        str(customer_id), "Harbour Luxe", "not_started",
    )  # fmt: skip
    assert report["report"] is None
    seed_tenant("Other", "admin@other.test")
    assert _client("admin@other.test").get(f"/customer/{customer_id}/report").status_code == 404
