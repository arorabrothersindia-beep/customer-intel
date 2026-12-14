"""Find a company from the dashboard (D121): a name, a website, a social profile link or a
picture with the company's name leads straight to that company's details.

A match Culet is sure of opens at once. One it is not sure of, or several, is asked about. A
company not on file is added to the "Chat lookups" list and researched. Contact details read in
a picture only match companies on this server, as in Ask Culet (D111).
"""

import base64
import binascii
import datetime as dt
import json
import re
import uuid
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app import audit
from app.chat.lookup import REASONS, Details, Match, find_customers, read_details, route
from app.chat.screenshot import Reading
from app.chat.thread import ChatError, add_company, addable, start_if_needed
from app.intake.normalize import is_listing_host, normalize_website
from app.models import Customer, SocialAccount
from app.pii.crypto import PiiCipher, PiiDecryptError
from app.research.review import accept_given_website
from app.research.website import registrable
from app.social.discovery import compact_handle
from app.social.review import add_profile
from app.social.urls import ProfileRef, parse_profile, platform_name

SOCIAL_HOSTS = (
    "instagram.com", "instagr.am", "facebook.com", "fb.com", "fb.me", "youtube.com", "youtu.be",
    "linkedin.com", "x.com", "twitter.com", "tiktok.com", "threads.net", "pinterest.com",
)  # fmt: skip
SAME_PROFILE = "Same social profile"
SIMILAR_HANDLE = "Name like their profile's"
# What proves a company is the one asked for. A similar name, the same building or an email on
# their domain only suggests it, so the person is asked.
EXACT = {REASONS[k] for k in ("account", "email", "phone", "website", "address", "name")} | {
    SAME_PROFILE
}
MAX_AGE = dt.timedelta(hours=1)  # how long "Which company?" can be answered


class FindError(ValueError):
    """Something the person can fix, said in plain words."""


@dataclass(frozen=True, slots=True)
class Query:
    details: Details
    profile: ProfileRef | None = None
    from_image: bool = False
    sure: bool = True  # False: read from a picture Culet could not read well


@dataclass(frozen=True, slots=True)
class Found:
    """The company to open, or what to ask."""

    customer: Customer | None = None
    matches: tuple[Match, ...] = ()
    can_add: bool = False


# --- what was typed or read ---------------------------------------------------------------------


def _with_scheme(value: str) -> str:
    return value if re.match(r"^https?://", value, re.I) else f"https://{value}"


def _is_social(value: str) -> bool:
    if "." not in value or " " in value:
        return False
    try:
        host = (urlsplit(_with_scheme(value)).hostname or "").casefold()
    except ValueError:
        return False
    return any(host == s or host.endswith("." + s) for s in SOCIAL_HOSTS)


def read_profile(value: str) -> ProfileRef:
    """The business profile a link points at, or FindError saying what to paste instead."""
    ref = parse_profile(_with_scheme(value))
    if ref is None:
        raise FindError(
            "That isn't a link to a company's profile. Paste the profile's own address, "
            "like instagram.com/theirname, or type the company's name."
        )
    if ref.personal:
        raise FindError(
            "That's a person's profile, and Culet only researches companies. Paste the company's "
            "page or type its name."
        )
    return ref


def read_query(value: str) -> Query:
    """A typed line: a name, a website, a social profile link, or several of them together."""
    links: list[str] = []
    rest: list[str] = []
    for piece in re.split(r"([,;\n|\s]+)", value.strip()):
        (links if _is_social(piece) else rest).append(piece)
    profile = read_profile(links[0]) if links else None
    words = re.sub(r"\s+", " ", "".join(rest)).strip(" ,;|")
    details = route(Details(company=words or None))
    if details.company and re.fullmatch(r"@[\w.]+", details.company):
        details = replace(details, company=details.company[1:])
    if details.website and is_listing_host(normalize_website(details.website)[1]):
        raise FindError(
            "That's a directory or marketplace page. Paste the company's own website, or type "
            "its name."
        )
    problems = read_details(details)
    if problems.items:
        raise FindError(" ".join(problems.items))
    if details.empty and profile is None:
        raise FindError("Type a company name, website or social profile link, or add an image.")
    return Query(details, profile)


def from_reading(reading: Reading, typed: Query | None = None) -> Query:
    """What a picture shows, as a query. A profile is used only from a clearly read picture of
    one profile: a link elsewhere in a picture may be someone else's."""
    profile = typed.profile if typed else None
    if profile is None and reading.kind == "social_profile" and reading.confidence == "high":
        refs = [parse_profile(_with_scheme(s)) for s in reading.socials if _is_social(s)]
        known = [r for r in refs if r is not None and not r.personal]
        profile = known[0] if len(known) == 1 else None
    return Query(reading.details, profile, from_image=True, sure=reading.confidence != "low")


def label(query: Query) -> str:
    """What was asked for, as a person would say it."""
    d = query.details
    if d.company:
        return d.company
    if d.website:
        return normalize_website(d.website)[1] or d.website
    if query.profile:
        return f"{platform_name(query.profile.platform)} {query.profile.handle}"
    return "this company"


# --- matching -----------------------------------------------------------------------------------


def _by_profile(db: Session, ref: ProfileRef) -> list[Match]:
    """Companies this profile was accepted for or found on; then those named like its handle."""
    live = Customer.status != "merged"
    owners = db.scalars(
        select(Customer)
        .join(SocialAccount, SocialAccount.customer_id == Customer.id)
        .where(live, SocialAccount.platform == ref.platform, SocialAccount.handle == ref.handle,
               SocialAccount.status != "rejected")
    ).unique().all()  # fmt: skip
    if owners:
        return [Match(c, 100, [SAME_PROFILE]) for c in owners]
    name = handle_name(ref)
    wanted = compact_handle(name) if name else ""
    if len(wanted) < 4:
        return []
    rows = db.execute(select(Customer.id, Customer.company_key).where(live)).all()
    ids = [cid for cid, key in rows if key and compact_handle(key) == wanted]
    same = db.scalars(select(Customer).where(Customer.id.in_(ids))).all()
    return [Match(c, 70, [SIMILAR_HANDLE]) for c in same]


def matches(db: Session, cipher: PiiCipher, query: Query) -> list[Match]:
    found = {m.customer.id: m for m in find_customers(db, cipher, query.details)}
    for m in _by_profile(db, query.profile) if query.profile else []:
        known = found.setdefault(m.customer.id, m)
        if known is not m:
            known.reasons += [r for r in m.reasons if r not in known.reasons]
            known.score = max(known.score, m.score)
    return sorted(found.values(), key=lambda m: -m.score)


def _contradicts(match: Match, query: Query) -> bool:
    """The website asked for is not the one this company is known by: a namesake, maybe. Or
    only the account ID matches while a name was given: an ID can be misread by a letter."""
    asked = query.details
    if asked.account_id and asked.company and match.reasons == [REASONS["account"]]:
        return True
    if not query.details.website or REASONS["website"] in match.reasons:
        return False
    theirs = (
        match.customer.resolved_website
        if match.customer.website_status == "confirmed"
        else match.customer.website_url
    )
    host, asked = normalize_website(theirs)[1], normalize_website(query.details.website)[1]
    return bool(host and asked and registrable(host) != registrable(asked))


def find(db: Session, cipher: PiiCipher, query: Query) -> Found:
    """The one company this clearly is, or the choices to put to the person. Takes a lock held
    until the commit, so the same new company searched twice at once is added once."""
    db.execute(text("select pg_advisory_xact_lock(hashtext('company-find'))"))
    all_matches = matches(db, cipher, query)
    exact = [m for m in all_matches if EXACT & set(m.reasons)]
    can_add = addable(query.details) or named_profile(query)
    if len(exact) == 1 and query.sure and not _contradicts(exact[0], query):
        return Found(customer=exact[0].customer)
    return Found(matches=tuple(all_matches), can_add=can_add)


# --- a company not on file ----------------------------------------------------------------------


def handle_name(ref: ProfileRef) -> str | None:
    """A name to search with, from the profile's handle; None when it is only a number."""
    if ref.handle.startswith(("id:", "channel:")):
        return None
    name = re.sub(r"[._\-%]+", " ", ref.handle.split("/")[-1].lstrip("@")).strip()
    return name or None


def named_profile(query: Query) -> bool:
    return query.profile is not None and handle_name(query.profile) is not None


def _track(db: Session, query: Query, customer: Customer, *, new: bool, user_id: uuid.UUID,
           ip: str | None) -> None:  # fmt: skip
    fields = ("company", "account_id", "phone", "website", "email", "address")
    audit.record(
        db, tenant_id=customer.tenant_id, user_id=user_id, action="company.lookup",
        target=str(customer.id), ip=ip,
        details={"fields": [k for k in fields if getattr(query.details, k)]
                 + (["profile"] if query.profile else []),
                 "image": query.from_image, "new": new},
    )  # fmt: skip


def _given_website(db: Session, query: Query, customer: Customer, *, user_id: uuid.UUID,
                   ip: str | None) -> None:  # fmt: skip
    """The website on their contact screen, or typed with the name, is theirs (D143): research
    uses it and does not ask "Is this their website?"."""
    if query.details.website:
        accept_given_website(db, customer=customer, url=query.details.website,
                             from_image=query.from_image, user_id=user_id, ip=ip)  # fmt: skip


def open_existing(db: Session, query: Query, customer: Customer, *, user_id: uuid.UUID,
                  ip: str | None) -> Customer:  # fmt: skip
    """A company on file: researched now if it never was."""
    _track(db, query, customer, new=False, user_id=user_id, ip=ip)
    _given_website(db, query, customer, user_id=user_id, ip=ip)
    start_if_needed(db, customer, user_id=user_id, ip=ip)
    return customer


def add_new(db: Session, cipher: PiiCipher, query: Query, *, tenant_id: uuid.UUID,
            user_id: uuid.UUID, ip: str | None) -> Customer:  # fmt: skip
    """Add the company and start its research."""
    details, from_handle = query.details, False
    if not addable(details):
        name = handle_name(query.profile) if query.profile else None
        if name is None:
            raise FindError(
                "I need the company's name or website to research it. Type it and search again."
            )
        details, from_handle = replace(details, company=name), True
    try:
        customer = add_company(db, cipher, details, tenant_id=tenant_id, user_id=user_id, ip=ip)
    except ChatError as exc:
        raise FindError(str(exc)) from exc
    if query.profile is not None:
        account = add_profile(db, customer=customer, url=query.profile.url, user_id=user_id, ip=ip)
        # Research reads this profile first (D121): its link is their website, and its display
        # name a better name than the handle.
        account.match_signals = {"manual": True, "searched": True, "named_from_handle": from_handle}
    _track(db, query, customer, new=True, user_id=user_id, ip=ip)
    _given_website(db, query, customer, user_id=user_id, ip=ip)
    start_if_needed(db, customer, user_id=user_id, ip=ip)
    return customer


# --- "Which company?", carried by the page --------------------------------------------------------


def _context(tenant_id: uuid.UUID, user_id: uuid.UUID) -> bytes:
    return f"find\x1f{tenant_id}\x1f{user_id}".encode()


def seal(cipher: PiiCipher, query: Query, *, tenant_id: uuid.UUID, user_id: uuid.UUID) -> str:
    """The query, encrypted for this person, for the page to send back with the answer: what
    was read in a picture can hold a phone number, so it is neither stored nor shown."""
    body: dict[str, Any] = {
        "at": dt.datetime.now(dt.UTC).timestamp(), "details": asdict(query.details),
        "profile": query.profile.url if query.profile else None,
        "from_image": query.from_image,
    }  # fmt: skip
    sealed = cipher.encrypt(json.dumps(body), context=_context(tenant_id, user_id))
    return base64.urlsafe_b64encode(sealed).decode("ascii")


def unseal(cipher: PiiCipher, token: str, *, tenant_id: uuid.UUID, user_id: uuid.UUID) -> Query:
    gone = FindError("That search is no longer open. Search again.")
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        body = json.loads(cipher.decrypt(raw, context=_context(tenant_id, user_id)))
    except (PiiDecryptError, binascii.Error, ValueError) as exc:
        raise gone from exc
    if dt.datetime.now(dt.UTC).timestamp() - float(body["at"]) > MAX_AGE.total_seconds():
        raise gone
    profile = parse_profile(body["profile"]) if body["profile"] else None
    return Query(Details(**body["details"]), profile, from_image=bool(body["from_image"]))


# --- how a company's first research is going ------------------------------------------------------

Stage = Literal["none", "queued", "running", "review", "failed", "cancelled", "empty", "ready"]


def progress(db: Session, customer: Customer) -> dict[str, Any]:
    """For the report page of a company with no report yet: where its research stands."""
    from app.chat.thread import STAGES, stage_of
    from app.models import ImportBatch, Report, ResearchRun

    ready = db.scalar(select(func.count()).where(Report.customer_id == customer.id))
    run = db.scalar(
        select(ResearchRun).where(ResearchRun.customer_id == customer.id)
        .order_by(ResearchRun.created_at.desc()).limit(1)
    )  # fmt: skip
    state: Stage
    if ready:
        state = "ready"
    elif run is None:
        state = "none"
    elif run.status in ("done", "partial"):
        state = "empty"
    else:
        state = cast(Stage, run.status)
    stage = stage_of(run.step) if run is not None and state == "running" else None
    batch = db.get(ImportBatch, run.batch_id) if run is not None and state == "queued" else None
    paused = (
        batch.research_note or "Research is paused."
        if batch is not None and batch.research_status == "paused"
        else None
    )
    return {
        "state": state, "stage": stage, "at": STAGES.index(stage) if stage else 0,
        "stages": STAGES, "paused": paused, "waiting": state in ("queued", "running"),
        # Being researched now, also again after a report: the page shows it is updating.
        "busy": run is not None and run.status in ("queued", "running"),
    }  # fmt: skip
