import re
import uuid
from collections import Counter
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.factories import PASSWORD, seed_tenant
from tests.test_research_queue import counting_steps, drain_steps, make_batch, start_batch

pytestmark = pytest.mark.usefixtures("db_clean")


def _signed_in(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def test_saving_shows_a_confirmation() -> None:
    seed = seed_tenant("A", "a@a.test")
    client = _signed_in(seed.admin_email)
    page = client.get("/admin/product-profile")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token
    saved = client.post(
        "/admin/product-profile",
        data={"csrf_token": token.group(1), "offering": "Lab-grown diamonds.",
              "segments": "Jewellers.", "proof_points": "",
              "products": "LGD-SOL | Solitaires | Round stones | mid"},
    )  # fmt: skip
    assert saved.headers["location"] == "/admin/product-profile?done=products_saved"
    assert "Products saved as a new version." in client.get(saved.headers["location"]).text
    assert "Products saved" not in client.get("/admin/product-profile?done=<script>").text


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({"products": ""}, "Add at least one product"),
        ({"offering": ""}, "Describe what you sell and who you sell to"),
        ({"offering": "x" * 5001}, "What you sell is too long: 5001 characters, at most 5000"),
        ({"proof_points": "x" * 3001}, "at most 3000"),
    ],
)
def test_products_that_cannot_be_saved_say_why_and_keep_what_was_typed(
    changed: dict[str, str], message: str
) -> None:
    seed = seed_tenant("A", "a@a.test")
    client = _signed_in(seed.admin_email)
    token = re.search(
        r'name="csrf_token" value="([^"]+)"', client.get("/admin/product-profile").text
    )
    assert token
    form = {"csrf_token": token.group(1), "offering": "Lab-grown diamonds.",
            "segments": "Jewellers in Antwerp.", "proof_points": "",
            "products": "LGD-SOL | Solitaires | Round stones | mid"}  # fmt: skip
    refused = client.post("/admin/product-profile", data=form | changed)
    assert refused.status_code == 400
    assert refused.headers["content-type"].startswith("text/html")
    assert message in refused.text
    assert "Jewellers in Antwerp." in refused.text
    assert "No products yet." in client.get("/admin/product-profile").text  # nothing was saved


def test_product_text_limits_count_a_line_break_once() -> None:
    """Browsers send a line break as two characters; the limit is on what the person typed."""
    seed = seed_tenant("A", "a@a.test")
    client = _signed_in(seed.admin_email)
    token = re.search(
        r'name="csrf_token" value="([^"]+)"', client.get("/admin/product-profile").text
    )
    assert token
    saved = client.post(
        "/admin/product-profile",
        data={"csrf_token": token.group(1), "offering": "\r\n".join(["x" * 49] * 100),
              "segments": "Jewellers.", "products": "LGD-SOL | Solitaires | Round stones"},
    )  # fmt: skip
    assert saved.status_code == 303


def test_reopening_the_search_address_goes_to_the_dashboard() -> None:
    """A search that shows a message leaves the browser on /find; a refresh asks for it again."""
    seed = seed_tenant("A", "a@a.test")
    response = _signed_in(seed.admin_email).get("/find")
    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"


def test_static_assets_are_versioned_and_cached() -> None:
    seed = seed_tenant("A", "a@a.test")
    page = _signed_in(seed.admin_email).get("/customers")
    css = re.search(r'href="(/static/app\.css\?v=[0-9a-f]{10})"', page.text)
    assert css
    response = TestClient(create_app()).get(css.group(1))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "--canvas" in response.text


def test_errors_render_a_page_with_a_way_back() -> None:
    seed = seed_tenant("A", "a@a.test")
    from tests.factories import add_user

    add_user(seed, "rep@a.test", "rep")
    rep = _signed_in("rep@a.test")

    denied = rep.get("/admin/users", headers={"accept": "text/html"})
    assert denied.status_code == 403
    assert "This page is for sales admins." in denied.text
    assert 'href="/customers">Back to Culet' in denied.text  # a rep's home
    assert '"detail"' not in denied.text

    missing = rep.get(f"/customers/{uuid.uuid4()}/report", headers={"accept": "text/html"})
    assert missing.status_code == 404
    assert "find that" in missing.text

    unknown = TestClient(create_app()).get("/no-such-page", headers={"accept": "text/html"})
    assert unknown.status_code == 404
    assert 'href="/login">Sign in' in unknown.text  # signed-out visitor


def test_machine_callers_still_get_json() -> None:
    seed = seed_tenant("A", "a@a.test")
    client = _signed_in(seed.admin_email)
    response = client.get(
        f"/customers/{uuid.uuid4()}/report", headers={"accept": "application/json"}
    )
    assert response.status_code == 404
    assert response.json()["detail"]


def test_unexpected_errors_get_a_friendly_page(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.web.routes_customers as routes

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("database fell over with secret detail")

    monkeypatch.setattr(routes.customer_table, "load_page", boom)
    seed = seed_tenant("A", "a@a.test")
    client = TestClient(create_app(), follow_redirects=False, raise_server_exceptions=False)
    client.post("/login", data={"email": seed.admin_email, "password": PASSWORD})
    response = client.get("/customers", headers={"accept": "text/html"})
    assert response.status_code == 500
    assert "Something went wrong on our side" in response.text
    assert "secret detail" not in response.text


def test_customers_pages_and_searches_every_customer() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 250)
    client = _signed_in(seed.admin_email)
    rows = re.compile(r'<tr id="row-')

    first = client.get("/customers")
    assert len(rows.findall(first.text)) == 100
    assert "1 to 100 of 250" in first.text  # the page range
    assert "Page 1 of 3" in first.text

    last = client.get("/customers?page=3")
    assert len(rows.findall(last.text)) == 50
    assert "201 to 250 of 250" in last.text  # the page range

    found = client.get("/customers?q=Co+249")
    assert ">Co 249<" in found.text
    assert len(rows.findall(found.text)) == 1
    assert "1 customer" in found.text
    assert "matching" in found.text

    start_batch(seed, batch_id)
    drain_steps(counting_steps(Counter()))
    ready = client.get("/customers?show=reports")
    assert "No customers match" in ready.text  # counting steps write no reports
    not_started = client.get("/customers?show=not_started")
    assert "No customers match" in not_started.text


def test_review_queue_pages_and_filters_by_list() -> None:
    from sqlalchemy import update

    from app.db.session import system_session
    from app.models import Customer

    seed = seed_tenant("A", "a@a.test")
    one, two = make_batch(seed, 60), make_batch(seed, 5)
    with system_session() as db:
        db.execute(update(Customer).values(website_status="review"))
        db.commit()
    client = _signed_in(seed.admin_email)

    page1 = client.get("/review/websites")
    assert "1 to 50 of 65" in page1.text  # the page range
    page2 = client.get("/review/websites?page=2")
    assert "51 to 65 of 65" in page2.text  # the page range
    only_two = client.get(f"/review/websites?batch={two}")
    assert "1 to 5 of 5" in only_two.text  # the page range
    assert str(one) in only_two.text  # still offered in the list filter


def test_change_password_rules_and_other_sessions_end() -> None:
    seed = seed_tenant("A", "a@a.test")
    phone = _signed_in(seed.admin_email)
    laptop = _signed_in(seed.admin_email)
    token = re.search(r'name="csrf_token" value="([^"]+)"', laptop.get("/account/password").text)
    assert token
    form = {"csrf_token": token.group(1), "current": PASSWORD}

    wrong = laptop.post(
        "/account/password", data=form | {"current": "nope", "new": "x" * 14, "confirm": "x" * 14}
    )
    assert wrong.status_code == 400
    assert "current password is not right" in wrong.text
    mismatch = laptop.post("/account/password", data=form | {"new": "y" * 14, "confirm": "z" * 14})
    assert "don&#39;t match" in mismatch.text
    short = laptop.post("/account/password", data=form | {"new": "short", "confirm": "short"})
    assert "at least 12 characters" in short.text

    ok = laptop.post(
        "/account/password",
        data=form | {"new": "a brand new passphrase", "confirm": "a brand new passphrase"},
    )
    assert ok.headers["location"] == "/dashboard?done=password_changed"
    assert laptop.get("/customers").status_code == 200  # this session survives
    assert phone.get("/customers").headers["location"].startswith("/login")  # the other one is gone
    fresh = TestClient(create_app(), follow_redirects=False)
    assert (
        fresh.post(
            "/login", data={"email": seed.admin_email, "password": "a brand new passphrase"}
        ).status_code
        == 303
    )


def test_admin_reset_shows_a_one_time_password_and_forces_a_change() -> None:
    from tests.factories import add_user

    seed = seed_tenant("A", "a@a.test")
    rep_id = add_user(seed, "rep@a.test", "rep")
    rep_session = _signed_in("rep@a.test")
    admin = _signed_in(seed.admin_email)
    token = re.search(r'name="csrf_token" value="([^"]+)"', admin.get("/admin/users").text)
    assert token

    page = admin.post(f"/admin/users/{rep_id}/reset-password", data={"csrf_token": token.group(1)})
    assert page.status_code == 200
    temporary = re.search(r'id="temp-password"[^>]*>([^<]+)<', page.text)
    assert temporary
    assert "temp-password" not in admin.get("/admin/users").text  # shown once only
    assert rep_session.get("/customers").headers["location"].startswith("/login")  # signed out

    rep = TestClient(create_app(), follow_redirects=False)
    rep.post("/login", data={"email": "rep@a.test", "password": temporary.group(1)})
    assert rep.get("/customers").headers["location"] == "/account/password"
    assert "Choose your own password" in rep.get("/account/password").text


def test_actions_confirm_what_happened() -> None:
    from sqlalchemy import select

    from app.db.session import system_session
    from app.models import Customer

    seed = seed_tenant("A", "a@a.test")
    make_batch(seed, 2)
    client = _signed_in(seed.admin_email)
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/customers").text)
    assert token
    with system_session() as db:
        ids = [str(i) for i in db.scalars(select(Customer.id))]

    started = client.post(
        "/customers/bulk",
        data={"csrf_token": token.group(1), "action": "research", "customer_ids": ids,
              "next": "/customers"},
    )  # fmt: skip
    assert started.headers["location"] == "/customers?done=queued&n=2"
    page = client.get(started.headers["location"])
    assert "2 customers queued for research." in page.text
    assert "unknown-code" not in client.get("/customers?done=unknown-code").text


def test_review_link_shows_how_much_is_waiting() -> None:
    from sqlalchemy import update

    from app.db.session import system_session
    from app.models import Customer
    from tests.factories import add_user

    seed = seed_tenant("A", "a@a.test")
    make_batch(seed, 3)
    add_user(seed, "rep@a.test", "rep")
    client = _signed_in(seed.admin_email)
    assert 'class="navcount"' not in client.get("/customers").text

    with system_session() as db:
        db.execute(update(Customer).values(website_status="review"))
        db.commit()
    page = client.get("/customers").text
    assert '<span class="navcount" aria-hidden="true">3</span>' in page
    assert ", 3 waiting" in page
    assert 'class="navcount"' not in _signed_in("rep@a.test").get("/customers").text


def test_budget_banner_warns_near_the_monthly_limit() -> None:
    from app.db.session import system_session
    from app.models import ProviderCall, Tenant

    seed = seed_tenant("A", "a@a.test")
    client = _signed_in(seed.admin_email)
    assert "research budget is used" not in client.get("/customers").text

    with system_session() as db:
        tenant = db.get(Tenant, seed.tenant_id)
        assert tenant is not None
        tenant.monthly_budget_inr = Decimal(100)
        db.add(ProviderCall(tenant_id=seed.tenant_id, platform="instagram", adapter="x",
                            operation="posts", results=1, units=1, cost_inr=Decimal(85),
                            latency_ms=1, status="ok"))  # fmt: skip
        db.commit()
    banner = client.get("/customers").text
    assert "of this month's ₹100 research budget is used (85%)" in banner
    assert 'href="/admin/settings">Adjust budget' in banner


def test_settings_spend_card_shows_budget_gauge_and_history() -> None:
    from app.db.session import system_session
    from app.models import ProviderCall, Tenant

    seed = seed_tenant("A", "a@a.test")
    client = _signed_in(seed.admin_email)
    with system_session() as db:
        tenant = db.get(Tenant, seed.tenant_id)
        assert tenant is not None
        tenant.monthly_budget_inr = Decimal(200)
        db.add(ProviderCall(tenant_id=seed.tenant_id, platform="web", adapter="x",
                            operation="search", results=1, units=1, cost_inr=Decimal(170),
                            latency_ms=1, status="ok"))  # fmt: skip
        db.commit()
    page = client.get("/admin/settings?days=7").text
    assert "85.0%" in page
    assert "Near the limit" in page
    assert '₹30.00</b> <span class="muted">left' in page
    assert 'href="/admin/settings?days=7#usage-title" aria-current="page"' in page
    assert 'data-export-csv="#usage-history"' in page
    assert "₹170.00" in page
    # An unknown period falls back to 30 days rather than failing.
    page = client.get("/admin/settings?days=12").text
    assert 'href="/admin/settings?days=30#usage-title" aria-current="page"' in page


def test_report_offers_the_pitch_as_plain_text() -> None:
    from app.pii.crypto import PiiCipher
    from tests.test_reports_e2e import (
        PRODUCTS,
        PitchModel,
        run_pipeline,
        save_profile_via_ui,
        seed_customer_with_claims,
    )

    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, PiiCipher(b"e" * 32, b"i" * 32))
    client = _signed_in(seed.admin_email)
    assert save_profile_via_ui(client, PRODUCTS) == 303
    run_pipeline(PitchModel())

    page = client.get(f"/customers/{customer_id}/report").text
    text = re.search(r'<pre hidden id="pitch-text">(.*?)</pre>', page, re.S)
    assert text
    assert 'data-copy="pitch-text"' in page
    # The whole call plan, section by section (D101).
    assert "\n5. Talking points\n- You design lab-grown engagement rings." in text.group(1)
    assert "<sup" not in text.group(1)  # no source numbers in the copy


def test_briefing_company_profile_card() -> None:
    from app.db.session import system_session
    from app.models import Customer
    from app.pii.crypto import PiiCipher
    from tests.test_reports_e2e import (
        PRODUCTS,
        PitchModel,
        run_pipeline,
        save_profile_via_ui,
        seed_customer_with_claims,
    )

    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, PiiCipher(b"e" * 32, b"i" * 32))
    client = _signed_in(seed.admin_email)
    assert save_profile_via_ui(client, PRODUCTS) == 303
    run_pipeline(PitchModel())

    page = client.get(f"/customers/{customer_id}/report").text
    card = page[page.index('class="card profile-card"') :]
    card = card[: card.index("</section>")]
    assert 'class="url-pill" href="https://acme-jewels.test"' in card
    assert '<span class="badge tone-emerald">Lab-grown</span>' in card
    assert '<span class="badge tone-ruby">Bridal</span>' in card
    assert "Has 500 employees" not in card  # unverified facts never reach the card

    # Scoring saved the same topics for the list filter, and the backfill rebuilds them.
    from app.research.priority import backfill_trade

    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        saved = (customer.priority_parts or {})["trade"]
        assert {"lab_grown", "bridal"} <= set(saved)
        customer.priority_parts = {"parts": []}
        db.commit()
        assert backfill_trade(db) == 1
        assert (customer.priority_parts or {}).get("trade") == saved
        assert backfill_trade(db) == 0  # nothing left to change
        db.commit()

    # A social page confirmed as the website before D73 is not shown as their website.
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.resolved_website = "https://www.instagram.com/acmejewels/"
        db.commit()
    page = client.get(f"/customers/{customer_id}/report").text
    card = page[page.index('class="card profile-card"') :]
    assert '<span class="muted">Not found</span>' in card[: card.index("</section>")]


def test_downloads_have_readable_names() -> None:
    import datetime as dt

    seed = seed_tenant("A", "a@a.test")
    make_batch(seed, 1)
    client = _signed_in(seed.admin_email)
    today = dt.date.today().isoformat()
    export = client.get("/customers/export.xlsx")
    disposition = export.headers["content-disposition"]
    assert f'filename="filtered-customers-results-{today}.xlsx"' in disposition


def test_error_page_survives_a_broken_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.web import errors

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("template failed")

    monkeypatch.setattr(errors.templates, "TemplateResponse", broken)
    response = TestClient(create_app()).get("/no-such-page", headers={"accept": "text/html"})
    assert response.status_code == 404
    assert "find that" in response.text
    assert 'href="/customers"' in response.text


def test_features_page_shows_this_workspaces_numbers_by_role() -> None:
    from sqlalchemy import select

    from app.db.session import system_session
    from app.models import Customer
    from tests.factories import add_user

    seed = seed_tenant("A", "a@a.test")
    make_batch(seed, 3)
    with system_session() as db:
        rows = db.scalars(select(Customer).order_by(Customer.source_row)).all()
        rows[0].priority_parts = {"parts": [], "trade": ["lab_grown", "bridal"]}
        rows[1].priority_parts = {"parts": [], "trade": ["bridal"]}
        db.commit()
    add_user(seed, "rep@a.test", "rep")

    admin = _signed_in(seed.admin_email).get("/features")
    assert admin.status_code == 200
    assert "Know every customer before you call" in admin.text
    assert '<b class="num">0</b><span class="muted">of 3 customers</span>' in admin.text
    assert 'href="/admin/costs"' in admin.text  # admins see the workspace group
    assert 'href="/features" aria-current="page"' in admin.text  # sidebar link

    rep = _signed_in("rep@a.test").get("/features")
    assert rep.status_code == 200
    assert "Run the workspace" not in rep.text
    assert 'aria-label="Open spending limits"' not in rep.text  # no links they cannot open
    assert 'href="/customers"' in rep.text
    assert 'href="/queue"' not in rep.text
    assert 'href="/batches' not in rep.text


def test_customers_index_searches_across_lists() -> None:
    seed = seed_tenant("A", "a@a.test")
    make_batch(seed, 3)
    make_batch(seed, 2)
    other = seed_tenant("B", "b@b.test")
    make_batch(other, 4)
    client = _signed_in(seed.admin_email)

    page = client.get("/customers").text
    assert "1 to 5 of 5" in page  # both lists, not the other workspace
    assert 'href="/batches' not in page  # no list pages to link to
    found = client.get("/customers?q=Co+1").text
    assert "1 to 2 of 2" in found  # "Co 1" in each list
    assert 'id="global-search"' in found


def test_customers_filter_by_trade() -> None:
    from sqlalchemy import select

    from app.db.session import system_session
    from app.models import Customer

    seed = seed_tenant("A", "a@a.test")
    make_batch(seed, 3)
    with system_session() as db:
        rows = db.scalars(select(Customer).order_by(Customer.source_row)).all()
        rows[0].priority_parts = {"parts": [], "trade": ["lab_grown", "bridal"]}
        rows[1].priority_parts = {"parts": [], "trade": ["bridal"]}
        db.commit()
    client = _signed_in(seed.admin_email)

    page = client.get("/customers").text
    chip = 'href="/customers?trade=bridal">Bridal <span class="count">2</span>'
    assert chip in page
    assert "Watches" not in page  # a chip that would match nobody is left out
    bridal = client.get("/customers?trade=bridal").text
    assert "1 to 2 of 2" in bridal
    assert "2 customers" in bridal
    assert "with bridal" in bridal
    assert '<input type="hidden" name="trade" value="bridal">' in bridal  # search keeps it
    both = client.get("/customers?trade=bridal&trade=lab_grown").text
    assert "1 to 1 of 1" in both
    assert "2 selected" in both
    assert 'href="/customers?trade=bridal"' in both  # Lab-grown chip now removes itself
    assert "1 to 3 of 3" in client.get("/customers?trade=nonsense").text  # unknown keys ignored


def test_bulk_research_rewrite_export_and_retry() -> None:
    from sqlalchemy import select, update

    from app.db.session import system_session
    from app.models import Customer, ResearchRun

    seed = seed_tenant("A", "a@a.test")
    make_batch(seed, 4)
    client = _signed_in(seed.admin_email)
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/customers").text)
    assert token
    with system_session() as db:
        ids = [str(i) for i in db.scalars(select(Customer.id).order_by(Customer.source_row))]

    form = {"csrf_token": token.group(1), "next": "/customers?show=all#row-x"}
    queued = client.post(
        "/customers/bulk", data=form | {"action": "research", "customer_ids": ids[:2]}
    )
    assert queued.headers["location"] == "/customers?show=all&done=queued&n=2#row-x"
    assert "2 customers queued for research" in client.get(queued.headers["location"]).text
    again = client.post(
        "/customers/bulk", data=form | {"action": "research", "customer_ids": ids[:2]}
    )
    assert "n=0" in again.headers["location"]  # already queued: skipped

    export = client.post(
        "/customers/bulk", data=form | {"action": "export", "customer_ids": ids[:3]}
    )
    assert export.headers["content-type"].startswith("application/vnd.openxmlformats")

    nothing = client.post("/customers/bulk", data=form | {"action": "research"})
    assert "done=nothing_selected" in nothing.headers["location"]
    evil = client.post(
        "/customers/bulk",
        data=form | {"action": "research", "customer_ids": ids[:1], "next": "https://evil.test/"},
    )
    assert evil.headers["location"].startswith("/customers?")

    drain_steps(counting_steps(Counter()))
    with system_session() as db:
        db.execute(update(ResearchRun).values(status="failed"))
        db.commit()
    page = client.get("/customers?show=failed").text
    assert "1 to 2 of 2" in page
    assert page.count(">Try again</button>") == 2  # each failed row offers it
    retry = client.post(
        "/customers/bulk", data=form | {"action": "research", "customer_ids": ids[:2]}
    )
    assert retry.headers["location"] == "/customers?show=all&done=queued&n=2#row-x"


def test_lead_fixes_customer_details_in_the_app() -> None:
    from sqlalchemy import select, update

    from app.db.session import system_session
    from app.models import AuditLog, Customer, DataQualityIssue

    seed = seed_tenant("A", "a@a.test")
    make_batch(seed, 2)
    client = _signed_in(seed.admin_email)
    with system_session() as db:
        first = db.scalars(select(Customer).order_by(Customer.source_row)).first()
        assert first
        cid = first.id
        db.execute(
            update(Customer)
            .where(Customer.id == cid)
            .values(company_name=None, status="needs_fix", website_status="confirmed")
        )
        db.add(
            DataQualityIssue(
                tenant_id=seed.tenant_id, customer_id=cid, code="missing_name",
                field="company_name", severity="blocker", suggestion="Add a name",
            )
        )  # fmt: skip
        db.commit()

    table = client.get("/customers").text
    assert f"/customers/{cid}/edit?next=" in table
    filtered = client.get("/customers?issue=missing_name").text
    assert "1 to 1 of 1" in filtered  # only the affected row

    page = client.get(f"/customers/{cid}/edit")
    assert page.status_code == 200
    assert "Add a name" in page.text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token
    form = {"csrf_token": token.group(1), "next": f"/customers?show=all#row-{cid}"}
    empty = client.post(f"/customers/{cid}/edit", data=form)
    assert empty.status_code == 400
    assert "at least a company name or a website" in empty.text

    saved = client.post(
        f"/customers/{cid}/edit",
        data=form | {"company_name": "Acme Jewels", "website": "acme-jewels.test", "city": "Surat"},
    )
    assert saved.headers["location"] == f"/customers?show=all&done=customer_saved#row-{cid}"
    with system_session() as db:
        c = db.get(Customer, cid)
        assert c
        assert (c.company_name, c.status, c.website_status) == (
            "Acme Jewels",
            "ready",
            "unresolved",
        )
        assert not db.scalars(
            select(DataQualityIssue).where(DataQualityIssue.code == "missing_name")
        ).all()
        log = db.scalars(select(AuditLog).where(AuditLog.action == "customer.edited")).one()
        assert "Acme" not in str(log.details)  # field names only

    same = client.post(
        f"/customers/{cid}/edit",
        data=form | {"company_name": "Acme Jewels", "website": c.website_url or "", "city": "Surat",
                     "country": c.country or ""},
    )  # fmt: skip
    assert "done=no_changes" in same.headers["location"]
    evil = client.post(
        f"/customers/{cid}/edit", data=form | {"company_name": "X", "next": "//evil.test"}
    )
    assert evil.headers["location"].startswith("/customers?")


def test_review_counts_only_websites_that_hold_a_customer_up() -> None:
    from sqlalchemy import select

    from app.db.session import system_session
    from app.models import Customer, Report, ResearchRun

    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 3)
    with system_session() as db:
        unsure, no_site, briefed = db.scalars(select(Customer).order_by(Customer.source_row)).all()
        unsure.website_status, unsure.resolved_website = "review", "https://co.test"
        unsure.website_confidence = 0.6
        no_site.website_status = briefed.website_status = "missing"
        run = ResearchRun(tenant_id=seed.tenant_id, customer_id=briefed.id, batch_id=batch_id,
                          status="partial", step="priority")  # fmt: skip
        db.add(run)
        db.flush()
        db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=briefed.id, version=1,
                      summary_claims=[], pitch={}, dropped={}))  # fmt: skip
        db.commit()
        briefed_name = briefed.company_name
    client = _signed_in(seed.admin_email)

    page = client.get("/review/websites").text
    assert 'Websites<span class="count">2</span>' in page  # not 3: one is already briefed
    assert '<span class="visually-hidden">, 2 waiting</span>' in page
    assert "2 waiting" in page
    assert "<b>1 optional</b>" in page  # the rail links to the optional table (D105)
    # The briefed customer is still offered, in the compact table after the ones that wait.
    optional = page.index("Optional: add a website for a full briefing")
    assert page.index('class="card review-card"') < optional < page.index(f"<b>{briefed_name}</b>")
    assert "Each already has a briefing from your record" in page


def test_review_triage_reads_plainly_and_advances() -> None:
    from sqlalchemy import select, update

    from app.db.session import system_session
    from app.models import Customer, SocialAccount

    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 3)
    signals = {"name": 0.9, "text": 0.3, "domain": 0.6, "city_on_page": True, "phone_on_page": True}
    with system_session() as db:
        db.execute(
            update(Customer).values(
                website_status="review", resolved_website="https://co.test",
                website_confidence=0.7, website_source="supplied", website_signals=signals,
            )
        )  # fmt: skip
        first, second, third = db.scalars(
            select(Customer).order_by(Customer.website_confidence, Customer.company_name)
        ).all()
        db.add(  # on a customer whose site stays: rejecting a site rejects its profiles too
            SocialAccount(
                tenant_id=seed.tenant_id, customer_id=third.id, platform="instagram",
                handle="co_zero", url="https://instagram.com/co_zero", match_score=0.6,
                match_signals={"via": ["placement"], "pages": 2, "handle_similarity": 0.55},
                status="review", discovered_via="placement", followers=1200,
                profile_meta={"display_name": "Co Zero Jewels", "bio": "Fine jewellery since 1990"},
            )
        )  # fmt: skip
        db.commit()
        first_id, second_id = first.id, second.id
    client = _signed_in(seed.admin_email)

    page = client.get("/review/websites").text
    assert "Name the site uses: strong match" in page
    assert "Company name in the page text: weak match" in page
    assert "Web address looks like the name: partial match" in page
    assert "Address came from your spreadsheet" in page
    assert "The phone number in your file appears on the site" in page
    assert "Is this Co 0" in page  # the question the card asks
    assert "Name 0.9" not in page
    assert 'data-key="a"' in page
    assert f'id="card-{first_id}"' in page

    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert token
    done = client.post(
        f"/review/websites/{first_id}",
        data={"csrf_token": token.group(1), "action": "reject",
              "next": f"/review/websites?batch={batch_id}#card-{second_id}"},
    )  # fmt: skip
    assert done.headers["location"] == (
        f"/review/websites?batch={batch_id}&done=website_reject#card-{second_id}"
    )
    evil = client.post(
        f"/review/websites/{second_id}",
        data={"csrf_token": token.group(1), "action": "reject", "next": "/admin/users"},
    )
    assert evil.headers["location"] == "/review/websites?done=website_reject"

    profiles = client.get("/review/profiles").text
    assert "Co Zero Jewels" in profiles
    assert "Fine jewellery since 1990" in profiles
    assert "1,200 followers" in profiles
    assert "Linked from the site&#39;s header or footer on 2 pages" in profiles
    assert "Handle looks like the company name: partial match" in profiles


def test_admin_changes_roles_and_names_but_keeps_an_admin() -> None:
    from sqlalchemy import select

    from app.auth.service import LastAdminError, change_role
    from app.db.session import system_session
    from app.models import AuditLog, User
    from tests.factories import add_user

    seed = seed_tenant("A", "a@a.test")
    rep_id = add_user(seed, "rep@a.test", "rep")
    admin = _signed_in(seed.admin_email)
    rep = _signed_in("rep@a.test")
    token = re.search(r'name="csrf_token" value="([^"]+)"', admin.get("/admin/users").text)
    assert token
    csrf = {"csrf_token": token.group(1)}

    own = admin.post(f"/admin/users/{seed.admin_id}/role", data=csrf | {"role": "rep"})
    assert own.status_code == 400
    assert "change your own role" in own.text

    promoted = admin.post(
        f"/admin/users/{rep_id}/role", data=csrf | {"role": "admin", "confirm": "yes"}
    )
    assert promoted.headers["location"] == "/admin/users?done=role_changed"
    assert rep.get("/admin/users").status_code == 200  # applies on their next page

    rep_token = re.search(r'name="csrf_token" value="([^"]+)"', rep.get("/admin/users").text)
    assert rep_token
    rep_csrf = {"csrf_token": rep_token.group(1)}
    demoted = rep.post(f"/admin/users/{seed.admin_id}/role", data=rep_csrf | {"role": "rep"})
    assert demoted.headers["location"] == "/admin/users?done=role_changed"
    assert admin.get("/admin/users").status_code == 403  # no longer an admin

    with system_session() as db:  # the promoted rep is now the only admin
        only = db.get(User, rep_id)
        assert only
        with pytest.raises(LastAdminError):
            change_role(db, user=only, role="rep", changed_by=seed.admin_id, ip=None)
    restored = rep.post(
        f"/admin/users/{seed.admin_id}/role", data=rep_csrf | {"role": "admin", "confirm": "yes"}
    )
    assert restored.headers["location"] == "/admin/users?done=role_changed"

    renamed = admin.post(
        f"/admin/users/{seed.admin_id}/name", data=csrf | {"display_name": "  Priya   Shah "}
    )
    assert renamed.headers["location"] == "/admin/users?done=user_updated"
    with system_session() as db:
        me = db.get(User, seed.admin_id)
        assert me
        assert me.display_name == "Priya Shah"
        roles = db.scalars(select(AuditLog).where(AuditLog.action == "user.role_changed")).all()
        assert {(r.details or {}).get("to") for r in roles} == {"admin", "rep"}
    assert "Priya Shah" in admin.get("/admin/users").text


def test_reps_start_on_customers_staff_on_the_dashboard_and_return_after_sign_in() -> None:
    from tests.factories import add_user

    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    fresh = TestClient(create_app(), follow_redirects=False)
    rep_home = "/customers"
    signed = fresh.post("/login", data={"email": "rep@a.test", "password": PASSWORD})
    assert signed.headers["location"] == rep_home
    assert fresh.get("/").headers["location"] == rep_home
    rep_page = fresh.get(rep_home).text
    assert f'class="brand" href="{rep_home}"' in rep_page
    assert 'href="/dashboard"' in rep_page  # every role has the dashboard (D117)
    assert 'href="/review/websites"' in rep_page  # Review of their own searches (D131)
    assert 'href="/admin/users"' not in rep_page
    assert fresh.get("/dashboard").status_code == 200
    admin = TestClient(create_app(), follow_redirects=False)
    assert (
        admin.post("/login", data={"email": seed.admin_email, "password": PASSWORD}).headers[
            "location"
        ]
        == "/dashboard"
    )
    assert admin.get("/").headers["location"] == "/dashboard"
    home = admin.get("/dashboard").text
    assert 'class="brand" href="/dashboard"' in home
    assert 'href="/dashboard" aria-current="page"' in home

    # A shared link survives sign-in; anything off-site or a sign-in page is ignored.
    visitor = TestClient(create_app(), follow_redirects=False)
    target = "/customers?q=Co+1&show=all"
    bounced = visitor.get(target)
    assert bounced.headers["location"] == "/login?next=%2Fcustomers%3Fq%3DCo%2B1%26show%3Dall"
    page = visitor.get(bounced.headers["location"]).text
    assert 'name="next" value="/customers?q=Co+1&amp;show=all"' in page
    login = {"email": "rep@a.test", "password": PASSWORD}
    back = visitor.post("/login", data=login | {"next": target})
    assert back.headers["location"] == target
    for evil in ("//evil.test/x", "https://evil.test", "/login", r"/\evil.test"):
        other = TestClient(create_app(), follow_redirects=False)
        assert other.post("/login", data=login | {"next": evil}).headers["location"] == rep_home
    assert visitor.post("/customers/bulk", data={}).status_code == 403  # posts never bounce


def test_reps_see_briefings_and_no_set_up_links() -> None:
    from app.db.session import system_session
    from tests.factories import add_user

    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    batch_id = make_batch(seed, 1)
    rep = _signed_in("rep@a.test")

    with system_session() as db:
        from sqlalchemy import select

        from app.models import Customer, Report, ResearchRun

        customer = db.scalars(select(Customer).where(Customer.batch_id == batch_id)).one()
        run = ResearchRun(tenant_id=seed.tenant_id, batch_id=batch_id, customer_id=customer.id,
                          status="done")  # fmt: skip
        db.add(run)
        db.flush()
        db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer.id,
                      version=1, pitch={}))  # fmt: skip
        db.commit()
        cid = customer.id
    table = rep.get("/customers").text
    assert f'href="/customers/{cid}/report"' in table
    assert "/edit?next=" not in table  # fixing details is for sales admins
    assert 'id="bulk-form"' not in table
    assert "Upload" not in table


def test_there_are_two_roles_and_nothing_else_is_accepted() -> None:
    """D122: Luke asked for Sales rep and Sales admin only."""
    from sqlalchemy import select, text
    from sqlalchemy.exc import IntegrityError

    from app.db.session import system_session
    from app.models import User
    from tests.factories import add_user

    seed = seed_tenant("A", "a@a.test")
    rep_id = add_user(seed, "rep@a.test", "rep")
    admin = _signed_in(seed.admin_email)
    page = admin.get("/admin/users").text
    for picker in re.findall(r'<select id="(?:role|r-[0-9a-f-]+)".*?</select>', page, re.S):
        offered = re.findall(r'<option value="(\w+)"[^>]*>([^<]+)<', picker)
        assert offered == [("rep", "Sales rep"), ("admin", "Sales admin")]
    assert "Sales lead" not in page
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert token
    csrf = {"csrf_token": token.group(1)}
    new = csrf | {"email": "x@a.test", "role": "lead", "password": "a long enough password"}
    assert admin.post("/admin/users", data=new).status_code == 422
    changed = admin.post(f"/admin/users/{rep_id}/role", data=csrf | {"role": "lead"})
    assert changed.status_code == 422
    with system_session() as db:
        assert sorted(db.scalars(select(User.email))) == ["a@a.test", "rep@a.test"]
        with pytest.raises(IntegrityError):  # the database refuses it too
            db.execute(text("UPDATE users SET role = 'lead' WHERE email = 'rep@a.test'"))


def test_a_rep_cannot_open_what_a_sales_admin_can() -> None:
    from tests.factories import add_user

    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    admin, rep = _signed_in(seed.admin_email), _signed_in("rep@a.test")
    for path in ("/reports", "/reports/calls.xlsx", "/customers/export.xlsx",
                 "/admin/users", "/admin/product-profile", "/admin/settings", "/admin/privacy",
                 "/admin/feedback", "/admin/health", "/admin/quality", "/admin/costs"):  # fmt: skip
        assert rep.get(path).status_code == 403, path
        assert admin.get(path).status_code == 200, path
    for path in ("/dashboard", "/customers", "/research/recent", "/features", "/review/websites",
                 "/review/profiles"):  # fmt: skip
        assert rep.get(path).status_code == 200, path


def test_promoting_to_admin_asks_first_and_roles_are_explained() -> None:
    from app.db.session import system_session
    from app.models import User
    from tests.factories import add_user

    seed = seed_tenant("A", "a@a.test")
    rep_id = add_user(seed, "rep@a.test", "rep")
    admin = _signed_in(seed.admin_email)
    page = admin.get("/admin/users").text
    assert "What each role can do" in page
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert token
    csrf = {"csrf_token": token.group(1)}

    ask = admin.post(f"/admin/users/{rep_id}/role", data=csrf | {"role": "admin"})
    assert ask.status_code == 200
    assert "Make <b>rep@a.test</b> a sales admin?" in ask.text
    with system_session() as db:
        user = db.get(User, rep_id)
        assert user
        assert user.role == "rep"  # nothing changes until confirmed
    done = admin.post(
        f"/admin/users/{rep_id}/role", data=csrf | {"role": "admin", "confirm": "yes"}
    )
    assert done.headers["location"] == "/admin/users?done=role_changed"
    down = admin.post(f"/admin/users/{rep_id}/role", data=csrf | {"role": "rep"})
    assert down.headers["location"] == "/admin/users?done=role_changed"  # no ask to step down


def test_sign_out_needs_the_page_token_and_unknown_pairs_are_404() -> None:
    seed = seed_tenant("A", "a@a.test")
    client = _signed_in(seed.admin_email)
    forged = client.post("/logout", data={}, headers={"accept": "text/html"})
    assert forged.status_code == 403
    assert client.get("/customers").status_code == 200  # still signed in
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/customers").text)
    assert token
    out = client.post("/logout", data={"csrf_token": token.group(1)})
    assert out.headers["location"] == "/login"
    assert client.get("/customers").headers["location"].startswith("/login")


def test_list_upload_the_call_queue_and_the_call_screen_are_gone() -> None:
    """Lists, the call queue and the step-by-step call screen were removed: every route of
    theirs is a 404 and no page links to them."""
    from app.db.session import system_session
    from app.models import Customer
    from tests.test_calls import briefed

    seed = seed_tenant("A", "a@a.test")
    (customer_id,) = briefed(seed, 1)
    client = _signed_in(seed.admin_email)
    page = client.get("/customers").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert token
    csrf = {"csrf_token": token.group(1)}
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        batch_id = customer.batch_id
    gets = [
        "/batches", f"/batches/{batch_id}", f"/batches/{batch_id}/progress",
        f"/batches/{batch_id}/mapping", f"/batches/{batch_id}/needs-fixing.csv",
        f"/batches/{batch_id}/export.xlsx", f"/batches/{batch_id}/export.csv", "/queue",
        f"/customers/{customer_id}/brief", f"/batch/{batch_id}", f"/batch/{batch_id}/export",
    ]  # fmt: skip
    for path in gets:
        assert client.get(path, headers={"accept": "text/html"}).status_code == 404, path
    posts = [
        "/batches", f"/batches/{batch_id}/mapping", f"/batches/{batch_id}/research",
        f"/duplicates/{uuid.uuid4()}", f"/customers/{customer_id}/owner",
        f"/customers/{customer_id}/brief", "/upload", "/research/batch",
    ]  # fmt: skip
    for path in posts:
        assert client.post(path, data=csrf).status_code in (404, 405), path
    for path in ("/customers", "/dashboard", f"/customers/{customer_id}/report", "/features",
                 "/assistant", "/reports"):  # fmt: skip
        html = client.get(path).text
        for gone in ('href="/batches', 'href="/queue', "/brief", "Upload list", "Call queue"):
            assert gone not in html, (path, gone)
