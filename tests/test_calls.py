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


def signed_in(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _csrf(client: TestClient, path: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


def briefed(seed: Seed, n: int) -> list[uuid.UUID]:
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


def post_call(client: TestClient, customer_id: uuid.UUID, **form: str) -> Any:  # a Response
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
    [customer_id] = briefed(seed, 1)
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
    first, second, third = briefed(seed, 3)
    rep = signed_in("rep@a.test")

    saved = post_call(rep, first, outcome="voicemail", note="Ask for Priya, buyer for melee")
    assert saved.headers["location"].startswith("/queue?done=call_logged&undo=/calls/")
    queue = rep.get("/queue").text
    assert f"/customers/{first}/report" not in queue  # resting for 3 days
    assert "1 customer called recently is hidden until due again" in queue
    everyone = rep.get("/queue?all=1").text
    assert f"/customers/{first}/report" in everyone
    assert "left a voicemail" in everyone
    assert "Ask for Priya" in everyone

    post_call(rep, second, outcome="call_back", follow_up_on=today().isoformat())
    queue = rep.get("/queue").text
    assert "Follow-ups due" in queue
    assert queue.index(f"/customers/{second}/brief") < queue.index(f"/customers/{third}/report")
    assert queue.count(f"/customers/{second}/") == 1  # only in the follow-ups, not twice

    bad = post_call(rep, third, outcome="call_back")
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
    [customer_id] = briefed(seed, 1)
    rep = signed_in("rep@a.test")
    post_call(rep, customer_id, outcome="meeting", note="Demo on Friday")
    with system_session() as db:
        call = db.scalars(select(CallLog)).one()

    page = rep.get(f"/customers/{customer_id}/report").text
    assert "Meeting booked" in page
    assert "Demo on Friday" in page
    assert "rep" in page
    other = signed_in("rep2@a.test")
    denied = other.post(f"/calls/{call.id}/delete", data={"csrf_token": _csrf(other, "/queue")})
    assert denied.status_code == 403
    admin = signed_in(seed.admin_email)
    gone = admin.post(f"/calls/{call.id}/delete", data={"csrf_token": _csrf(admin, "/queue")})
    assert gone.headers["location"] == f"/customers/{customer_id}/report?done=call_removed#calls"
    with system_session() as db:
        assert db.scalars(select(CallLog)).all() == []


def test_calls_reach_the_dashboard_and_the_privacy_export() -> None:
    seed = seed_tenant("A", "a@a.test")
    first, second = briefed(seed, 2)
    admin = signed_in(seed.admin_email)
    post_call(admin, first, outcome="reached", note="Interested in sealed bags")
    post_call(admin, second, outcome="call_back", follow_up_on=today().isoformat())

    dash = admin.get("/dashboard").text
    assert '<span class="kpi-label">Calls this week</span>' in dash
    assert '<b class="kpi-value">2</b>' in dash
    assert "Follow-ups due" in dash
    assert "logged 2 calls" in dash

    export = admin.get(f"/customers/{first}/access-export.json")
    assert export.status_code == 200
    assert export.json()["calls"][0]["note"] == "Interested in sealed bags"


def test_a_call_logged_by_mistake_is_undone_from_the_toast() -> None:
    """D77: the toast after logging a call offers Undo, which removes that call."""
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    (first,) = briefed(seed, 1)
    rep = signed_in("rep@a.test")

    where = post_call(rep, first, outcome="voicemail").headers["location"]
    page = rep.get(where).text
    assert "Call saved. The next customer to call is at the top." in page
    undo = re.search(r'<form method="post" action="(/calls/[0-9a-f-]{36}/delete)">', page)
    assert undo
    assert '<input type="hidden" name="next" value="/queue">' in page  # back to the queue
    assert f"/customers/{first}/report" not in rep.get("/queue").text  # resting after the call

    gone = rep.post(undo.group(1), data={"csrf_token": _csrf(rep, "/queue"), "next": "/queue"})
    assert gone.headers["location"] == "/queue?done=call_removed"
    assert f"/customers/{first}/report" in rep.get("/queue").text  # due again
    # A toast never offers Undo for a route outside the allowlist.
    assert "toast-undo" not in rep.get("/queue?done=call_logged&undo=/admin/users").text


def test_an_opted_out_customer_is_never_offered_for_a_call() -> None:
    """FR-24 (audit H1): opting out removes a briefed customer from the queue and its
    follow-ups, and the server refuses their contact and any call log, whatever the page."""
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    kept, opted_out = briefed(seed, 2)
    rep = signed_in("rep@a.test")
    post_call(rep, opted_out, outcome="call_back", follow_up_on=today().isoformat())
    queue = rep.get("/queue").text
    assert f"/customers/{opted_out}/brief" in queue  # a follow-up due, before the opt-out

    token = _csrf(rep, f"/customers/{opted_out}/brief")  # a valid token: any 403 is the guard
    with system_session() as db:
        customer = db.get(Customer, opted_out)
        assert customer is not None
        customer.suppressed = True
        db.commit()

    queue = rep.get("/queue?all=1").text
    assert f"/customers/{opted_out}/" not in queue  # neither a row nor a follow-up
    assert f"/customers/{kept}/report" in queue
    for path in (f"/customers/{opted_out}/brief", f"/customers/{opted_out}/contact"):
        refused = rep.post(path, data={"csrf_token": token})
        assert refused.status_code == 403, path
    refused = rep.post(f"/customers/{opted_out}/calls",
                       data={"csrf_token": token, "outcome": "reached"})  # fmt: skip
    assert refused.status_code == 403
    briefing = rep.get(f"/customers/{opted_out}/report").text
    assert "Opted out: this customer asked not to be contacted" in briefing
    assert f'href="/customers/{opted_out}/brief"' not in briefing  # no Start call
    with system_session() as db:
        logged = db.scalars(select(CallLog).where(CallLog.customer_id == opted_out)).all()
        viewed = db.scalars(select(AuditLog).where(AuditLog.action == "pii.viewed")).all()
    assert len(logged) == 1  # only the call from before the opt-out
    assert viewed == []  # the contact was never decrypted


def test_the_queue_reads_one_latest_call_per_customer() -> None:
    """Audit M5: the queue asked for every call ever logged and kept the newest in Python; the
    database now returns one row per customer."""
    from sqlalchemy import event

    from app.calls import latest_calls
    from app.db.session import get_engine

    seed = seed_tenant("A", "a@a.test")
    first, second = briefed(seed, 2)
    base = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)
    with system_session() as db:
        for n, outcome in enumerate(("no_answer", "voicemail", "reached")):
            for customer_id in (first, second):
                db.add(CallLog(tenant_id=seed.tenant_id, customer_id=customer_id,
                               user_id=seed.admin_id, outcome=outcome,
                               created_at=base + dt.timedelta(days=n)))  # fmt: skip
        db.commit()
    statements: list[str] = []

    def seen(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        statements.append(statement)

    event.listen(get_engine(), "before_cursor_execute", seen)
    try:
        with system_session() as db:
            latest = latest_calls(db)
    finally:
        event.remove(get_engine(), "before_cursor_execute", seen)
    assert {cid: c.outcome for cid, c in latest.items()} == {first: "reached", second: "reached"}
    assert any("DISTINCT ON (call_logs.customer_id)" in s for s in statements)
