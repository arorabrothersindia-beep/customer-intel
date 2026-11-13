"""The rep's call loop (D103): the queue opens the call screen, Save call opens the next
customer in the queue's own order, the steps switch on one page, and no line says "[contact]"."""

import re
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.fmt import greet
from app.models import Report
from app.web.deps import templates
from tests.factories import add_user, seed_tenant
from tests.test_calls import _csrf, briefed, signed_in  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("db_clean")


def test_greet_fills_the_contact_or_says_there() -> None:
    line = "Hello [contact], I'm calling from LGD USA."
    assert greet(line) == "Hello there, I'm calling from LGD USA."
    assert greet(line, SimpleNamespace(contact_name="Priya Shah")) == (
        "Hello Priya, I'm calling from LGD USA."
    )
    assert greet(line, SimpleNamespace(contact_name="")) == "Hello there, I'm calling from LGD USA."
    assert greet(None) == ""


def test_queue_rows_open_the_call_screen_and_remember_the_queue() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    first, *_ = briefed(seed, 3)
    rep = signed_in("rep@a.test")
    queue = rep.get("/queue?fit=50").text
    assert f'href="/customers/{first}/brief?from=queue&amp;fit=50&amp;whose=mine"' in queue
    assert "Start call" in queue
    screen = rep.get(f"/customers/{first}/brief?from=queue&fit=50").text
    assert "1 of 3 in your queue" in screen
    assert 'aria-label="Other customers in your queue"' in screen


def test_save_call_opens_the_next_customer_in_queue_order() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    first, second, third = briefed(seed, 3)
    rep = signed_in("rep@a.test")
    ref = "from=queue&fit=50"

    token = _csrf(rep, f"/customers/{first}/brief?{ref}")
    saved = rep.post(f"/customers/{first}/calls?{ref}", data={"csrf_token": token,
                     "outcome": "voicemail"}, follow_redirects=False)  # fmt: skip
    where = saved.headers["location"]
    assert where.startswith(f"/customers/{second}/brief?{ref}&done=call_logged_next&undo=/calls/")
    landed = rep.get(where).text
    assert "Call saved. This is the next customer in your queue." in landed
    # The called customer rests and left the queue: the second is now first of two.
    assert "1 of 2 in your queue" in landed
    assert f'href="/customers/{third}/brief?{ref.replace("&", "&amp;")}" rel="next"' in landed

    # From anywhere else (a list, a search) Save call still goes back to the queue.
    token = _csrf(rep, f"/customers/{third}/brief")
    plain = rep.post(f"/customers/{third}/calls", data={"csrf_token": token,
                     "outcome": "voicemail"}, follow_redirects=False)  # fmt: skip
    assert plain.headers["location"].startswith("/queue?done=call_logged&undo=/calls/")


def test_the_last_customer_in_the_queue_goes_back_to_the_queue() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    (only,) = briefed(seed, 1)
    rep = signed_in("rep@a.test")
    token = _csrf(rep, f"/customers/{only}/brief?from=queue")
    saved = rep.post(f"/customers/{only}/calls?from=queue", data={"csrf_token": token,
                     "outcome": "voicemail"}, follow_redirects=False)  # fmt: skip
    assert saved.headers["location"].startswith("/queue?done=call_logged")


def test_all_four_steps_are_on_one_page_and_the_contact_stays() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    (customer,) = briefed(seed, 1)
    with system_session() as db:
        report = db.scalars(select(Report)).one()
        opener: dict[str, object] = {
            "text": "Hello [contact], I'm calling from LGD USA.",
            "claims": [],
        }
        report.pitch = {"opener": opener, "talking_points": [], "claim_ids": {}}
        db.commit()
    rep = signed_in("rep@a.test")
    url = f"/customers/{customer}/brief"
    page = rep.get(f"{url}?step=2&from=queue").text
    for n in (1, 2, 3, 4):
        assert f'data-step-panel="{n}"' in page
    assert 'data-step-panel="2">' in page  # the asked step is shown, the others hidden
    assert 'data-step-panel="1" hidden' in page
    assert "Hello there, I&#39;m calling from LGD USA." in page  # never a bare [contact]
    assert "[contact]" not in page
    # The reveal and the call form keep the queue, so the page stays in it after a POST.
    assert f'action="{url}?from=queue"' in page
    assert f'action="{url}/../calls' not in page
    assert re.search(rf'action="/customers/{customer}/calls\?from=queue"', page)


def test_ask_culet_offers_start_call_beside_the_briefing() -> None:
    customer_id = uuid.uuid4()
    message = SimpleNamespace(kind="pitch", id=uuid.uuid4(), status="done", role="assistant",
                              body={"opener": "Hi [contact]", "plan": [],
                                    "report_url": f"/customers/{customer_id}/report"})  # fmt: skip
    card = templates.get_template("_chat_message.html").render(
        m=message, thread=SimpleNamespace(id=uuid.uuid4(), customer_id=customer_id,
                                          state="chosen"),
        auth=SimpleNamespace(role="rep", user_id=uuid.uuid4(), csrf_token="t"),
    )  # fmt: skip
    assert f'href="/customers/{customer_id}/brief"' in card
    assert "Start call" in card
    assert "Hi there" in card
