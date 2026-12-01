"""When a closed customer next opens, in the team's own time."""

import datetime as dt
from types import SimpleNamespace

from app.localtime import local_time, opens_for_team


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
