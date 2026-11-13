"""D105: the call screen uses its main column, phone customer cards, Review's done state and
optional table, and Products and Settings at full width."""

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import Customer, Report
from tests.factories import add_user, seed_tenant
from tests.test_calls import _csrf, briefed, signed_in  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("db_clean")


def test_the_call_screen_shows_time_gatekeeper_cards_and_the_last_note() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    (customer_id,) = briefed(seed, 1)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.country, customer.region = "GB", None  # one time zone: a local time is known
        report = db.scalars(select(Report)).one()
        line: dict[str, object] = {
            "text": "Could I speak to whoever buys your diamonds?",
            "claims": [],
        }
        objection: dict[str, object] = {
            "objection": "We have a supplier.",
            "response": "Many keep two.",
            "claims": [],
        }
        report.pitch = {
            "opener": {"text": "Hello [contact], I'm calling from LGD USA.", "claims": []},
            "talking_points": [], "personal_points": [], "objections": [objection],
            "gatekeeper": [line], "claim_ids": {}, "plan": 1,
        }  # fmt: skip
        db.commit()
    rep = signed_in("rep@a.test")
    url = f"/customers/{customer_id}/brief"
    rep.post(f"/customers/{customer_id}/calls", data={"csrf_token": _csrf(rep, url),
             "outcome": "voicemail", "note": "Ask for the buyer on Tuesdays"})  # fmt: skip
    page = rep.get(url).text
    assert "If someone else answers" in page
    assert "Could I speak to whoever buys your diamonds?" in page
    assert ' there<span class="sep">' in page  # their local time in the header
    assert "“Ask for the buyer on Tuesdays”" in page  # the last call's note in full
    main = page.split('<section class="main"')[1].split('<aside class="side">')[0]
    assert 'class="call-extra"' in main  # read-aloud cards in the wide column
    assert "If they say" in main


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
