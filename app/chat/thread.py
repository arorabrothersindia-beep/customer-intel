"""Ask Culet conversations (D91): what happens when someone looks up, picks, waits or asks.

Every step adds messages to the thread; the page shows them in order. Research and answers
run in the worker; this module only queues work and turns finished work into cards. Typed
phones and emails stay encrypted on the thread until a customer is chosen, then go.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.chat.lookup import Details, find_customers, phone_candidates, read_email
from app.intake.normalize import company_key, is_free_mail, normalize_country, normalize_website
from app.intake.quality import postcode_of
from app.intake.records import CanonicalField, MappedRow
from app.intake.service import add_one
from app.models import (
    ChatMessage,
    ChatThread,
    Customer,
    ImportBatch,
    Report,
    ResearchRun,
    Source,
)
from app.pii.crypto import PiiCipher, field_context
from app.reports.call_plan import build_plan, plan_dicts
from app.reports.view import build_view, latest_report
from app.research.queue import queue_customers
from app.research.review import ReviewError, resolve_website_review
from app.research.social_signals import SocialSignals
from app.research.website import registrable

CHAT_LIST = "Chat lookups"
STAGES = ("Finding the website", "Reading their pages", "Checking facts", "Writing the pitch",
          "Scoring")  # fmt: skip
_STEP_AT = {"website": 1, "crawl": 1, "social": 1, "collect": 2, "places": 2, "listings": 2,
            "analyze": 3, "report": 3,
            "priority": 4}  # fmt: skip
MAX_QUESTION = 1000

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w])\+?\d[\d\s().\-]{6,}\d")
PHONE_DIGITS = 9  # fewer is a date, a postcode or a price, not a phone number


class ChatError(ValueError):
    """Something the person can fix, said in plain words."""


_clock = threading.Lock()
_last = dt.datetime.min.replace(tzinfo=dt.UTC)


def _tick() -> dt.datetime:
    """A timestamp later than any this process gave before: messages written in one
    transaction keep the order they were said in (the database's now() would tie them)."""
    global _last
    with _clock:
        now = max(dt.datetime.now(dt.UTC), _last + dt.timedelta(microseconds=1))
        _last = now
        return now


def scrub_contacts(text: str) -> str:
    """Emails and phone numbers out of free text before it is stored or sent anywhere (D6)."""
    text = _EMAIL.sub("[email removed]", text)
    return _PHONE.sub(
        lambda m: "[number removed]" if len(re.sub(r"\D", "", m.group(0))) >= PHONE_DIGITS
        else m.group(0), text,
    )  # fmt: skip


def stage_of(step: str | None) -> str:
    return STAGES[_STEP_AT.get(step or "", 0)]


def _say(db: Session, thread: ChatThread, kind: str, body: dict[str, Any], *,
         role: str = "assistant", status: str = "done") -> ChatMessage:  # fmt: skip
    now = _tick()
    message = ChatMessage(
        tenant_id=thread.tenant_id, thread_id=thread.id, role=role, kind=kind, body=body,
        status=status, created_at=now,
    )  # fmt: skip
    db.add(message)
    thread.updated_at = now
    db.flush()
    return message


def _text(db: Session, thread: ChatThread, text: str, tone: str = "info") -> ChatMessage:
    return _say(db, thread, "text", {"text": text, "tone": tone})


# --- the typed contact details, kept encrypted until a customer is chosen --------------------


def _context(thread: ChatThread) -> bytes:
    return field_context(str(thread.tenant_id), str(thread.id), "chat_details")


def _keep_details(cipher: PiiCipher, thread: ChatThread, details: Details) -> None:
    if details.phone or details.email or details.address:
        payload = json.dumps(
            {"phone": details.phone, "email": details.email, "address": details.address}
        )
        thread.details_enc = cipher.encrypt(payload, context=_context(thread))


def _forget_details(db: Session, thread: ChatThread) -> None:
    """Drop the typed contact details once a customer is chosen. A lookup from a screenshot
    keeps them, encrypted, until research has checked them against the company's website
    (D111); the retention job still clears any left after a day."""
    shot = db.scalar(
        select(ChatMessage.id).where(ChatMessage.thread_id == thread.id,
                                     ChatMessage.kind == "screenshot_read").limit(1)
    )  # fmt: skip
    if shot is None:
        thread.details_enc = None


def _typed(cipher: PiiCipher, thread: ChatThread) -> dict[str, str | None]:
    if thread.details_enc is None:
        return {"phone": None, "email": None, "address": None}
    return json.loads(cipher.decrypt(thread.details_enc, context=_context(thread)))


# --- lookup -----------------------------------------------------------------------------------


def _title(details: Details) -> str:
    if details.company:
        return details.company.strip()[:200]
    host = normalize_website(details.website)[1] if details.website else None
    if host:
        return host
    return "Customer lookup"


def _place(c: Customer) -> str:
    from app.web.deps import place  # the app's one way to write a place; imported late (cycle)

    return place(c)


def _researched(db: Session, customer_id: uuid.UUID) -> bool:
    return (
        db.scalar(select(Report.id).where(Report.customer_id == customer_id).limit(1)) is not None
    )


def start(
    db: Session, cipher: PiiCipher, *, tenant_id: uuid.UUID, user_id: uuid.UUID,
    details: Details, ip: str | None, screenshot: dict[str, Any] | None = None,
) -> ChatThread:  # fmt: skip
    """A new conversation from what the person typed: matches to pick from, or straight into
    research when nothing matches."""
    if details.empty:
        raise ChatError("Enter at least one detail: company name, mobile, website or email.")
    thread = ChatThread(
        id=uuid.uuid4(), tenant_id=tenant_id, user_id=user_id, title=_title(details),
        state="matching",
    )  # fmt: skip
    db.add(thread)
    db.flush()
    _keep_details(cipher, thread, details)
    _say(db, thread, "lookup", {
        "company": details.company, "website": details.website, "city": None,
        "country": details.country, "mobile": bool(details.phone), "email": bool(details.email),
        "address": bool(details.address), "screenshot": screenshot is not None,
    }, role="user")  # fmt: skip
    if screenshot is not None:  # what was read in the image (D111), contact details masked
        _say(db, thread, "screenshot_read", screenshot)
    audit.record(db, tenant_id=tenant_id, user_id=user_id, action="chat.lookup",
                 target=str(thread.id), ip=ip,
                 details={"fields": [k for k in ("company", "phone", "website", "email",
                                                 "address")
                                     if getattr(details, k)],
                          "screenshot": screenshot is not None})  # fmt: skip
    matches = find_customers(db, cipher, details)
    if matches:
        _say(db, thread, "matches", {
            "matches": [
                {"id": str(m.customer.id), "name": m.customer.company_name or "(no name)",
                 "place": _place(m.customer), "website": m.customer.resolved_website,
                 "reasons": m.reasons, "fit": m.customer.priority_score,
                 "researched": _researched(db, m.customer.id)}
                for m in matches
            ],
            "can_add": addable(details),
        })  # fmt: skip
        return thread
    if not addable(details):
        thread.state = "needs_details"
        _text(db, thread, "I couldn't find this customer, and I need their company name or "
              "website to research them. Add one and look them up again.", "warning")  # fmt: skip
        return thread
    # Nothing on file: ask before spending on research (a typo should cost nothing).
    _say(db, thread, "matches", {"matches": [], "can_add": True})
    return thread


def addable(details: Details) -> bool:
    """Research needs a company name or a website (a business email's domain counts)."""
    if details.company and details.company.strip():
        return True
    if details.website and normalize_website(details.website)[1]:
        return True
    return bool(details.email and "@" in details.email)


def chat_list(db: Session, tenant_id: uuid.UUID, user_id: uuid.UUID) -> ImportBatch:
    """The tenant's one "Chat lookups" list, made the first time it is needed."""
    batch = db.scalar(
        select(ImportBatch).where(ImportBatch.is_chat.is_(True)).order_by(ImportBatch.created_at)
    )
    if batch is None:
        batch = ImportBatch(
            id=uuid.uuid4(), tenant_id=tenant_id, uploaded_by=user_id, file_name=CHAT_LIST,
            row_count=0, status="imported", is_chat=True, column_map={},
        )  # fmt: skip
        db.add(batch)
        db.flush()
    return batch


def add_company(
    db: Session, cipher: PiiCipher, details: Details, *, tenant_id: uuid.UUID,
    user_id: uuid.UUID, ip: str | None,
) -> Customer:  # fmt: skip
    """Add a company to the "Chat lookups" list, for Ask Culet and the dashboard search."""
    batch = chat_list(db, tenant_id, user_id)
    country = normalize_country(details.country) if details.country else None
    phone = details.phone
    if phone and not phone.strip().startswith(("+", "00")) and country is None:
        found = phone_candidates(db, phone, None)  # the country most of our customers are in
        phone = found[0] if found else phone
    values: dict[str, str] = {
        k: v.strip()
        for k, v in {"company_name": details.company, "website": details.website,
                     "email": details.email, "phone": phone, "country": details.country,
                     "address": details.address, "city": details.city,
                     "external_ref": details.account_id}.items()
        if v and v.strip()
    }  # fmt: skip
    row = MappedRow(row_number=batch.row_count + 1,
                    values=cast("dict[CanonicalField, str]", values))  # fmt: skip
    return add_one(db, cipher, batch=batch, row=row, user_id=user_id, ip=ip)


def pick(
    db: Session, cipher: PiiCipher, thread: ChatThread, choice: str, *,
    user_id: uuid.UUID, ip: str | None,
) -> None:  # fmt: skip
    """The person chose a match, or "new" for none of them."""
    if thread.customer_id is not None:
        raise ChatError("This chat already has a customer. Start a new lookup for another one.")
    if choice == "new":
        last = db.scalar(
            select(ChatMessage).where(ChatMessage.thread_id == thread.id,
                                      ChatMessage.kind == "lookup")
        )  # fmt: skip
        typed = _typed(cipher, thread)
        body = last.body if last else {}
        details = Details(company=body.get("company"), website=body.get("website"),
                          country=body.get("country"), phone=typed["phone"],
                          email=typed["email"], address=typed.get("address"))  # fmt: skip
        if not addable(details):
            raise ChatError("I need a company name or website to research a new customer.")
        _say(db, thread, "text", {"text": "None of these: research as new"}, role="user")
        customer = add_company(db, cipher, details, tenant_id=thread.tenant_id,
                               user_id=user_id, ip=ip)  # fmt: skip
        _forget_details(db, thread)  # now in the customer's own contact vault, or nowhere
    else:
        try:
            customer_id = uuid.UUID(choice)
        except ValueError as exc:
            raise ChatError("Pick one of the customers shown.") from exc
        found = db.get(Customer, customer_id)
        if found is None or found.status == "merged":
            raise ChatError("That customer is no longer on file.")
        customer = found
        _forget_details(db, thread)  # an existing customer keeps their own record
        _say(db, thread, "text", {"text": customer.company_name or "This one"}, role="user")
    _begin(db, thread, customer, user_id=user_id, ip=ip)


def pick_existing(db: Session, thread: ChatThread, customer: Customer, *, user_id: uuid.UUID,
                  ip: str | None) -> None:  # fmt: skip
    """A chat that starts with this customer chosen ("Ask about this customer")."""
    _say(db, thread, "text", {"text": f"Tell me about {customer.company_name or 'this customer'}"},
         role="user")  # fmt: skip
    _begin(db, thread, customer, user_id=user_id, ip=ip)


def start_if_needed(db: Session, customer: Customer, *, user_id: uuid.UUID, ip: str | None) -> bool:
    """Research a company that has no briefing and no research under way; True when it is being
    researched, or waits for a person to check its website."""
    if customer.suppressed or customer.status != "ready":
        return False
    if _researched(db, customer.id):
        return False
    latest = db.scalar(
        select(ResearchRun).where(ResearchRun.customer_id == customer.id)
        .order_by(ResearchRun.created_at.desc()).limit(1)
    )  # fmt: skip
    if latest is not None and latest.status in ("review", "queued", "running"):
        return True
    return queue_customers(db, customers=[customer], user_id=user_id, ip=ip) > 0


def _begin(db: Session, thread: ChatThread, customer: Customer, *, user_id: uuid.UUID,
           ip: str | None) -> None:  # fmt: skip
    thread.customer_id = customer.id
    thread.title = (customer.company_name or thread.title)[:200]
    if customer.suppressed:
        thread.state = "ready"
        _text(db, thread, "This customer asked not to be contacted (opt-out), so I won't "
              "research or pitch them.", "warning")  # fmt: skip
        return
    report = latest_report(db, customer.id)
    if report is not None:
        thread.state = "ready"
        _cards(db, thread, customer, report)
        return
    if customer.status != "ready":
        thread.state = "ready"
        _text(db, thread, "Their record needs fixing before research (a company name or "
              "website is missing). Open the customer to fix it.", "warning")  # fmt: skip
        return
    latest = db.scalar(
        select(ResearchRun).where(ResearchRun.customer_id == customer.id)
        .order_by(ResearchRun.created_at.desc()).limit(1)
    )  # fmt: skip
    if latest is not None and latest.status in ("review", "queued", "running"):
        # Research is already under way, or waiting for a person to check the website: follow
        # it rather than starting over (sync asks the website question if it is waiting).
        thread.state = "researching"
        _say(db, thread, "progress", {"name": customer.company_name})
        sync(db, thread)
        return
    queued = queue_customers(db, customers=[customer], user_id=user_id, ip=ip)
    busy = queued or db.scalar(
        select(ResearchRun.id).where(ResearchRun.customer_id == customer.id,
                                     ResearchRun.status.in_(("queued", "running"))).limit(1)
    )  # fmt: skip
    if not busy:
        thread.state = "ready"
        _text(db, thread, "I couldn't start research for this customer.", "error")
        return
    thread.state = "researching"
    _say(db, thread, "progress", {"name": customer.company_name})


# --- research progress into cards --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Live:
    """What the page shows under the progress message while research runs."""

    stage: str | None
    waiting: bool  # something is still being worked on: keep polling


def sync(db: Session, thread: ChatThread) -> Live:
    """Turn finished research into cards, once. Cheap to call on every poll."""
    pending = db.scalar(
        select(func.count()).where(ChatMessage.thread_id == thread.id,
                                   ChatMessage.status.in_(("pending", "working")))
    )  # fmt: skip
    if thread.state not in ("researching", "confirm_website") or thread.customer_id is None:
        return Live(None, bool(pending))
    customer = db.get(Customer, thread.customer_id)
    run = db.scalar(
        select(ResearchRun).where(ResearchRun.customer_id == thread.customer_id)
        .order_by(ResearchRun.created_at.desc()).limit(1)
    )  # fmt: skip
    if customer is None or run is None:
        return Live(None, bool(pending))
    if run.status in ("done", "partial"):
        report = latest_report(db, customer.id)
        thread.state = "ready"
        if report is not None:
            _cards(db, thread, customer, report)
        else:
            _text(db, thread, "Research finished but wrote no briefing.", "warning")
        return Live(None, bool(pending))
    if run.status == "review":
        if thread.state != "confirm_website":
            thread.state = "confirm_website"
            _say(db, thread, "website_confirm", {"url": customer.resolved_website,
                                                 "name": customer.company_name})  # fmt: skip
        return Live(None, bool(pending))
    if run.status == "failed":
        thread.state = "ready"
        thread.details_enc = None  # nothing left to check them against
        _say(db, thread, "error", {"text": "Research failed for this customer.", "retry": True})
        return Live(None, bool(pending))
    if run.status == "cancelled":
        thread.state = "ready"
        thread.details_enc = None
        _text(db, thread, "Research was stopped for this customer.", "warning")
        return Live(None, bool(pending))
    batch = db.get(ImportBatch, run.batch_id)
    if batch is not None and batch.research_status == "paused":
        last = db.scalar(
            select(ChatMessage).where(ChatMessage.thread_id == thread.id)
            .order_by(ChatMessage.created_at.desc()).limit(1)
        )  # fmt: skip
        if not (last and last.body.get("paused")):
            note = batch.research_note or "Research is paused."
            _say(db, thread, "text", {"text": f"{note} It carries on when research resumes.",
                                      "tone": "warning", "paused": True})  # fmt: skip
    return Live(stage_of(run.step) if run.status == "running" else "Waiting its turn", True)


_LABELS = {"budget": "Budget", "mid": "Mid-range", "luxury": "Luxury"}


def _cards(db: Session, thread: ChatThread, customer: Customer, report: Report) -> None:
    """The business card and the pitch, as of this report."""
    from app.web.routes_reports import trade_card  # web helper; imported late to avoid a cycle

    view = build_view(db, customer, report)
    trade = trade_card(db, customer, report.run_id, social=True)
    signals = cast(SocialSignals | None, trade["social"])
    posting = (
        f"Posting: {signals.activity_label}, {signals.posts_90_days} posts in 90 days"
        if signals and signals.activity_label
        else None
    )
    parts = sorted(((customer.priority_parts or {}).get("parts") or []),
                   key=lambda p: -int(p.get("points", 0)))  # fmt: skip
    with_us = (f"Last ordered {customer.last_sale_on:%d %b %Y}" if customer.last_sale_on
               else "No order yet" if customer.segment else "Not in your records")  # fmt: skip
    checked = _checked_details(db, thread, customer)
    if checked:
        _say(db, thread, "details_checked", {"rows": checked})
    _say(db, thread, "profile", {
        "name": customer.company_name, "place": _place(customer), "website": trade["site"],
        "segment": customer.segment, "with_us": with_us, "trade": trade["labels"],
        "stores": trade["stores"], "price": _LABELS.get(str(trade["price_tier"])),
        "kinds": trade["kinds"],
        "potential": (view.assessment or {}).get("potential"),
        "priority": (view.assessment or {}).get("priority"),
        "interest": [f"{i.label} {i.level_label.lower()}" for i in
                     (signals.interest if signals else []) if i.level != "none"],
        "posting": posting,
        "openings": [o["title"] for o in cast(list[dict[str, Any]], trade["openings"])],
        "social": [{"platform": a.platform, "url": a.url} for a in view.accounts],
        "fit": customer.priority_score,
        "fit_parts": [{"reason": str(p.get("reason", "")), "points": int(p.get("points", 0))}
                      for p in parts],
        "summary": view.summary.text if view.summary else None,
        "report_url": f"/customers/{customer.id}/report",
    })  # fmt: skip
    if not (view.opener or view.talking_points):
        gaps = [g for g in view.gaps if g][:3]
        _text(db, thread, "There's no pitch for them yet. " + (" ".join(gaps) if gaps else
              "The research found too few checked facts."), "warning")  # fmt: skip
        return
    script: list[dict[str, str]] = []
    for i, p in enumerate(view.call_script):
        last = i == len(view.call_script) - 1
        label = ("Greeting" if i == 0 else "Close" if last
                 else "Question" if p.text.rstrip().endswith("?") else "Say")  # fmt: skip
        script.append({"label": label, "text": p.text})
    _say(db, thread, "pitch", {
        "opener": view.opener.text if view.opener else None,
        "personal_points": [p.text for p in view.personal_points],
        "talking_points": [p.text for p in view.talking_points],
        "call_script": script,
        "objections": [{"objection": o.get("objection"), "response": o.get("response")}
                       for o in view.objections],
        "plan": plan_dicts(build_plan(view)),  # the whole calling framework (D101)
        "report_url": f"/customers/{customer.id}/report",
    })  # fmt: skip
    _text(db, thread, "Ask me anything about them, or how to pitch: for example \"What do "
          "they sell most?\" or \"Make the opener shorter\".")  # fmt: skip


# --- what a screenshot said, checked against the research (D111) ------------------------------


def _checked_details(db: Session, thread: ChatThread, customer: Customer) -> list[dict[str, Any]]:
    """For a lookup from a screenshot: each detail read in it, and whether research confirmed
    it on the company's own website. Phones, emails and addresses are compared with the
    stored pages on this server only; they never went to search."""
    read = db.scalar(
        select(ChatMessage).where(ChatMessage.thread_id == thread.id,
                                  ChatMessage.kind == "screenshot_read").limit(1)
    )  # fmt: skip
    if read is None:
        return []
    from app.chat.screenshot import mask_email, mask_phone  # imported late: a cycle otherwise
    from app.config import get_settings
    from app.pii.crypto import cipher_for

    typed = _typed(cipher_for(get_settings()), thread)
    thread.details_enc = None  # checked: the numbers are not kept any longer
    return check_details(db, customer, company=read.body.get("company"),
                         website=read.body.get("website"), phone=typed.get("phone"),
                         email=typed.get("email"), address=typed.get("address"),
                         masks=(mask_phone, mask_email))  # fmt: skip


def check_details(
    db: Session, customer: Customer, *, company: str | None, website: str | None,
    phone: str | None, email: str | None, address: str | None, masks: tuple[Any, Any],
) -> list[dict[str, Any]]:  # fmt: skip
    """Rows of (detail, shown value, verdict, source link) for the chat card."""
    mask_phone, mask_email = masks
    site = customer.resolved_website if customer.website_status == "confirmed" else None
    site_host = registrable(normalize_website(site)[1] or "") if site else None
    pages = _site_pages(db, customer) if site else []
    rows: list[dict[str, Any]] = []
    if company:
        same = customer.company_name and company_key(company) == company_key(customer.company_name)
        rows.append({"label": "Company", "value": company,
                     "verdict": "matched" if same else "researched",
                     "note": None if same else f"Researched as {customer.company_name}",
                     "url": site})  # fmt: skip
    if website:
        host = registrable(normalize_website(website)[1] or "")
        if site_host and host == site_host:
            rows.append({"label": "Website", "value": website, "verdict": "confirmed",
                         "note": "Confirmed as their website", "url": site})  # fmt: skip
        elif site:
            rows.append({"label": "Website", "value": website, "verdict": "different",
                         "note": f"Research confirmed {site} instead", "url": site})  # fmt: skip
        else:
            rows.append({"label": "Website", "value": website, "verdict": "unconfirmed",
                         "note": "Not confirmed yet", "url": None})  # fmt: skip
    if email:
        text, domain = read_email(email)
        url = _found_on(pages, (text or "").casefold(), lambda t: t.casefold())
        if url:
            verdict, note = "confirmed", "Found on their website"
        elif domain and site_host and registrable(domain) == site_host:
            verdict, note, url = "confirmed", "On their website's domain", site
        elif domain and is_free_mail(domain):
            verdict, note = "unconfirmed", "A personal mail address, not tied to a website"
        else:
            verdict, note = "unconfirmed", "Not found on their website"
        rows.append({"label": "Email", "value": mask_email(email), "verdict": verdict,
                     "note": note, "url": url})  # fmt: skip
    if phone:
        digits = re.sub(r"\D", "", phone)[-9:]
        url = _found_on(pages, digits, lambda t: " ".join(
            re.sub(r"\D", "", m.group(0)) for m in _NUMBER.finditer(t)))  # fmt: skip
        rows.append({"label": "Phone", "value": mask_phone(phone),
                     "verdict": "confirmed" if url else "unconfirmed",
                     "note": "Found on their website" if url else "Not found on their website",
                     "url": url})  # fmt: skip
    if address:
        code = postcode_of(address)
        url = _found_on(pages, code.casefold(), lambda t: t.casefold()) if code else None
        rows.append({"label": "Address", "value": "Read from the image",
                     "verdict": "confirmed" if url else "unconfirmed",
                     "note": "Its postcode is on their website" if url
                     else "Not found on their website", "url": url})  # fmt: skip
    return rows


_NUMBER = re.compile(r"\+?\d[\d\s().\-/]{6,}\d")


def _site_pages(db: Session, customer: Customer) -> list[tuple[str, str]]:
    """(address, text) of the stored pages of their confirmed website."""
    from app.research.pipeline import WEBSITE_ADAPTER  # imported late: the pipeline is large

    rows = db.execute(
        select(Source.final_url, Source.text)
        .where(Source.customer_id == customer.id, Source.adapter == WEBSITE_ADAPTER,
               Source.http_status < 400, Source.text.is_not(None))
        .order_by(Source.fetched_at.desc()).limit(30)
    ).all()  # fmt: skip
    return [(url, text) for url, text in rows if text]


def _found_on(pages: list[tuple[str, str]], needle: str, view: Callable[[str], str]) -> str | None:
    """The first page whose text (as `view` sees it) contains `needle`."""
    if len(needle) < 5:
        return None
    for url, text in pages:
        if needle in view(text):
            return url
    return None


# --- the website question, answered in the chat ---------------------------------------------------


def answer_website(
    db: Session, thread: ChatThread, *, action: str, url: str | None, user_id: uuid.UUID,
    ip: str | None,
) -> None:  # fmt: skip
    if thread.state != "confirm_website" or thread.customer_id is None:
        raise ChatError("There's no website question waiting in this chat.")
    customer = db.get(Customer, thread.customer_id)
    if customer is None:
        raise ChatError("That customer is no longer on file.")
    choices: dict[str, Literal["confirm", "reject", "set_url"]] = {
        "yes": "confirm", "no": "reject", "url": "set_url"}  # fmt: skip
    choice = choices.get(action)
    if choice is None:
        raise ChatError("Answer with Yes, No, or the right website.")
    try:
        resolve_website_review(db, customer=customer, action=choice, url=url, user_id=user_id,
                               ip=ip)  # fmt: skip
    except ReviewError as exc:
        raise ChatError(str(exc)) from exc
    said = {"yes": "Yes, that's their website", "no": "No, that's not their website",
            "url": f"Their website is {customer.resolved_website}"}[action]  # fmt: skip
    _say(db, thread, "text", {"text": said}, role="user")
    thread.state = "researching"
    _say(db, thread, "progress", {"name": customer.company_name})


def retry(db: Session, thread: ChatThread, *, user_id: uuid.UUID, ip: str | None) -> None:
    customer = db.get(Customer, thread.customer_id) if thread.customer_id else None
    if customer is None:
        raise ChatError("That customer is no longer on file.")
    _say(db, thread, "text", {"text": "Try again"}, role="user")
    _begin(db, thread, customer, user_id=user_id, ip=ip)


# --- questions -----------------------------------------------------------------------------------


def ask(db: Session, thread: ChatThread, question: str) -> None:
    """Queue a question for the worker. The answer appears when it is written."""
    text = scrub_contacts(" ".join(question.split()))[:MAX_QUESTION]
    if not text:
        raise ChatError("Type a question first.")
    if thread.customer_id is None:
        raise ChatError("Pick or look up a customer first, then ask about them.")
    busy = db.scalar(
        select(func.count()).where(ChatMessage.thread_id == thread.id,
                                   ChatMessage.status.in_(("pending", "working")))
    )  # fmt: skip
    if busy:
        raise ChatError("I'm still answering your last question.")
    _say(db, thread, "text", {"text": text}, role="user")
    _say(db, thread, "answer", {"question": text}, status="pending")


VERDICTS = ("helpful", "wrong")


def rate(db: Session, thread: ChatThread, message_id: uuid.UUID, verdict: str) -> ChatMessage:
    """Helpful or not right, on one answer: the Research quality page counts them (D92)."""
    message = db.get(ChatMessage, message_id)
    if message is None or message.thread_id != thread.id or message.kind != "answer":
        raise ChatError("That answer is no longer here.")
    if verdict not in VERDICTS:
        raise ChatError("Choose Helpful or Not right.")
    message.body = {**message.body, "feedback": verdict}
    return message


def messages(db: Session, thread: ChatThread, after: uuid.UUID | None = None) -> list[ChatMessage]:
    """The thread's messages in order; with `after`, only the newer ones."""
    query = select(ChatMessage).where(ChatMessage.thread_id == thread.id)
    if after is not None:
        anchor = db.get(ChatMessage, after)
        if anchor is not None and anchor.thread_id == thread.id:
            query = query.where(
                (ChatMessage.created_at > anchor.created_at)
                | ((ChatMessage.created_at == anchor.created_at) & (ChatMessage.id != anchor.id))
            )
    return list(db.scalars(query.order_by(ChatMessage.created_at, ChatMessage.id)))
