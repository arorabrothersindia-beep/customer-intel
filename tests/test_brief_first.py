"""Brief-first briefing (D71): the customer's local time, an at-a-glance band above the fold,
and the rest of the briefing in tabs whose panels keep their old anchors."""

import datetime as dt
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.localtime import local_time, zone_for
from app.models import Customer
from tests.factories import seed_tenant
from tests.test_calls import briefed, post_call, signed_in

pytestmark = pytest.mark.usefixtures("db_clean")


def test_the_zone_comes_from_the_state_province_or_country() -> None:
    assert zone_for("US", "ca") == "America/Los_Angeles"
    assert zone_for("US", "NY") == "America/New_York"
    assert zone_for(None, "TX") == "America/Chicago"  # a US state without a country
    assert zone_for("CA", "BC") == "America/Vancouver"
    assert zone_for("GB", None) == "Europe/London"
    assert zone_for("US", None) is None  # several zones: no guess
    assert zone_for("ZZ", None) is None


def test_local_time_reads_like_a_clock_and_knows_business_hours() -> None:
    customer = SimpleNamespace(country="US", region="CA", city="los angeles")
    # Wednesday 4 Nov 2026, 17:40 UTC = 9:40 am in Los Angeles
    lt = local_time(customer, now=dt.datetime(2026, 11, 4, 17, 40, tzinfo=dt.UTC))
    assert lt is not None
    assert (lt.clock, lt.place, lt.open_now, lt.day_note) == ("9:40 am", "Los Angeles", True, "")
    night = local_time(customer, now=dt.datetime(2026, 11, 5, 4, 5, tzinfo=dt.UTC))
    assert night is not None
    assert (night.clock, night.open_now) == ("8:05 pm", False)
    saturday = local_time(customer, now=dt.datetime(2026, 11, 7, 18, 0, tzinfo=dt.UTC))
    assert saturday is not None
    assert (saturday.open_now, saturday.day_note) == (False, "Saturday")
    assert local_time(SimpleNamespace(country="US", region=None, city="Austin")) is None


def test_the_briefing_leads_with_the_band_and_tabs_keep_the_old_anchors() -> None:
    seed = seed_tenant("A", "a@a.test")
    [customer_id] = briefed(seed, 1)
    with system_session() as db:
        customer = db.scalars(select(Customer)).one()
        customer.country, customer.region, customer.city = "US", "CA", "los angeles"
        db.commit()
    admin = signed_in(seed.admin_email)

    page = admin.get(f"/customers/{customer_id}/report").text
    assert 'aria-label="At a glance"' in page
    assert "in Los Angeles" in page
    assert "Not called yet" in page
    assert page.index('aria-label="At a glance"') < page.index("data-tabs")
    for anchor in ("pitch", "calls", "opportunities", "evidence", "facts", "privacy"):
        assert f'id="{anchor}"' in page
    assert 'href="#activity"' not in page  # no social stats, no Social tab

    post_call(admin, customer_id, outcome="meeting", note="")
    page = admin.get(f"/customers/{customer_id}/report").text
    assert '<a href="#calls">Meeting booked</a>' in page
