"""The 15-section calling framework (D101): its checks, and the same plan on every surface."""

import io
import json
import re
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from docx import Document
from sqlalchemy import select

from app.db.session import system_session
from app.llm.router import Completion
from app.models import Claim, Customer, Report
from app.pii.crypto import PiiCipher
from app.reports.call_plan import TOTAL, build_plan, plan_dicts, plan_text
from app.reports.generate import (
    Cited,
    CloseOut,
    FollowUpOut,
    PitchOut,
    _Validator,  # pyright: ignore[reportPrivateUsage]
)
from app.reports.view import build_view
from app.web.deps import templates
from tests.factories import seed_tenant
from tests.test_reports_e2e import (
    PitchModel,
    run_pipeline,
    save_profile_via_ui,
    seed_customer_with_claims,
)
from tests.test_reports_e2e import _client as login  # pyright: ignore[reportPrivateUsage]

OFFER = (
    "Certified lab-grown diamonds for jewellers. IGI certificates on every stone over 0.3 ct. "
    "Lab-grown solitaires IGI-certified round and oval stones"
)


def _c(text: str, claims: list[str] | None = None, factual: bool = False) -> Cited:
    return Cited(text=text, claims=claims or [], factual=factual)


def _claims() -> dict[str, Claim]:
    return {
        "C1": Claim(field="product", text="Designs lab-grown diamond engagement rings.",
                    status="verified"),
        "C2": Claim(field="product", text="Shows solitaire rings in its photos.",
                    status="inferred"),
    }  # fmt: skip


def test_the_call_plan_is_checked_like_the_pitch() -> None:
    check = _Validator(_claims(), "Acme Jewels", {"LGD-SOL"}, OFFER)
    out = PitchOut(
        summary=_c("The business designs rings.", ["C1"], True), opportunities=[],
        opener=_c("Hi."), talking_points=[], objections=[],
        objective=_c("Book a meeting about solitaires for their engagement rings.", ["C1"], True),
        gatekeeper=[_c("Hi, I'm calling from LGD USA about our LGD-SOL stones. Could I speak "
                       "to the owner or whoever buys your diamonds?")],
        discovery_questions=[
            _c("Which ring styles sell best for you?", ["C1"]),
            _c("You also repair watches, don't you?", [], True),  # a fact with no source
        ],
        value_proposition=_c("You design lab-grown engagement rings, and our certified "
                             "lab-grown diamonds suit them.", ["C1"], True),
        advantages=[
            _c("Every stone over 0.3 ct comes with an IGI certificate."),
            _c("The fastest delivery in the whole industry."),  # not in the product profile
        ],
        qualification_questions=[_c("Who decides which stones you buy?")],
        close=CloseOut(next_step="samples",
                       line=_c("We'll send you free samples this week.", ["C1"], True)),
        follow_up=FollowUpOut(
            email_subject="Certified stones for your rings",
            email_body=_c("Hi [contact], thanks for your time today. You design lab-grown "
                          "engagement rings, and our certified solitaires could suit them.",
                          ["C1"], True),
            whatsapp=_c("Hi [contact], our records show you are a wholesale account.",
                        ["C1"], True),
            next_call="Call again in three working days about the quotation.",
        ),
    )  # fmt: skip
    plan = check.plan(out)

    assert plan["plan"] == 1
    assert plan["objective"]["claims"] == ["C1"]
    assert "LGD-SOL" not in plan["gatekeeper"][0]["text"]  # codes are never read out
    assert [q["text"] for q in plan["discovery_questions"]] == [
        "Which ring styles sell best for you?"
    ]
    assert plan["value_proposition"]["claims"] == ["C1"]
    assert [a["text"] for a in plan["advantages"]] == [
        "Every stone over 0.3 ct comes with an IGI certificate."
    ]
    assert plan["close"] is None  # free samples are not in the product profile
    assert plan["follow_up"]["email"]["claims"] == ["C1"]
    assert plan["follow_up"]["email_subject"] == "Certified stones for your rings"
    assert plan["follow_up"]["whatsapp"] is None  # reads the internal record aloud
    assert plan["follow_up"]["next_call"].startswith("Call again")
    dropped = json.dumps(check.dropped)
    for reason in ("not in the product profile", "promises terms", "internal record",
                   "no verified fact cited"):  # fmt: skip
        assert reason in dropped, reason


def test_a_close_names_its_next_step_only_from_the_list() -> None:
    check = _Validator(_claims(), "Acme Jewels", set(), OFFER)
    base: dict[str, Any] = {"summary": _c("x"), "opportunities": [], "opener": _c("x"),
                            "talking_points": [], "objections": []}  # fmt: skip
    line = _c("Could I send you a quotation for certified solitaires?")
    ok = check.plan(PitchOut(**base, close=CloseOut(next_step="Quotation", line=line)))
    odd = check.plan(PitchOut(**base, close=CloseOut(next_step="dinner", line=line)))
    assert ok["close"]["next_step"] == "quotation"
    assert odd["close"]["next_step"] is None
    assert check.plan(PitchOut(**base))["gatekeeper"] == []  # a smaller model's answer reads


class PlanModel(PitchModel):
    """The scripted pitch plus a full call plan."""

    def complete(self, **kw: Any) -> Completion:
        done = super().complete(**kw)
        data = json.loads(done.text)
        ids = dict(re.findall(r"^(C\d+) \[\w+\] \(\w+\) (.*)$", kw["content"][0]["text"], re.M))
        rings = next(cid for cid, t in ids.items() if "engagement rings" in t)
        bridal = next(cid for cid, t in ids.items() if "bridal" in t)
        data |= {
            "opener": {"text": "I saw you design lab-grown engagement rings.",
                       "claims": [rings], "factual": True},
            "objective": {"text": "Introduce certified solitaires for their bridal line and "
                          "book a meeting.", "claims": [bridal], "factual": True},
            "gatekeeper": [{"text": "Hi, I'm calling from LGD USA. Could I speak to whoever "
                            "buys diamonds for your rings?", "claims": [], "factual": False}],
            "discovery_questions": [{"text": "Which bridal styles sell best for you?",
                                     "claims": [bridal], "factual": False}],
            "value_proposition": {"text": "You design lab-grown engagement rings, and our "
                                  "IGI-certified solitaires suit them.", "claims": [rings],
                                  "factual": True},
            "advantages": [{"text": "IGI certificates on every stone over 0.3 ct.",
                            "claims": [], "factual": False}],
            "qualification_questions": [{"text": "Who decides which stones you buy?",
                                         "claims": [], "factual": False}],
            "close": {"next_step": "meeting", "line": {
                "text": "Could we book twenty minutes next week to go through solitaires for "
                        "your bridal collection?", "claims": [bridal], "factual": True}},
            "follow_up": {
                "email_subject": "Solitaires for your bridal collection",
                "email_body": {"text": "Hi [contact], thanks for your time today. Your bridal "
                               "collection could suit our certified solitaires. LGD USA",
                               "claims": [bridal], "factual": True},
                "whatsapp": {"text": "Hi [contact], thanks for the call. Happy to send our "
                             "solitaire list for your bridal collection.",
                             "claims": [bridal], "factual": True},
                "next_call": "Call again in three working days.",
            },
        }  # fmt: skip
        return Completion(json.dumps(data), done.stop_reason, done.input_tokens,
                          done.output_tokens)  # fmt: skip


def _briefed(cipher: PiiCipher) -> uuid.UUID:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    assert save_profile_via_ui(login("admin@lgd.test")) == 303
    run_pipeline(PlanModel())
    return customer_id


@pytest.mark.usefixtures("db_clean")
def test_every_surface_shows_the_same_fifteen_step_plan(cipher: PiiCipher) -> None:
    customer_id = _briefed(cipher)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        report = db.scalars(select(Report)).one()
        assert customer is not None
        view = build_view(db, customer, report)
    plan = build_plan(view)
    assert view.has_plan
    assert [s.n for s in plan] == list(range(1, TOTAL + 1))  # every section has content
    titles = [s.title for s in plan]
    close = next(s for s in plan if s.key == "close")
    assert close.lines[0].label == "Book a meeting"
    follow = next(s for s in plan if s.key == "follow_up")
    assert [ln.label for ln in follow.lines] == ["Email", "WhatsApp", "Next call"]
    assert follow.lines[0].text.startswith("Subject: Solitaires for your bridal collection")

    admin = login("admin@lgd.test")
    page = admin.get(f"/customers/{customer_id}/report").text
    for title in titles:
        assert title in page, title
    assert "Written before the full call plan" not in page
    assert 'href="#c' in page  # plan lines keep their sources

    brief = admin.get(f"/customers/{customer_id}/brief").text
    assert "Full call plan" in brief
    assert "Gatekeeper script" in brief
    step4 = admin.get(f"/customers/{customer_id}/brief?step=4").text
    assert "Book a meeting" in step4
    assert "twenty minutes next week" in step4
    assert "Solitaires for your bridal collection" in step4  # the copied follow-up email

    docx = admin.get(f"/customers/{customer_id}/report.docx")
    text = "\n".join(p.text for p in Document(io.BytesIO(docx.content)).paragraphs)
    for n, title in ((4, "Gatekeeper script"), (13, "Closing strategy"),
                     (14, "Follow-up strategy"), (15, "Research notes")):  # fmt: skip
        assert f"{n}. {title}" in text
    pdf = admin.get(f"/customers/{customer_id}/report.pdf")
    assert pdf.status_code in (200, 503)  # 503 where WeasyPrint's native libraries are absent

    copied = plan_text(plan, "Acme")
    assert "4. Gatekeeper script" in copied
    assert "- Email: Subject:" in copied
    message = SimpleNamespace(kind="pitch", id=uuid.uuid4(), status="done", role="assistant",
                              body={"opener": "Hi", "plan": plan_dicts(plan),
                                    "report_url": "/x"})  # fmt: skip
    card = templates.get_template("_chat_message.html").render(
        m=message, thread=SimpleNamespace(id=uuid.uuid4(), customer_id=customer_id,
                                          state="chosen"),
        auth=SimpleNamespace(role="admin", user_id=uuid.uuid4(), csrf_token="t"),
    )  # fmt: skip
    assert f"Full call plan, {TOTAL} steps" in card
    assert "Qualification questions" in card


@pytest.mark.usefixtures("db_clean")
def test_a_briefing_written_before_the_plan_says_so_and_still_shows(cipher: PiiCipher) -> None:
    customer_id = _briefed(cipher)
    with system_session() as db:
        report = db.scalars(select(Report)).one()
        old = {k: v for k, v in (report.pitch or {}).items()
               if k in ("opener", "talking_points", "personal_points", "call_script",
                        "objections", "claim_ids")}  # fmt: skip
        report.pitch = old
        db.commit()
    page = login("admin@lgd.test").get(f"/customers/{customer_id}/report")
    assert page.status_code == 200
    assert "Written before the full call plan" in page.text
    assert "Add the full call plan now" in page.text  # admins and leads can rewrite it
    assert "Call script" in page.text
    assert "Gatekeeper script" not in page.text
