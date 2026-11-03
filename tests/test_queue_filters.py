"""Call queue filters (D72): segment, fit, state, not called yet and callable now, all kept in
the link, plus when a closed customer next opens in the team's own time."""

import datetime as dt
from collections.abc import Iterable
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.localtime import local_time, opens_for_team
from app.models import Customer
from app.web import call_queue
from tests.factories import seed_tenant
from tests.test_calls import briefed, post_call, signed_in

pytestmark = pytest.mark.usefixtures("db_clean")


def test_a_closed_customer_says_when_it_opens_in_the_teams_time() -> None:
    customer = SimpleNamespace(country="US", region="NY", city="new york")
    # Wednesday 4 Nov 2026, 02:00 UTC = Tuesday 9 pm in New York, 7:30 am in India
    lt = local_time(customer, now=dt.datetime(2026, 11, 4, 2, 0, tzinfo=dt.UTC))
    assert lt is not None
    assert not lt.open_now
    assert lt.opens_at == dt.datetime(2026, 11, 4, 9, 0, tzinfo=lt.when.tzinfo)
    assert opens_for_team(lt) == "7:30 pm your time"  # same day in India
    # Friday 8 pm in New York: next opening is Monday, so the day is named
    friday = local_time(customer, now=dt.datetime(2026, 11, 7, 1, 0, tzinfo=dt.UTC))
    assert friday is not None
    assert opens_for_team(friday) == "Mon 7:30 pm your time"


def test_filters_narrow_the_queue_and_survive_in_every_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = seed_tenant("A", "a@a.test")
    first, second, third = briefed(seed, 3)  # fit 90, 89, 88
    with system_session() as db:
        rows = {c.id: c for c in db.scalars(select(Customer))}
        rows[first].segment, rows[first].country, rows[first].region = "Retailers", "US", "CA"
        rows[second].segment, rows[second].country, rows[second].region = "Wholesalers", "US", "NY"
        rows[third].segment, rows[third].priority_score = "Retailers", 60
        db.commit()
    admin = signed_in(seed.admin_email)

    def shown(query: str) -> set[object]:
        page = admin.get(f"/queue?{query}").text
        return {cid for cid in (first, second, third) if f"/customers/{cid}/report" in page}

    assert shown("segment=Retailers") == {first, third}
    assert shown("fit=80") == {first, second}
    assert shown("state=ny") == {second}
    assert shown("segment=Retailers&fit=80") == {first}

    def only_california(pairs: Iterable[tuple[str | None, str | None]]) -> list[tuple[str, str]]:
        return [("US", "CA")]

    monkeypatch.setattr(call_queue, "open_pairs", only_california)
    assert shown("now=1") == {first}

    post_call(admin, first, outcome="voicemail")  # first now rests; fresh hides called ones too
    assert shown("fresh=1&all=1") == {second, third}

    page = admin.get("/queue?segment=Retailers&fit=70").text
    assert "Clear filters" in page
    nothing = admin.get("/queue?segment=Retailers&fit=80&state=NY").text
    assert "No one matches these filters" in nothing


def no_link(**_: Any) -> str:
    return ""


def test_page_links_keep_the_filters_and_show_all() -> None:
    queue = call_queue.CallQueue(
        rows=[], total=0, page=2, pages=3, list_id=None, lists=[], link=no_link,
    )  # fmt: skip
    assert queue.first == 0
    seed = seed_tenant("A", "a@a.test")
    briefed(seed, 1)
    with system_session() as db:
        result = call_queue.load_queue(
            db, list_id=None, page=1, for_staff=True, show_all=True,
            filters=call_queue.QueueFilters(segment="Retailers", min_fit=70),
        )  # fmt: skip
    link = result.link(page=2)
    assert "all=1" in link
    assert "segment=Retailers" in link
    assert "fit=70" in link
    assert "page=2" in link
    assert "page=" not in result.link(page=1)
