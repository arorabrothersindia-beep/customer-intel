"""D105: phone customer cards, Review's done state and optional table, and Products and
Settings at full width."""

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import Customer
from tests.factories import seed_tenant
from tests.test_calls import briefed, signed_in  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("db_clean")


def test_the_customer_name_opens_its_briefing() -> None:
    seed = seed_tenant("A", "a@a.test")
    first, *_ = briefed(seed, 2)
    page = signed_in("a@a.test").get("/customers").text
    assert f'<a class="cname-link" href="/customers/{first}/report">' in page


def test_review_says_nothing_waits_and_lists_optional_websites_compactly() -> None:
    seed = seed_tenant("A", "a@a.test")
    first, *_ = briefed(seed, 2)
    with system_session() as db:
        for customer in db.scalars(select(Customer)):
            customer.website_status = "missing"  # briefed from the record, no website found
        db.commit()
    page = signed_in("a@a.test").get("/review/websites").text
    assert "Optional: add a website for a full briefing" in page
    assert "Nothing waiting." in page
    assert 'class="data optional-table"' in page
    assert f'id="u-{first}"' in page  # a website field per customer
    assert "Search the web" in page


def test_products_and_settings_use_the_full_width() -> None:
    seed_tenant("A", "a@a.test")
    admin = signed_in("a@a.test")
    for url in ("/admin/product-profile", "/admin/settings"):
        page = admin.get(url).text
        assert '<div class="page wide-form">' in page, url
    assert 'class="settings-grid"' in admin.get("/admin/settings").text
