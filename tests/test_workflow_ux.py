"""Sprint 1 workflow UX (D77): follow-up presets, the getting-started checklist, the customer
preview sheet and Undo on a rep's flag. Copy-one-line and toasts for calls are covered in
test_calls and in the browser checks."""

import datetime as dt
import re
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.calls import follow_up_presets
from app.db.session import system_session
from app.models import Claim, Customer, ResearchRun, Tenant, User
from tests.factories import add_user, seed_tenant
from tests.test_calls import (
    _csrf,  # pyright: ignore[reportPrivateUsage]
    briefed,
    post_call,
    signed_in,
)

pytestmark = pytest.mark.usefixtures("db_clean")


def test_follow_up_presets_land_on_the_right_days() -> None:
    wednesday = dt.date(2026, 11, 4)
    assert follow_up_presets(wednesday) == [
        ("Tomorrow", dt.date(2026, 11, 5)),
        ("In 3 days", dt.date(2026, 11, 7)),
        ("Next Monday", dt.date(2026, 11, 9)),
        ("In 2 weeks", dt.date(2026, 11, 18)),
    ]
    monday = dt.date(2026, 11, 9)
    assert dict(follow_up_presets(monday))["Next Monday"] == dt.date(2026, 11, 16)  # not today


def test_call_screen_offers_the_presets() -> None:
    seed = seed_tenant("A", "a@a.test")
    (first,) = briefed(seed, 1)
    page = signed_in(seed.admin_email).get(f"/customers/{first}/brief").text
    assert 'class="date-presets js-only"' in page
    assert page.count("data-date=") == 4


def test_getting_started_ticks_itself_off_per_role() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    admin = signed_in(seed.admin_email)
    page = admin.get("/dashboard").text
    assert "Getting started" in page
    assert "0 of 6 done" in page or "1 of 6 done" in page  # a budget may come with the tenant
    assert "(done)</span></span></li>" in page  # the rep added above ticks "Invite a rep"

    with system_session() as db:
        tenant = db.get(Tenant, seed.tenant_id)
        assert tenant is not None
        tenant.monthly_budget_inr = Decimal(5000)
        db.commit()
    budget_done = 'Set a monthly budget<span class="visually-hidden"> (done)'
    assert budget_done in admin.get("/dashboard").text

    rep = signed_in("rep@a.test")
    queue = rep.get("/queue").text
    assert "Log your first call" in queue
    assert "Invite a rep" not in queue  # reps get their own steps
    rep.cookies.set("ui_getting_started", "hidden")
    hidden = rep.get("/queue").text
    assert "Getting started" not in hidden


def test_preview_sheet_shows_the_customer_and_stays_in_its_workspace() -> None:
    seed = seed_tenant("A", "a@a.test")
    (first,) = briefed(seed, 1)
    client = signed_in(seed.admin_email)
    sheet = client.get(f"/customers/{first}/preview")
    assert sheet.status_code == 200
    assert "<html" not in sheet.text  # a fragment for the sheet, not a page
    assert 'id="pv-title"' in sheet.text
    assert f'href="/customers/{first}/brief"' in sheet.text  # Start call
    assert "Not called yet" in sheet.text
    table = client.get("/customers").text
    assert f'data-preview="/customers/{first}/preview"' in table

    other = seed_tenant("B", "b@b.test")
    assert signed_in(other.admin_email).get(f"/customers/{first}/preview").status_code == 404


def test_a_flag_can_be_undone_from_its_toast() -> None:
    seed = seed_tenant("A", "a@a.test")
    (first,) = briefed(seed, 1)
    with system_session() as db:
        run_id = db.scalar(select(ResearchRun.id).where(ResearchRun.customer_id == first))
        claim = Claim(tenant_id=seed.tenant_id, run_id=run_id, customer_id=first, field="product",
                      text="Sells loose diamonds.", status="verified", basis="text")  # fmt: skip
        db.add(claim)
        db.commit()
        claim_id = claim.id
    client = signed_in(seed.admin_email)
    token = _csrf(client, f"/customers/{first}/report")
    flagged = client.post(
        "/feedback", data={"csrf_token": token, "verdict": "wrong", "claim_id": str(claim_id)}
    )
    where = flagged.headers["location"]
    assert where.startswith(f"/customers/{first}/report?done=feedback_added&undo=/feedback/")
    assert where.endswith("#evidence")
    page = client.get(where).text
    assert "Thanks, your feedback was saved." in page
    undo = re.search(r'action="(/feedback/[0-9a-f-]{36}/undo)"', page)
    assert undo
    back = f"/customers/{first}/report"
    gone = client.post(undo.group(1), data={"csrf_token": token, "next": back})
    assert "done=feedback_removed" in gone.headers["location"]


def test_dashboard_insights_and_period() -> None:
    """D78: a card for strong fits never called, gone once called; the period drives the
    briefing, call and spend figures, and an unknown period falls back to a week."""
    seed = seed_tenant("A", "a@a.test")
    first, _second = briefed(seed, 2)  # fits 90 and 89, both strong
    client = signed_in(seed.admin_email)

    page = client.get("/dashboard").text
    assert "2 customers with fit 60 or more have a briefing but no call yet." in page
    assert 'href="/queue?fit=60"' in page
    assert '<span class="kpi-label">Calls this week</span>' in page

    with system_session() as db:
        from app.models import CallLog

        db.add(CallLog(tenant_id=seed.tenant_id, customer_id=first, user_id=seed.admin_id,
                       outcome="voicemail"))  # fmt: skip
        db.commit()
    page = client.get("/dashboard?days=30").text
    assert "1 customer with fit 60 or more has a briefing but no call yet." in page
    assert '<span class="kpi-label">Calls in 30 days</span>' in page
    assert 'href="/dashboard?days=30" aria-current="page"' in page
    assert "last 30 days" in page  # the spend chart, its scope named (D106)
    assert '<span class="kpi-label">Calls this week</span>' in client.get("/dashboard?days=12").text


def test_notification_centre_tasks_alerts_and_inline_decision() -> None:
    """D79: websites to decide appear with Keep and Not theirs (deciding lands on Review, as
    the review guard requires); reps see only their own follow-ups; read items stop being new."""
    from app.models import CallLog

    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    first, second = briefed(seed, 2)
    with system_session() as db:
        customer = db.get(Customer, first)
        assert customer is not None
        customer.website_status = "review"
        customer.resolved_website = "https://cobalt-finch.test/"
        customer.website_confidence = 0.72
        due = dt.date.today() - dt.timedelta(days=1)
        # The admin's own customer: the rep's bell counts what the rep's queue shows (D86).
        owned = db.get(Customer, second)
        assert owned is not None
        owned.owner_id = seed.admin_id
        db.add(CallLog(tenant_id=seed.tenant_id, customer_id=second, user_id=seed.admin_id,
                       outcome="call_back", follow_up_on=due))  # fmt: skip
        db.commit()

    admin = signed_in(seed.admin_email)
    panel = admin.get("/notifications").text
    assert "<html" not in panel
    assert "cobalt-finch.test, 72% match" in panel
    assert f'action="/review/websites/{first}"' in panel
    assert "1 follow-up due" in panel
    assert 'data-nc-tab="task">Tasks <span class="count">2</span>' in panel

    token = _csrf(admin, "/customers")
    kept = admin.post(f"/review/websites/{first}", data={"csrf_token": token, "action": "confirm"})
    assert kept.headers["location"] == "/review/websites?done=website_confirm"
    assert "cobalt-finch.test" not in admin.get("/notifications").text  # decided

    rep_panel = signed_in("rep@a.test").get("/notifications").text
    assert "follow-up due" not in rep_panel  # the admin's follow-up is not the rep's
    assert "Is this" not in rep_panel  # websites are for leads and admins

    admin.cookies.set("ui_seen", "2999-01-01T00:00:00+00:00")
    assert "unread" not in admin.get("/notifications").text


def test_dashboard_task_links_filter_the_customer_list() -> None:
    seed = seed_tenant("A", "a@a.test")
    briefed(seed, 1)
    page = signed_in(seed.admin_email).get("/dashboard").text
    assert "/customers?status=" not in page  # the Customers page reads ?show=


def test_saved_views_are_private_cleaned_and_pinnable() -> None:
    """D80: a view keeps only the table's own filters, belongs to one person, and a pinned
    view shows in that person's sidebar."""
    from app.models import SavedView
    from app.web.saved_views import MAX_VIEWS, clean_query

    assert clean_query("?trade=lab_grown&next=https://evil.test&q=ring&page=3") == (
        "trade=lab_grown&q=ring"
    )
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    briefed(seed, 1)
    admin = signed_in(seed.admin_email)
    token = _csrf(admin, "/customers")

    form = {"csrf_token": token, "name": "Lab-grown", "path": "/customers",
            "query": "trade=lab_grown&evil=1"}  # fmt: skip
    saved = admin.post("/views", data=form)
    assert saved.headers["location"] == "/customers?trade=lab_grown&done=view_saved"
    page = admin.get("/customers?trade=lab_grown").text
    assert 'aria-current="true">Lab-grown</a>' in page
    assert "Save view" not in page  # these filters are saved already
    with system_session() as db:
        view = db.scalars(select(SavedView)).one()
        assert view.query == "trade=lab_grown"
        view_id = view.id

    rep = signed_in("rep@a.test")
    rep_token = _csrf(rep, "/customers")
    assert rep.post(f"/views/{view_id}/pin", data={"csrf_token": rep_token}).status_code == 404
    assert "Lab-grown</a>" not in rep.get("/customers").text  # not the rep's view

    admin.post(f"/views/{view_id}/pin", data={"csrf_token": token})
    assert 'class="sb-list sb-views"' in admin.get("/dashboard").text

    bad = admin.post("/views", data={"csrf_token": token, "name": "x", "path": "/admin/users"})
    assert bad.status_code == 400
    with system_session() as db:
        for i in range(MAX_VIEWS - 1):
            db.add(SavedView(tenant_id=seed.tenant_id, user_id=seed.admin_id, name=f"v{i}",
                             path="/customers", query=f"q={i}", pinned=False))  # fmt: skip
        db.commit()
    more = {"csrf_token": token, "name": "one more", "path": "/customers"}
    full = admin.post("/views", data=more)
    assert "done=views_full" in full.headers["location"]

    gone = admin.post(f"/views/{view_id}/delete", data={"csrf_token": token})
    assert gone.headers["location"] == "/customers?done=view_deleted"


def test_export_downloads_every_filtered_customer() -> None:
    """D80: Export takes the table's filters, not the selection or the page on screen."""
    from app.web.customer_table import matching_ids

    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    first, second, _third = briefed(seed, 3)
    with system_session() as db:
        for cid in (first, second):
            customer = db.get(Customer, cid)
            assert customer is not None
            customer.priority_parts = {"parts": [], "trade": ["bridal"]}
        db.commit()
        ids = matching_ids(db, scope=[Customer.status != "merged"], trade=["bridal"])
    assert ids == [first, second]  # best fit first

    admin = signed_in(seed.admin_email)
    sheet = admin.get("/customers/export.xlsx?trade=bridal")
    assert sheet.status_code == 200
    assert sheet.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert 'href="/customers/export.xlsx?trade=bridal"' in admin.get("/customers?trade=bridal").text
    assert signed_in("rep@a.test").get("/customers/export.xlsx").status_code == 403


def test_reports_count_calls_customers_and_fit_bands() -> None:
    """D81: calls by rep with outcomes and reach, research counting customers (not runs),
    the pipeline by fit band, Excel downloads, leads and admins only."""
    from app.models import CallLog
    from app.web.team_reports import build

    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    first, second, _third = briefed(seed, 3)  # fits 90, 89, 88
    with system_session() as db:
        batch_id = db.scalar(select(Customer.batch_id).where(Customer.id == first))
        db.add(
            ResearchRun(
                tenant_id=seed.tenant_id,
                customer_id=first,
                batch_id=batch_id,
                status="done",
                step="priority",
            )
        )  # a second run for the same customer
        logged = ((first, "meeting"), (second, "voicemail"), (second, "reached"))
        for customer_id, outcome in logged:
            db.add(CallLog(tenant_id=seed.tenant_id, customer_id=customer_id,
                           user_id=seed.admin_id, outcome=outcome))  # fmt: skip
        db.commit()
        calls_report, research, pipeline = build(db, 30)

    assert calls_report.rows[0][1] == 3  # three calls by the admin
    assert calls_report.rows[0][-1] == "67%"  # reached: the meeting and the "spoke with them"
    assert research.rows[0][2:5] == [3, 3, 3]  # customers, researched (not 4 runs), ready
    assert pipeline.rows[0][:5] == ["80 to 100", 3, 2, 2, 1]

    admin = signed_in(seed.admin_email)
    page = admin.get("/reports?days=7").text
    assert 'href="/reports?days=7" aria-current="page"' in page
    assert 'href="/reports/calls.xlsx?days=7"' in page
    sheet = admin.get("/reports/pipeline.xlsx?days=30")
    assert sheet.status_code == 200
    assert "pipeline-by-fit-last-30-days" in sheet.headers["content-disposition"]
    assert admin.get("/reports/nothing.xlsx").status_code == 404
    assert signed_in("rep@a.test").get("/reports").status_code == 403


def test_assigning_customers_scopes_the_queue_and_claims_on_first_call() -> None:
    """D82: leads assign customers; a rep's queue holds their own and unassigned customers;
    the first rep to call an unassigned customer becomes its owner."""
    seed = seed_tenant("A", "a@a.test")
    priya = add_user(seed, "priya@a.test", "rep")
    ravi_id = add_user(seed, "ravi@a.test", "rep")
    first, second, third = briefed(seed, 3)
    admin = signed_in(seed.admin_email)
    token = _csrf(admin, "/customers")

    moved = admin.post("/customers/bulk", data={
        "csrf_token": token, "action": "assign", "owner": str(priya),
        "customer_ids": [str(first), str(second)], "next": "/customers",
    })  # fmt: skip
    assert moved.headers["location"] == "/customers?done=assigned&n=2"
    page = admin.get(f"/customers?owner={priya}").text
    assert "1 to 2 of 2" in page
    assert "Unassigned</span>" not in page  # both are Priya's
    assert "1 to 1 of 1" in admin.get("/customers?owner=none").text

    ravi = signed_in("ravi@a.test")
    queue = ravi.get("/queue").text
    assert f"/customers/{third}/" in queue  # unassigned: anyone's to call
    assert f"/customers/{first}/" not in queue  # Priya's
    assert f"/customers/{first}/" in ravi.get("/queue?whose=all").text
    assert '<option value="0">Fit: any</option>' in queue  # a blank fit was a 422 on submit
    assert ravi.get("/queue?segment=&fit=0&state=&whose=mine").status_code == 200

    post_call(ravi, third, outcome="voicemail")  # first call on an unassigned customer
    with system_session() as db:
        customer = db.get(Customer, third)
        assert customer is not None
        assert customer.owner_id == ravi_id  # now Ravi's

    one = admin.post(f"/customers/{third}/owner", data={"csrf_token": token, "owner": "none"})
    assert one.headers["location"] == "/customers?done=unassigned&n=1"
    rep_token = _csrf(ravi, "/queue")
    rep_try = ravi.post(
        f"/customers/{third}/owner", data={"csrf_token": rep_token, "owner": "none"}
    )
    assert rep_try.status_code == 403
    with system_session() as db:
        user = db.get(User, priya)
        assert user is not None
        user.active = False
        db.commit()
    refused = admin.post(
        f"/customers/{third}/owner", data={"csrf_token": token, "owner": str(priya)}
    )
    assert refused.status_code == 400  # an inactive person can't be given customers


def test_only_leads_get_the_owner_menu_and_views_remember_the_owner_filter() -> None:
    """D82: the preview's owner menu is for admins and leads; a saved view keeps `owner`."""
    from app.web.saved_views import clean_query

    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    (customer,) = briefed(seed, 1)
    assert (
        'class="pv-owner"' in signed_in(seed.admin_email).get(f"/customers/{customer}/preview").text
    )
    rep_view = signed_in("rep@a.test").get(f"/customers/{customer}/preview").text
    assert 'class="pv-owner"' not in rep_view
    assert "Unassigned" in rep_view
    assert clean_query("owner=me&sort=fit&evil=1") == "owner=me&sort=fit"


def test_a_reuploaded_list_keeps_what_its_customers_cost() -> None:
    """Audit H5: a re-upload moves customers to the new list while their runs keep the old one;
    the report and the dashboard count the spend under the list the customers are in now."""
    from app.models import ImportBatch
    from app.web.call_queue import latest_list_progress
    from app.web.team_reports import build

    seed = seed_tenant("A", "a@a.test")
    first, second = briefed(seed, 2)
    with system_session() as db:
        for run in db.scalars(select(ResearchRun)):
            run.cost_inr = Decimal("250")  # paid while the customers were in list A
        later = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)  # the newest list
        newer = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id,
                            file_name="b.xlsx", row_count=2, status="imported",
                            created_at=later)  # fmt: skip
        db.add(newer)
        db.flush()
        for customer_id in (first, second):
            moved = db.get(Customer, customer_id)
            assert moved is not None
            moved.batch_id = newer.id  # the re-upload; the runs keep list A
        db.commit()
        _, research, _ = build(db, 30)
        progress = latest_list_progress(db)

    assert [row[0] for row in research.rows] == ["b.xlsx"]  # list A has no customers left
    assert research.rows[0][7:9] == [Decimal("500.00"), Decimal("250.00")]  # total, per customer
    assert research.total is not None
    assert research.total[7] == Decimal("500.00")  # "All lists" keeps the spend
    assert progress is not None
    assert progress.spent == Decimal("500")
