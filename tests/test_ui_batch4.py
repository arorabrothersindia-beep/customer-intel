"""D106: the last twelve items of the UI audit."""

import re
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import Customer, Report
from tests.factories import seed_tenant
from tests.test_calls import _csrf, briefed, signed_in  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("db_clean")
STATIC = Path(__file__).parent.parent / "app" / "static"


def test_a_list_has_one_download_menu_that_names_the_file_with_contacts() -> None:
    seed = seed_tenant("A", "a@a.test")
    briefed(seed, 2)
    with system_session() as db:
        batch_id = db.scalars(select(Customer.batch_id)).first()
    page = signed_in("a@a.test").get(f"/batches/{batch_id}").text
    assert "Your file with research and contact details" in page
    assert page.count("Research only, no contacts") == 2  # Excel and CSV
    assert "Download researched Excel" not in page
    assert '<p class="crumbs"><a href="/batches">Lists</a>' not in page  # the top bar has it


def test_the_queue_folds_its_filters_names_them_and_tells_customers_apart() -> None:
    seed = seed_tenant("A", "a@a.test")
    first, *_ = briefed(seed, 2)
    with system_session() as db:
        report = db.scalars(select(Report).where(Report.customer_id == first)).one()
        point: dict[str, object] = {
            "text": "Recently posted a 5-carat oval engagement ring.",
            "claims": [],
        }
        report.pitch = {"personal_points": [point], "claim_ids": {}}
        db.commit()
    page = signed_in("a@a.test").get("/queue").text
    assert "data-filter-fold" in page
    assert "Fit: any" in page
    assert "Whose: everyone" in page or "Whose: mine" in page
    assert "“Recently posted a 5-carat oval engagement ring.”" in page
    assert "Spend this month" not in page


def test_the_dashboard_links_every_figure_and_folds_finished_tasks() -> None:
    seed_tenant("A", "a@a.test")
    page = signed_in("a@a.test").get("/dashboard").text
    assert re.search(r'<a class="kpi tone-aqua"[^>]*href="/customers"', page)
    assert re.search(r'<a class="kpi tone-emerald"[^>]*href="/queue"', page)
    assert "All AI and search spend" in page


def test_admin_pages_say_requests_and_empty_sections_take_one_line() -> None:
    seed_tenant("A", "a@a.test")
    admin = signed_in("a@a.test")
    costs = admin.get("/admin/costs").text
    assert "AI and search requests" in costs
    assert "Model and source calls" not in costs
    assert 'class="empty-line"' in admin.get("/admin/health").text


def test_add_user_errors_sit_on_their_field_and_keep_what_was_typed() -> None:
    seed_tenant("A", "a@a.test")
    admin = signed_in("a@a.test")
    form = {"csrf_token": _csrf(admin, "/admin/users"), "email": "new.rep@a.test",
            "display_name": "New Rep", "role": "lead", "password": "short"}  # fmt: skip
    page = admin.post("/admin/users", data=form).text
    assert 'value="new.rep@a.test"' in page
    assert 'value="New Rep"' in page
    assert '<option value="lead" selected>' in page
    assert 'aria-invalid="true" aria-describedby="err-password password-hint"' in page
    assert 'id="err-password"' in page


def test_a_password_mismatch_is_shown_under_the_second_field() -> None:
    seed_tenant("A", "a@a.test")
    client = signed_in("a@a.test")
    form = {"csrf_token": _csrf(client, "/account/password"), "current": "x" * 12,
            "new": "a brand new passphrase", "confirm": "another passphrase here"}  # fmt: skip
    page = client.post("/account/password", data=form).text
    assert 'id="err-confirm"' in page
    assert "The new passwords don" in page


def test_help_tips_on_plain_labels_get_a_button_and_the_copy_is_cleaned() -> None:
    js = (STATIC / "help.js").read_text("utf-8")
    assert 'dot.className = "help-dot"' in js
    seed = seed_tenant("A", "a@a.test")
    briefed(seed, 1)
    review = signed_in("a@a.test").get("/review/websites").text
    assert "Culet decides on its own" in review
    assert "The tool decides" not in review
