"""No pitch line says "[contact]": it becomes the contact's first name, or "there", on the
briefing and in Ask Culet."""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.fmt import greet
from app.models import Report
from app.web.deps import templates
from tests.factories import add_user, seed_tenant
from tests.test_calls import briefed, signed_in


def test_greet_fills_the_contact_or_says_there() -> None:
    line = "Hello [contact], I'm calling from LGD USA."
    assert greet(line) == "Hello there, I'm calling from LGD USA."
    assert greet(line, SimpleNamespace(contact_name="Priya Shah")) == (
        "Hello Priya, I'm calling from LGD USA."
    )
    assert greet(line, SimpleNamespace(contact_name="")) == "Hello there, I'm calling from LGD USA."
    assert greet(None) == ""


@pytest.mark.usefixtures("db_clean")
def test_the_briefing_never_shows_a_bare_contact_placeholder() -> None:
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
    page = signed_in("rep@a.test").get(f"/customers/{customer}/report").text
    assert "Hello there, I&#39;m calling from LGD USA." in page
    assert "[contact]" not in page


def test_ask_culet_links_the_pitch_to_the_full_briefing() -> None:
    customer_id = uuid.uuid4()
    message = SimpleNamespace(kind="pitch", id=uuid.uuid4(), status="done", role="assistant",
                              body={"opener": "Hi [contact]", "plan": [],
                                    "report_url": f"/customers/{customer_id}/report"})  # fmt: skip
    card = templates.get_template("_chat_message.html").render(
        m=message, thread=SimpleNamespace(id=uuid.uuid4(), customer_id=customer_id,
                                          state="chosen"),
        auth=SimpleNamespace(role="rep", user_id=uuid.uuid4(), csrf_token="t"),
    )  # fmt: skip
    assert f'href="/customers/{customer_id}/report"' in card
    assert "/brief" not in card
    assert "Hi there" in card
