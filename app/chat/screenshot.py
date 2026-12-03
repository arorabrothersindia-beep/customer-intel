"""Image search in Ask Culet (D111): look a customer up from a pasted or uploaded screenshot.

The picture is checked, straightened, resized and read by the model in memory, then dropped:
it is never stored. Claude copies out the business details it shows (company, website,
emails, phones, country, address, social links). Those become an ordinary lookup: phone
numbers, emails and addresses only match customers on this server and are checked against
the company's own website pages; they never go to web search, as with typed details (Finn,
25 Nov). Research then runs on the company name and website, as for any new customer.
"""

import base64
import io
import re
import threading
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.orm import Session

from app.chat.answer import ledger
from app.chat.lookup import Details, read_details, read_email
from app.config import Settings
from app.intake.normalize import normalize_country, normalize_website
from app.llm.router import (
    Budget,
    BudgetExhaustedError,
    CustomerCapError,
    LLMUnavailableError,
    Router,
)
from app.models import Tenant
from app.research import prompts
from app.research.budget import month_left

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000  # a larger image is refused before it is decoded
FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP"}
LONG_EDGE = 1568  # the model reads up to about this; larger only costs more
SMALL_EDGE = 900  # a small crop is enlarged so small print stays readable
MAX_SCREENSHOT_INR = Decimal(2)  # most one screenshot may cost to read

SAFE_KINDS = {
    "business_card": "a business card", "letterhead": "a letterhead", "invoice": "an invoice",
    "website": "a web page", "social_profile": "a social media profile",
    "social_post": "a social media post", "chat": "a chat", "email": "an email",
    "listing": "a directory listing", "shop_sign": "a shop sign",
    "contact_screen": "a contact screen", "other": "an image",
}  # fmt: skip


class ScreenshotError(ValueError):
    """Shown to the person as it is."""


@dataclass(slots=True)
class Reading:
    """What the model read, cleaned: the lookup it becomes, and what the card shows."""

    kind: str
    details: Details  # the most prominent business, plus anything the person typed
    confidence: str
    socials: list[str] = field(default_factory=list[str])
    other: list[str] = field(default_factory=list[str])
    more_phones: int = 0  # numbers beyond the first, only counted
    more_emails: int = 0
    also: list[dict[str, str | None]] = field(default_factory=list[dict[str, str | None]])


def prepare(data: bytes) -> str:
    """The image as base64 JPEG the model can read well, or ScreenshotError."""
    if not data:
        raise ScreenshotError("That file is empty. Paste or attach a screenshot.")
    if len(data) > MAX_BYTES:
        raise ScreenshotError("That image is larger than 10 MB. Crop it or take a smaller one.")
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format not in FORMATS:
                raise ScreenshotError("Use a PNG, JPG, WEBP, GIF or BMP image.")
            if img.width * img.height > MAX_PIXELS:
                raise ScreenshotError("That image is too large to read. Crop it first.")
            img.seek(0)  # the first frame of an animated GIF
            picture = ImageOps.exif_transpose(img).convert("RGB")  # phone photos come rotated
    except ScreenshotError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ScreenshotError("I couldn't open that file as an image.") from exc
    longest = max(picture.size)
    if longest > LONG_EDGE:
        picture.thumbnail((LONG_EDGE, LONG_EDGE), Image.Resampling.LANCZOS)
    elif longest < SMALL_EDGE:
        scale = SMALL_EDGE / longest
        size: tuple[int, int] = (round(picture.width * scale), round(picture.height * scale))
        picture = picture.resize(size, Image.Resampling.LANCZOS)  # pyright: ignore[reportUnknownMemberType]
    # A dim or washed-out photo of a card reads better stretched to full contrast; a clean
    # screenshot is left as it is (its darkest and lightest pixels are already black and white).
    picture = ImageOps.autocontrast(picture, cutoff=1)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=90)
    return base64.b64encode(out.getvalue()).decode("ascii")


def read(
    db: Session, router: Router | None, settings: Settings, *, tenant_id: uuid.UUID,
    image: str, typed: Details,
) -> Reading:  # fmt: skip
    """Ask the model what the screenshot shows; ScreenshotError when it cannot be used."""
    if router is None or not router.available("screenshot"):
        raise ScreenshotError("Reading screenshots needs the language model, which isn't set up.")
    tenant = db.get(Tenant, tenant_id)
    budget = Budget(MAX_SCREENSHOT_INR, month_left(db, tenant) if tenant else None)
    try:
        out = router.run(
            "screenshot",
            system=prompts.SCREENSHOT_SYSTEM,
            content=[
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": image},
                },
                {"type": "text", "text": "Read the business details in this image."},
            ],
            output=prompts.ScreenshotOut,
            prompt_version=prompts.SCREENSHOT_VERSION,
            budget=budget,
            sink=ledger(tenant_id, None),
        )
    except BudgetExhaustedError as exc:
        raise ScreenshotError("This month's research budget is used up.") from exc
    except LLMUnavailableError as exc:
        raise ScreenshotError(_why_unread(router, str(exc))) from exc
    except CustomerCapError as exc:
        # The larger backup model costs more than one image may: reached only after the first
        # model failed, so say why that one failed (D133), not that the picture was bad.
        failed = [c.error or c.status for c in budget.calls if c.status != "ok"]
        if failed:
            raise ScreenshotError(_why_unread(router, failed[-1])) from exc
        raise ScreenshotError("I couldn't read that image. Try a sharper screenshot.") from exc
    return reading(out, typed)


def _why_unread(router: Router, error: str) -> str:
    """Why no model answered, so a service that is down is never blamed on the picture (D123)."""
    down = router.paused("anthropic") or ""
    if "auth" in f"{down} {error}".casefold():
        return (
            "Images can't be read right now: the AI service no longer accepts Culet's key. A "
            "sales admin has to put in a new one. Until then, type the company's name."
        )
    # Only an answer that came back unusable is about the picture; anything else (no connection,
    # a time-out, an overloaded service) is the service's, as on 3 Dec at 02:38 (D133).
    answered = re.search(r"(?:invalid|refused)", error) is not None
    if down or not answered:
        return (
            "Images can't be read right now: the AI service isn't answering. Try again in a "
            "few minutes, or type the company's name."
        )
    return "I couldn't read that image. Try a sharper screenshot."


def reading(out: prompts.ScreenshotOut, typed: Details) -> Reading:
    """The model's answer as a lookup: the first business that has anything usable, with what
    the person typed taking precedence; the others offered as their own lookups."""
    from app.chat.thread import scrub_contacts  # imported late: a cycle otherwise

    usable = [b for b in out.businesses if _details(b).company or _details(b).website or
              _details(b).email or _details(b).phone]  # fmt: skip
    if not usable:
        raise ScreenshotError(
            "I couldn't read a company name, website, email or phone number in that image. "
            "Try a sharper or closer screenshot, or type what you can see."
        )
    first, rest = usable[0], usable[1:] if out.kind != "contact_screen" else []
    found = _details(first)
    details = Details(
        company=typed.company or found.company, phone=typed.phone or found.phone,
        website=typed.website or found.website, email=typed.email or found.email,
        country=typed.country or found.country, address=typed.address or found.address,
        city=typed.city or found.city, account_id=typed.account_id or found.account_id,
    )  # fmt: skip
    return Reading(
        kind=out.kind, details=details, confidence=first.confidence,
        socials=[c for c in (_clean(s, 200) for s in first.socials) if c][:6],
        # A fax number or address among the notes is a contact detail too: never kept (D123).
        other=[c for c in (_clean(scrub_contacts(s), 160) for s in first.other) if c][:5],
        more_phones=max(0, len(_phones(first)) - 1),
        more_emails=max(0, len(_emails(first)) - 1),
        also=[{"company": d.company, "website": d.website, "country": d.country}
              for d in (_details(b) for b in rest[:4]) if d.company or d.website],
    )  # fmt: skip


_SPACE = re.compile(r"\s+")


def _clean(value: str | None, limit: int) -> str | None:
    text = _SPACE.sub(" ", value or "").strip(" ,;|")
    return text[:limit] or None


def _phones(b: prompts.BusinessRead) -> list[str]:
    return [p for p in (_clean(x, 40) for x in b.phones)
            if p and len(re.sub(r"\D", "", p)) >= 7]  # fmt: skip


def _emails(b: prompts.BusinessRead) -> list[str]:
    return [e for e in (_clean(x, 320) for x in b.emails) if e and read_email(e)[0]]


def _details(b: prompts.BusinessRead) -> Details:
    """One business's details, each kept only if it reads as what it claims to be."""
    website = _clean(b.website, 2048)
    if website and normalize_website(website)[1] is None:
        website = None
    country = _clean(b.country, 60)
    if country and normalize_country(country) is None:
        country = None
    phones, emails = _phones(b), _emails(b)
    details = Details(
        company=_clean(b.company_name, 300), phone=phones[0] if phones else None,
        website=website, email=emails[0] if emails else None, country=country,
        address=_clean(b.address, 500), city=_clean(b.city, 120),
        account_id=_clean(b.account_id, 60),
    )  # fmt: skip
    return (
        details
        if not read_details(details).items
        else Details(
            company=details.company,
            phone=details.phone,
            address=details.address,
            city=details.city,
            account_id=details.account_id,
        )
    )


def mask_phone(phone: str | None) -> str | None:
    """Shown in the chat without storing the number: the last four digits only."""
    digits = re.sub(r"\D", "", phone or "")
    return f"••• {digits[-4:]}" if len(digits) >= 7 else None


def mask_email(email: str | None) -> str | None:
    """The first letter and the domain: enough to recognise, not to reuse."""
    text, domain = read_email(email)
    if not text or not domain:
        return None
    return f"{text[0]}•••@{domain}"


def card(r: Reading) -> dict[str, Any]:
    """What the chat shows about the reading. Contact details are masked: the chat stores
    this body, and the numbers themselves are kept only encrypted, for matching."""
    d = r.details
    return {
        "kind": SAFE_KINDS.get(r.kind, "an image"), "confidence": r.confidence,
        "company": d.company, "website": d.website, "country": d.country,
        "phone": mask_phone(d.phone), "email": mask_email(d.email),
        "address": bool(d.address), "more_phones": r.more_phones, "more_emails": r.more_emails,
        "socials": r.socials, "other": r.other, "also": r.also,
    }  # fmt: skip


# --- the model client for the web app -----------------------------------------------------------

_router_lock = threading.Lock()
_routers: dict[int, Router | None] = {}


def router_for(settings: Settings) -> Router | None:
    """One model client per settings object, made on first use (the web app makes none
    otherwise: research and chat answers run in the worker)."""
    with _router_lock:
        if id(settings) not in _routers:
            from app.worker import make_router  # imported late: the worker module is large

            _routers[id(settings)] = make_router(settings)
        return _routers[id(settings)]
