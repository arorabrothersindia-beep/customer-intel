"""The calling framework (D101): one report as 15 numbered sections, in calling order.

Built once from a ReportView and rendered by every surface (the full briefing, the call
screen, Ask Culet, PDF and Word), so they never disagree. Each section keeps the sources of its
lines; a section with nothing in it is left out, and Research notes always says what is missing.
"""

from dataclasses import dataclass, field
from typing import Any

from app.reports.erp_facts import ERP_FIELD
from app.reports.view import CitedView, ReportView

NEXT_STEP_LABELS = {
    "meeting": "Book a meeting", "quotation": "Send a quotation", "samples": "Send samples",
    "trial": "Agree a trial order", "catalogue": "Send the catalogue",
    "call back": "Agree a call back",
}  # fmt: skip


@dataclass
class PlanLine:
    text: str
    refs: list[int] = field(default_factory=list[int])
    label: str = ""  # "Greeting", "Question", "Email", the objection, ...
    say: bool = True  # said or sent to the customer, so it can be copied


@dataclass
class PlanSection:
    n: int
    key: str
    title: str
    purpose: str
    lines: list[PlanLine]
    note: str = ""


SECTIONS = (
    ("research", "Company research", "Understand their business before calling."),
    ("objective", "Call objective", "What this call should achieve."),
    ("open", "Open with", "The first 15 to 20 seconds."),
    ("gatekeeper", "Gatekeeper script", "Get through to the owner or the buyer."),
    ("talking", "Talking points", "Key points to make during the call."),
    ("discovery", "Discovery questions", "Learn their business, needs and challenges."),
    ("value", "Value proposition", "Why they should consider us."),
    ("products", "Products to offer", "What fits them from our range."),
    ("advantages", "Competitive advantages", "Our strengths, as our product profile states them."),
    ("script", "Call script", "The whole call, from opening to close."),
    ("objections", "If they say", "Answers to likely objections."),
    ("qualify", "Qualification questions", "Is this a real potential buyer?"),
    ("close", "Closing strategy", "The next step to ask for."),
    ("follow_up", "Follow-up strategy", "Email, WhatsApp and the next call."),
    ("notes", "Research notes", "What is checked, what is assumed, what is missing."),
)
TOTAL = len(SECTIONS)


def _line(item: CitedView | None, label: str = "", say: bool = True) -> list[PlanLine]:
    return [PlanLine(item.text, list(item.refs), label, say)] if item else []


def _lines(items: list[CitedView], label: str = "", say: bool = True) -> list[PlanLine]:
    return [PlanLine(i.text, list(i.refs), label, say) for i in items]


def script_label(index: int, count: int, text: str) -> str:
    if index == 0:
        return "Greeting"
    if index == count - 1:
        return "Close"
    return "Question" if text.rstrip().endswith("?") else "Say"


def build_plan(v: ReportView) -> list[PlanSection]:
    """The report as the 15 sections that have something in them, numbered as in the
    framework (a missing section keeps its number free, so "7. Value proposition" is always 7)."""
    research = _line(v.summary, say=False)
    for label, items in v.claims_by_field.items():
        if len(research) >= 4:
            break
        fact = next((c for c in items if c.status == "verified" and c.field != ERP_FIELD), None)
        if fact is not None:
            research.append(PlanLine(fact.text, [fact.number], label, say=False))

    script = [
        PlanLine(p.text, list(p.refs), script_label(i, len(v.call_script), p.text))
        for i, p in enumerate(v.call_script)
    ]
    objections = [
        PlanLine(str(o.get("response") or ""), list(o.get("refs") or []),
                 f"“{o.get('objection') or ''}”")
        for o in v.objections if o.get("response")
    ]  # fmt: skip
    products = [
        PlanLine(f"{o.title}: {o.rationale}", list(o.refs),
                 f"{o.product_name}{', inferred' if o.inferred else ''}", say=False)
        for o in v.opportunities
    ]  # fmt: skip
    close = _line(v.close, NEXT_STEP_LABELS.get(v.next_step or "", "Ask"))
    follow: list[PlanLine] = []
    if v.email:
        subject = f"Subject: {v.email_subject}\n\n" if v.email_subject else ""
        follow.append(PlanLine(subject + v.email.text, list(v.email.refs), "Email"))
    follow += _line(v.whatsapp, "WhatsApp")
    if v.next_call:
        follow.append(PlanLine(v.next_call, [], "Next call", say=False))

    verified = sum(1 for items in v.claims_by_field.values() for c in items
                   if c.status == "verified")  # fmt: skip
    assumed = [c for items in v.claims_by_field.values() for c in items if c.status != "verified"]
    notes = [PlanLine(f"{verified} checked fact{'s' if verified != 1 else ''}, each with its "
                      "source in the evidence.", [], "Verified", say=False)]  # fmt: skip
    notes += [PlanLine(c.text, [c.number], "Assumption", say=False) for c in assumed[:5]]
    notes += [PlanLine(g, [], "Missing", say=False) for g in v.gaps]
    if v.unverified:
        n = len(v.unverified)
        notes.append(PlanLine(f"{n} statement{'s' if n != 1 else ''} could not be checked and "
                              "are not used.", [], "Not used", say=False))  # fmt: skip

    content: dict[str, list[PlanLine]] = {
        "research": research,
        "objective": _line(v.objective, say=False),
        "open": _line(v.opener),
        "gatekeeper": _lines(v.gatekeeper),
        "talking": _lines(v.talking_points),
        "discovery": _lines(v.discovery_questions, "Question"),
        "value": _line(v.value_proposition),
        "products": products,
        "advantages": _lines(v.advantages),
        "script": script,
        "objections": objections,
        "qualify": _lines(v.qualification_questions, "Question"),
        "close": close,
        "follow_up": follow,
        "notes": notes,
    }
    return [
        PlanSection(n, key, title, purpose, content[key])
        for n, (key, title, purpose) in enumerate(SECTIONS, start=1)
        if content[key]
    ]


def plan_text(sections: list[PlanSection], company: str) -> str:
    """The plan as plain text, for copying and for Ask Culet's answers."""
    out = [f"{company}: call plan"]
    for s in sections:
        out.append(f"\n{s.n}. {s.title}")
        for line in s.lines:
            out.append(f"- {line.label}: {line.text}" if line.label else f"- {line.text}")
    return "\n".join(out)


def plan_dicts(sections: list[PlanSection]) -> list[dict[str, Any]]:
    """The plan as JSON, as stored in an Ask Culet message."""
    return [
        {"n": s.n, "key": s.key, "title": s.title, "purpose": s.purpose,
         "lines": [{"text": ln.text, "label": ln.label, "say": ln.say} for ln in s.lines]}
        for s in sections
    ]  # fmt: skip
