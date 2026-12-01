"""D106: the last twelve items of the UI audit."""

import re
from pathlib import Path

import pytest

from tests.factories import seed_tenant
from tests.test_calls import _csrf, briefed, signed_in  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("db_clean")
STATIC = Path(__file__).parent.parent / "app" / "static"


def test_the_dashboard_links_every_figure() -> None:
    seed_tenant("A", "a@a.test")
    page = signed_in("a@a.test").get("/dashboard").text
    assert re.search(r'<a class="kpi tone-sapphire"[^>]*href="/research/recent"', page)
    assert re.search(r'<a class="kpi tone-emerald"[^>]*href="/customers\?show=reports"', page)
    assert re.search(r'<a class="kpi tone-ruby"[^>]*href="/customers\?show=failed"', page)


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
            "display_name": "New Rep", "role": "admin", "password": "short"}  # fmt: skip
    page = admin.post("/admin/users", data=form).text
    assert 'value="new.rep@a.test"' in page
    assert 'value="New Rep"' in page
    assert '<option value="admin" selected>' in page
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
