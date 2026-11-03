"""Call outcomes (D70): a logged call moves the customer out of the queue until due again,
follow-ups come back first, and calls show on the briefing, dashboard and privacy export."""

import datetime as dt
import re
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.calls import OUTCOMES, CallLogError, due_on, log_call, today
from app.db.session import system_session
from app.main import create_app
from app.models import AuditLog, CallLog, Customer, Report, ResearchRun
from tests.factories import PASSWORD, Seed, add_user, seed_tenant
from tests.test_research_queue import make_batch

pytestmark = pytest.mark.usefixtures("db_clean")


def _client(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _csrf(client: TestClient, path: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


def _briefed(seed: Seed, n: int) -> list[uuid.UUID]:
    """n customers with a briefing, best fit first (Co 0 scores highest)."""
    batch_id = make_batch(seed, n)
    with system_session() as db:
        customers = db.scalars(select(Customer).order_by(Customer.source_row)).all()
        for i, customer in enumerate(customers):
            customer.priority_score = 90 - i
            run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch_id,
                              status="partial", step="priority")  # fmt: skip
            db.add(run)
            db.flush()
            db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer.id,
                          version=1, summary_claims=[], pitch={}, dropped={}))  # fmt: skip
        db.commit()
        return [c.id for c in customers]


def _log(client: TestClient, customer_id: uuid.UUID, **form: str) -> Any:  # the client's Response
    token = _csrf(client, f"/customers/{customer_id}/brief")
    return client.post(f"/customers/{customer_id}/calls", data={"csrf_token": token, **form})


def test_each_outcome_rests_for_its_own_time_or_until_the_follow_up() -> None:
    called = dt.datetime(2026, 11, 4, 6, 0, tzinfo=dt.UTC)  # 11:30 in India
    for key, spec in OUTCOMES.items():
        call = CallLog(outcome=key, created_at=called, follow_up_on=None)
        assert due_on(call) == dt.date(2026, 11, 4) + dt.timedelta(days=spec.rest_days)
    with_date = CallLog(outcome="voicemail", created_at=called, follow_up_on=dt.date(2026, 11, 20))
    assert due_on(with_date) == dt.date(2026, 11, 20)


def test_a_call_back_needs_a_date_that_is_not_in_the_past() -> None:
    seed = seed_tenant("A", "a@a.test")
    [customer_id] = _briefed(seed, 1)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        with pytest.raises(CallLogError, match="day to call back"):
            log_call(
                db,
                customer=customer,
                user_id=seed.admin_id,
                note="",
                ip=None,
                outcome="call_back",
                follow_up_on=None,
            )
        with pytest.raises(CallLogError, match="in the past"):
            log_call(
                db,
                customer=customer,
                user_id=seed.admin_id,
                note="",
                ip=None,
                outcome="reached",
                follow_up_on=today() - dt.timedelta(days=1),
            )
        with pytest.raises(CallLogError, match="how the call went"):
            log_call(
                db,
                customer=customer,
                user_id=seed.admin_id,
                note="",
                ip=None,
                outcome="sold",
                follow_up_on=None,
            )


def test_a_logged_call_leaves_the_queue_until_due_and_follow_ups_come_first() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    first, second, third = _briefed(seed, 3)
    rep = _client("rep@a.test")

    saved = _log(rep, first, outcome="voicemail", note="Ask for Priya, buyer for melee")
    assert saved.headers["location"] == "/queue?done=call_logged"
    queue = rep.get("/queue").text
    assert f"/customers/{first}/report" not in queue  # resting for 3 days
    assert "1 customer called recently is hidden until due again" in queue
    everyone = rep.get("/queue?all=1").text
    assert f"/customers/{first}/report" in everyone
    assert "left a voicemail" in everyone
    assert "Ask for Priya" in everyone

    _log(rep, second, outcome="call_back", follow_up_on=today().isoformat())
    queue = rep.get("/queue").text
    assert "Follow-ups due" in queue
    assert queue.index(f"/customers/{second}/brief") < queue.index(f"/customers/{third}/report")
    assert queue.count(f"/customers/{second}/") == 1  # only in the follow-ups, not twice

    bad = _log(rep, third, outcome="call_back")
    assert bad.status_code == 400
    assert "Choose the day to call back" in bad.text

    with system_session() as db:
        logged = db.scalars(select(AuditLog).where(AuditLog.action == "call.logged")).all()
    assert {a.details["outcome"] for a in logged} == {"voicemail", "call_back"}
    assert all("note" not in a.details for a in logged)  # notes stay out of the audit trail


def test_the_briefing_shows_calls_and_only_the_caller_or_an_admin_removes_one() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    add_user(seed, "rep2@a.test", "rep")
    [customer_id] = _briefed(seed, 1)
    rep = _client("rep@a.test")
    _log(rep, customer_id, outcome="meeting", note="Demo on Friday")
    with system_session() as db:
        call = db.scalars(select(CallLog)).one()

    page = rep.get(f"/customers/{customer_id}/report").text
    assert "Meeting booked" in page
    assert "Demo on Friday" in page
    assert "rep" in page
    other = _client("rep2@a.test")
    denied = other.post(f"/calls/{call.id}/delete", data={"csrf_token": _csrf(other, "/queue")})
    assert denied.status_code == 403
    admin = _client(seed.admin_email)
    gone = admin.post(f"/calls/{call.id}/delete", data={"csrf_token": _csrf(admin, "/queue")})
    assert gone.headers["location"] == f"/customers/{customer_id}/report?done=call_removed#calls"
    with system_session() as db:
        assert db.scalars(select(CallLog)).all() == []


def test_calls_reach_the_dashboard_and_the_privacy_export() -> None:
    seed = seed_tenant("A", "a@a.test")
    first, second = _briefed(seed, 2)
    admin = _client(seed.admin_email)
    _log(admin, first, outcome="reached", note="Interested in sealed bags")
    _log(admin, second, outcome="call_back", follow_up_on=today().isoformat())

    dash = admin.get("/dashboard").text
    assert '<span class="kpi-label">Calls this week</span>' in dash
    assert '<b class="kpi-value">2</b>' in dash
    assert "Follow-ups due" in dash
    assert "logged 2 calls" in dash

    export = admin.get(f"/customers/{first}/access-export.json")
    assert export.status_code == 200
    assert export.json()["calls"][0]["note"] == "Interested in sealed bags"
