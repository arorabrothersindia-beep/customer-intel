"""Pre-call preparation (D113): what to know before the call, likely needs each with a question
to confirm them, why each question is asked, and how much of the plan is about the customer."""

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import Report
from app.pii.crypto import PiiCipher
from app.reports.prep import before_you_call
from app.reports.view import CitedView
from tests.factories import seed_tenant
from tests.test_reports_e2e import (
    PitchModel,
    _client,  # pyright: ignore[reportPrivateUsage]
    run_pipeline,
    save_profile_via_ui,
    seed_customer_with_claims,
)


def _view(**kw: Any) -> Any:
    base: dict[str, Any] = {"summary": None, "likely_needs": [], "assessment": None}
    return SimpleNamespace(**{**base, **kw})


def test_what_was_not_found_says_ask_instead_of_assuming() -> None:
    customer: Any = SimpleNamespace(last_sale_on=None, segment=None)
    lines = before_you_call(_view(), {"kinds": [], "labels": [], "openings": []}, customer)
    by = {line.label: line for line in lines}
    assert by["Who they are"].missing
    assert "ask what they do" in by["Who they are"].text
    assert by["What they sell"].missing
    assert by["How they buy"].text == "Not in our records."
    assert by["What is new"].missing
    assert by["Why they may need us"].missing
    assert "Worth the call?" not in by  # no assessment: no rating to show


def test_what_was_found_is_put_first_with_its_sources() -> None:
    import datetime as dt

    customer: Any = SimpleNamespace(last_sale_on=dt.date(2026, 3, 2), segment="Retailers")
    view = _view(
        summary=CitedView("The business sells bridal jewellery.", [1]),
        likely_needs=[{"need": CitedView("They probably need centre stones.", [2]),
                       "question": CitedView("How do you source centre stones?", [2])}],
        assessment={"potential": "high", "priority": "medium",
                    "priority_reason": CitedView("No order since March.", [3]),
                    "findings": [{"label": "Suppliers and competitors",
                                  "status": "not_available"}]},
    )  # fmt: skip
    trade = {"kinds": ["Retail jeweller"], "labels": ["Bridal", "Retail", "Trade terms"],
             "openings": [], "social": None}  # fmt: skip
    by = {line.label: line for line in before_you_call(view, trade, customer)}
    assert by["Who they are"].text.startswith("Retail jeweller. The business sells")
    assert by["Who they are"].refs == [1]
    assert by["How they buy"].text.startswith("Retail business; last ordered from us on 02 Mar")
    assert "trade terms" in by["How they buy"].text
    assert by["Why they may need us"].refs == [2]
    assert by["Worth the call?"].text.startswith("Potential High, priority Medium.")
    assert by["Still unknown: ask"].text == "Suppliers and competitors."


@pytest.mark.usefixtures("db_clean")
def test_likely_needs_are_checked_and_the_pages_show_the_preparation(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    admin = _client("admin@lgd.test")
    assert save_profile_via_ui(admin) == 303
    run_pipeline(PitchModel())

    with system_session() as db:
        report = db.scalars(select(Report)).one()
        needs = (report.pitch or {})["likely_needs"]
    # The unknown fact and the need without a question are dropped.
    assert [n["need"]["text"] for n in needs] == [
        "They probably need solitaire centre stones for their bridal collection."
    ]
    page = admin.get(f"/customers/{customer_id}/report")
    assert "Before you call" in page.text
    assert "Likely needs to confirm on the call" in page.text
    for heading in (  # Luke's blocks (D116, D139), those this test customer has data for
        "Website Research Criteria",
        "Pre-Call Preparation and Sales Approach",
    ):
        assert heading in page.text
    assert "Business Potential and Opportunity Identification" not in page.text  # D139
    # No Google listing or reviews for this customer, and no "ask them" box (D140).
    assert "<dt>Google rating</dt>" not in page.text
    assert "Not found, so ask them" not in page.text
    assert "Nothing found on their pages yet." in page.text  # no social pages
    assert "Not available" not in page.text.split('id="overview"')[1].split("</section>")[0]
    assert page.text.index('id="overview"') < page.text.index('id="pitch"')  # shown first
