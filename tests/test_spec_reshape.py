"""Luke's spec (D117, D121): the five-item sidebar, Recent Research, the reshaped company profile,
Fetch Latest Details and comparing two research passes.
"""

import datetime as dt
import hashlib
import io
import re
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import delete, select

from app.db.session import system_session, tenant_session
from app.main import create_app
from app.models import (
    AuditLog,
    CallLog,
    Customer,
    Report,
    ResearchRun,
    ResearchSnapshot,
    RunStatus,
)
from app.web import history
from app.web.history import field_lines
from tests.factories import Seed, add_customer, add_user, seed_tenant
from tests.test_calls import _csrf, briefed, post_call, signed_in  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("db_clean")

NOW = dt.datetime.now(dt.UTC)
STORE_CHANGE: dict[str, Any] = {
    "field": "store_count", "label": "Number of stores", "kind": "changed", "relevance": "high",
    "before": 2, "after": 3, "note": "2 to 3 stores",
}  # fmt: skip
FOLLOWER_CHANGE: dict[str, Any] = {
    "field": "followers", "label": "Followers", "kind": "changed", "relevance": "low",
    "before": 1000, "after": 2000, "note": "Instagram followers 1,000 to 2,000",
}  # fmt: skip


def png(colour: tuple[int, int, int]) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), colour).save(out, "PNG")
    return out.getvalue()


def add_snapshot(
    seed: Seed,
    customer_id: uuid.UUID,
    *,
    days_ago: float = 0,
    changes: list[dict[str, Any]] | None = None,
    data: dict[str, Any] | None = None,
    stale: list[str] | None = None,
    logo: bytes | None = None,
    requested_by: uuid.UUID | None = None,
    status: str = "done",
) -> uuid.UUID:
    payload = data or {"website": "https://co.test", "store_count": 3}
    with system_session() as db:
        snap = ResearchSnapshot(
            tenant_id=seed.tenant_id, customer_id=customer_id, status=status, data=payload,
            changes=changes or [], stale_fields=stale or [], logo_png=logo,
            requested_by=requested_by, created_at=NOW - dt.timedelta(days=days_ago),
            content_hash=hashlib.sha256(repr(sorted(payload.items())).encode()).hexdigest(),
        )  # fmt: skip
        db.add(snap)
        db.commit()
        return snap.id


def briefed_in(seed: Seed) -> uuid.UUID:
    """One briefed customer in this workspace only (briefed() briefs every customer)."""
    from tests.test_research_queue import make_batch

    batch_id = make_batch(seed, 1)
    with system_session() as db:
        customer = db.scalars(select(Customer).where(Customer.batch_id == batch_id)).one()
        run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch_id,
                          status="partial", step="priority")  # fmt: skip
        db.add(run)
        db.flush()
        db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer.id,
                      version=1, summary_claims=[], pitch={}, dropped={}))  # fmt: skip
        db.commit()
        return customer.id


def test_every_role_gets_the_same_five_places_in_order_and_the_extras_under_more() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    primary = [
        ("/dashboard", "Dashboard"), ("/customers", "All Companies"),
        ("/research/recent", "Recent Research"),
    ]  # fmt: skip
    for email in ("a@a.test", "rep@a.test"):
        page = signed_in(email).get("/research/recent").text
        nav = page[
            page.index('<nav class="sidebar"') : page.index(
                "</nav>", page.index('<nav class="sidebar"')
            )
        ]
        main = nav[: nav.index('<details class="sb-group"')]
        found = re.findall(
            r'<a class="sb-item" href="([^"]+)"[^>]*>.*?<span class="sb-label">([^<]+)</span>', main
        )
        assert found == primary, email  # no Settings in the sidebar (D132)
        assert main.index('action="/logout"') > main.index(">Recent Research<")  # Logout last
        # The spending limits stay one click away for a sales admin, in the account menu.
        account = page[page.index('aria-label="Account"') :]
        assert ('href="/admin/settings"' in account) is (email == "a@a.test"), email
        assert re.search(
            r'action="/logout">\s*<input type="hidden" name="csrf_token" value="[^"]+">', main
        )
        more = nav[nav.index('<details class="sb-group"') :]
        assert 'href="/features"' in more
        if email == "a@a.test":
            for href in ("/review/websites", "/admin/product-profile", "/admin/users",
                         "/admin/costs"):  # fmt: skip
                assert f'href="{href}"' in more, href
        else:
            assert 'href="/admin/users"' not in more
            assert 'href="/review/websites"' in more  # their own searches only (D131)
    current = signed_in("rep@a.test").get("/research/recent").text
    assert 'href="/research/recent" aria-current="page"' in current


GONE = ("/reports", "/admin/privacy", "/admin/feedback", "/admin/health", "/admin/quality")


def test_five_pages_left_the_sidebar_and_it_cannot_be_collapsed() -> None:
    """D135: Luke asked for Reports, Privacy, Rep feedback, Health and Quality to leave the
    sidebar, and for the sidebar to stay shown; the pages still open from their addresses."""
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    admin = signed_in("a@a.test")
    admin.cookies.set("ui_sidebar", "collapsed")  # a choice saved before D135 is ignored
    for who in (admin, signed_in("rep@a.test")):
        page = who.get("/dashboard").text
        nav = page[
            page.index('<nav class="sidebar"') : page.index(
                "</nav>", page.index('<nav class="sidebar"')
            )
        ]
        for href in GONE:
            assert f'href="{href}"' not in nav, href
        assert "data-sidebar-toggle" not in page
        assert "Collapse sidebar" not in page
        assert "is-collapsed" not in page
    for href in GONE:
        assert admin.get(href).status_code == 200, href


def test_the_removed_pages_are_gone_and_old_links_land_somewhere_useful() -> None:
    """D121: Luke asked for New Company Research, Change Detection and Customer History to go."""
    seed = seed_tenant("A", "a@a.test")
    [customer_id] = briefed(seed, 1)
    add_snapshot(seed, customer_id, days_ago=3)
    add_snapshot(seed, customer_id, changes=[STORE_CHANGE])
    admin = signed_in("a@a.test")
    for old, new in (("/research/changes?days=30", "/research/recent"),
                     ("/research/history", "/research/recent"),
                     ("/assistant", "/dashboard")):  # fmt: skip
        went = admin.get(old)
        assert (went.status_code, went.headers["location"]) == (303, new)
    for path in ("/dashboard", "/research/recent", "/features", "/customers",
                 f"/customers/{customer_id}/report"):  # fmt: skip
        page = admin.get(path).text
        for gone in ("New Company Research", "Change Detection", "Customer History",
                     "Changes Detected", "What has changed", "Recently changed", "1 high",
                     "/research/changes", "/research/history", 'href="/assistant"',
                     "2 to 3 stores"):  # fmt: skip
            assert gone not in page, (path, gone)


def test_the_history_pages_need_a_session_and_each_role_can_read_them() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    [customer_id] = briefed(seed, 1)
    snap = add_snapshot(seed, customer_id)
    paths = [
        "/research/recent", "/dashboard",
        f"/customers/{customer_id}/history/{snap}",
        f"/customers/{customer_id}/history/compare?a={snap}&b={snap}",
    ]  # fmt: skip
    anonymous = TestClient(create_app(), follow_redirects=False)
    for path in paths:
        assert anonymous.get(path).status_code in (303, 401), path
    for email in ("a@a.test", "rep@a.test"):
        client = signed_in(email)
        for path in paths:
            assert client.get(path).status_code == 200, (email, path)


def test_one_workspace_never_sees_another_workspaces_research() -> None:
    a = seed_tenant("A", "a@a.test")
    b = seed_tenant("B", "b@b.test")
    mine, theirs = briefed_in(a), briefed_in(b)
    with system_session() as db:
        other = db.get(Customer, theirs)
        assert other is not None
        other.company_name = "Secret Jewels"
        db.add(CallLog(tenant_id=b.tenant_id, customer_id=theirs, user_id=b.admin_id,
                       outcome="reached", note="Their private note"))  # fmt: skip
        db.commit()
    mine_snap = add_snapshot(a, mine, changes=[STORE_CHANGE])
    hidden = add_snapshot(b, theirs, changes=[STORE_CHANGE])

    client = signed_in("a@a.test")
    for path in ("/research/recent", "/dashboard"):
        page = client.get(path).text
        assert "Secret Jewels" not in page, path
        assert "Their private note" not in page, path
    assert client.get(f"/customers/{theirs}/history/{hidden}").status_code == 404
    assert client.get(f"/customers/{mine}/history/{hidden}").status_code == 404
    compare = f"/customers/{mine}/history/compare?a={mine_snap}&b={hidden}"
    assert client.get(compare).status_code == 404
    token = _csrf(client, f"/customers/{mine}/report")
    assert (
        client.post(f"/customers/{theirs}/fetch-latest", data={"csrf_token": token}).status_code
        == 404
    )
    with tenant_session(a.tenant_id) as db:
        assert history.recent_research(db, a.tenant_id).total == 1


def test_recent_research_lists_passes_newest_first_with_who_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = seed_tenant("A", "a@a.test")
    priya = add_user(seed, "priya@a.test", "admin")
    first, second = briefed(seed, 2)
    add_snapshot(seed, first, days_ago=3)
    add_snapshot(seed, second, days_ago=1, changes=[STORE_CHANGE, FOLLOWER_CHANGE],
                 requested_by=priya, stale=["website"])  # fmt: skip
    add_snapshot(seed, first, days_ago=0.5, status="partial")
    page = signed_in("a@a.test").get("/research/recent").text
    rows = re.findall(r'<a class="cname" href="/customers/([0-9a-f-]+)/report">', page)
    assert rows == [str(first), str(second), str(first)]
    assert "priya" in page  # who asked
    assert "Automatic" in page  # nobody asked: the automatic refresh
    assert "1 field kept from earlier" in page
    assert "Complete, some gaps" in page

    monkeypatch.setattr(history, "PAGE_SIZE", 2)
    client = signed_in("a@a.test")
    one = client.get("/research/recent").text
    assert "Page 1 of 2" in one
    assert 'href="/research/recent?page=2"' in one
    two = client.get("/research/recent?page=2").text
    assert len(re.findall(r'<a class="cname"', two)) == 1


def test_fetch_latest_reruns_from_the_crawl_and_refuses_while_research_runs() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    [customer_id] = briefed(seed, 1)
    rep = signed_in("rep@a.test")
    token = _csrf(rep, f"/customers/{customer_id}/report")
    assert (
        rep.post(f"/customers/{customer_id}/fetch-latest", data={"csrf_token": token}).status_code
        == 403
    )
    assert "/fetch-latest" not in rep.get(f"/customers/{customer_id}/report").text  # leads only

    admin = signed_in("a@a.test")
    url = f"/customers/{customer_id}/fetch-latest"
    assert admin.post(url, data={}).status_code == 403  # no CSRF token
    token = _csrf(admin, f"/customers/{customer_id}/report")
    started = admin.post(url, data={"csrf_token": token})
    assert started.status_code == 303
    assert started.headers["location"] == f"/customers/{customer_id}/report?done=fetch_started"
    with system_session() as db:
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        assert (run.status, run.step) == ("queued", "website")  # continues with the crawl
        actions = db.scalars(
            select(AuditLog.action).where(AuditLog.target == str(customer_id))
        ).all()
        assert actions.count("research.fetch_latest") == 1

    busy = admin.post(url, data={"csrf_token": token})
    assert busy.headers["location"] == f"/customers/{customer_id}/report?done=fetch_busy"
    page = admin.get(busy.headers["location"]).text
    assert "Research is already running for this company." in page
    assert 'class="toast error" role="alert"' in page
    assert "Research running</button>" in page  # the button says why it is off
    with system_session() as db:
        actions = db.scalars(
            select(AuditLog.action).where(AuditLog.target == str(customer_id))
        ).all()
        assert actions.count("research.fetch_latest") == 1  # nothing queued twice
    regen = admin.post(f"/customers/{customer_id}/regenerate", data={"csrf_token": token})
    assert regen.headers["location"].endswith("done=fetch_busy")

    with system_session() as db:
        db.execute(delete(ResearchRun))
        db.commit()
    assert admin.post(url, data={"csrf_token": token}).status_code == 409  # never researched


def test_the_profile_header_tabs_and_research_history() -> None:
    seed = seed_tenant("A", "a@a.test")
    [customer_id] = briefed(seed, 1)
    admin = signed_in("a@a.test")
    page = admin.get(f"/customers/{customer_id}/report").text
    tabs = re.findall(r'<a id="tab-[a-z]+"[^>]*href="#([a-z]+)">([^<]+)', page)
    assert [label.strip() for _, label in tabs] == [
        "Overview", "AI Sales Brief", "Website Intelligence", "Social Media",
        "Research History", "Sales Notes",
    ]  # fmt: skip
    for anchor, _ in tabs:
        assert f'id="{anchor}"' in page
    assert '<span aria-hidden="true">C0</span>' in page  # initials without a logo
    assert "No research history yet" in page
    for button in ("Fetch Latest Details", "Regenerate Sales Brief", "View Previous Research",
                   "Add Sales Note"):  # fmt: skip
        assert button in page, button
    assert "Information to verify" in page

    add_snapshot(seed, customer_id, days_ago=10, logo=png((10, 20, 30)))
    logo_change = {"field": "logo", "label": "Logo", "kind": "changed", "relevance": "low",
                   "before": {"hash": "00"}, "after": {"hash": "ff"},
                   "note": "Their logo looks different"}  # fmt: skip
    add_snapshot(seed, customer_id, changes=[STORE_CHANGE, logo_change], stale=["google"],
                 logo=png((200, 180, 40)))  # fmt: skip
    page = admin.get(f"/customers/{customer_id}/report").text
    assert 'class="co-logo has-img"' in page
    assert 'src="data:image/png;base64,' in page
    timeline = page[page.index('id="history"') : page.index('id="notes"')]
    assert timeline.count('class="tl-item') == 2
    assert "/history/compare?a=" in timeline
    assert "Kept from the last successful research:</b> Google rating and reviews" in timeline
    assert "2 to 3 stores" not in page  # recorded, but no longer shown (D121)


def test_comparing_two_passes_shows_every_field_side_by_side() -> None:
    seed = seed_tenant("A", "a@a.test")
    [customer_id] = briefed(seed, 1)
    old = add_snapshot(seed, customer_id, days_ago=10,
                       data={"website": "https://co.test", "store_count": 2,
                             "socials": {"instagram": "https://instagram.com/co"}})  # fmt: skip
    new = add_snapshot(seed, customer_id, changes=[STORE_CHANGE],
                       data={"website": "https://co.test", "store_count": 3,
                             "socials": {"instagram": "https://instagram.com/co"}})  # fmt: skip
    client = signed_in("a@a.test")
    # Either order: the older pass is always on the left.
    for a, b in ((old, new), (new, old)):
        page = client.get(f"/customers/{customer_id}/history/compare?a={a}&b={b}").text
        row = re.search(r'<tr class="is-differs">(.*?)</tr>', page, re.S)
        assert row
        assert "Number of stores" in row.group(1)
        assert row.group(1).index(">2<") < row.group(1).index(">3<")
        assert "Instagram:" in page
        assert "Website" in page
    same = client.get(f"/customers/{customer_id}/history/compare?a={new}&b={new}").text
    assert "Both sides are the same research pass" in same
    one = client.get(f"/customers/{customer_id}/history/{new}").text
    assert "What this research found" in one
    assert f"/history/compare?a={old}&amp;b={new}" in one
    assert client.get(f"/customers/{customer_id}/history/{uuid.uuid4()}").status_code == 404


def test_sales_notes_are_their_own_tab_with_author_and_time() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    [customer_id] = briefed(seed, 1)
    rep = signed_in("rep@a.test")
    saved = post_call(rep, customer_id, outcome="reached", note="Buyer is Priya")
    assert saved.headers["location"].endswith("#notes")
    page = rep.get(saved.headers["location"]).text
    assert "Sales note saved." in page
    notes = page[page.index('id="notes"') :]
    assert "Sales notes" in notes
    assert "Buyer is Priya" in notes
    assert "rep" in notes
    assert "Research never reads or changes them" in notes
    tabs = page[page.index("data-tabs") : page.index('id="notes"')]
    assert "Buyer is Priya" not in tabs  # notes stay out of the researched tabs


def test_the_dashboard_searches_and_the_filters_find_unfinished_research() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    done, queued, failed = briefed(seed, 3)
    add_customer(seed, "Not Researched Yet")
    with system_session() as db:
        statuses: tuple[tuple[uuid.UUID, RunStatus], ...] = ((queued, "queued"), (failed, "failed"))
        for customer_id, status in statuses:
            run = db.scalars(
                select(ResearchRun).where(ResearchRun.customer_id == customer_id)
            ).one()
            run.status = status
        db.commit()
    add_snapshot(seed, done, days_ago=2, changes=[STORE_CHANGE])
    add_snapshot(seed, queued, days_ago=40, changes=[STORE_CHANGE])  # too old to count
    page = signed_in("rep@a.test").get("/dashboard").text  # every role has a dashboard
    form = page[
        page.index('<form class="dash-search"') : page.index(
            "</form>", page.index('<form class="dash-search"')
        )
    ]
    assert 'action="/find" enctype="multipart/form-data"' in form
    assert 'name="q"' in form
    assert 'type="file" name="image" accept="image/*"' in form
    assert 'placeholder="Company name, website or social profile URL"' in form
    assert "Find company" in form
    assert "Drop your contact screenshot here" in form
    assert "kpi-value" not in page  # no figures (D127); the filters still find them
    pending = signed_in("a@a.test").get("/customers?show=pending").text
    assert "Co 1" in pending
    assert "Co 0" not in pending


def test_values_read_as_lines() -> None:
    assert field_lines("price_range", {"low": 699, "high": 3199, "typical": 1480}) == [
        "$699 to $3,199, typically $1,480"
    ]
    assert field_lines("google", {"rating": 4.5, "count": 1200, "category": "Jeweler"}) == [
        "4.5 stars, 1,200 reviews, Jeweler"
    ]
    assert field_lines("followers", {"instagram": 12000}) == ["Instagram: 12,000"]
    assert field_lines("launches", [{"day": "2026-11-01", "excerpt": "New bridal line"}]) == [
        "2026-11-01: New bridal line"
    ]
    assert field_lines("logo", {"url": "x", "hash": "ab"}) == ["Logo image"]
    assert field_lines("categories", []) == []
    assert field_lines("store_count", 3) == ["3"]
