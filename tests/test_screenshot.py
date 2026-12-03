"""Image search in Ask Culet (D111): a pasted screenshot is read, never stored, and becomes a
lookup whose contact details only match customers and are checked on the company's website."""

import base64
import io
import json
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.chat import screenshot as shots
from app.chat.lookup import Details
from app.chat.thread import check_details
from app.config import Settings, get_settings
from app.db.session import system_session
from app.llm.router import Completion, Router
from app.models import AuditLog, ChatMessage, ChatThread, LLMCall
from app.pii.crypto import PiiCipher
from app.research import prompts
from tests.factories import seed_tenant
from tests.test_assistant import EMAIL, PHONE
from tests.test_reports_e2e import (
    _client,  # pyright: ignore[reportPrivateUsage]
    _csrf,  # pyright: ignore[reportPrivateUsage]
    seed_customer_with_claims,
)


def _png(
    size: tuple[int, int] = (1200, 700), colour: tuple[int, int, int] = (240, 240, 240)
) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")
    return out.getvalue()


def _business(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"company_name": None, "website": None, "emails": [], "phones": [],
                            "country": None, "address": None, "socials": [], "other": [],
                            "confidence": "high"}  # fmt: skip
    return {**base, **kw}


def _router(model: Any) -> Callable[[Settings], Router]:
    def make(settings: Settings) -> Router:
        return Router(model, settings)

    return make


def _pages(pages: list[tuple[str, str]]) -> Callable[[Any, Any], list[tuple[str, str]]]:
    def stored(db: Any, customer: Any) -> list[tuple[str, str]]:
        return pages

    return stored


# --- preparing the picture ---------------------------------------------------------------------


def test_a_big_photo_is_shrunk_and_a_small_crop_enlarged() -> None:
    big = base64.b64decode(shots.prepare(_png((4000, 3000))))
    with Image.open(io.BytesIO(big)) as img:
        assert img.format == "JPEG"
        assert max(img.size) == shots.LONG_EDGE
    small = base64.b64decode(shots.prepare(_png((300, 120))))
    with Image.open(io.BytesIO(small)) as img:
        assert max(img.size) == shots.SMALL_EDGE  # small print stays readable


def test_a_phone_photo_is_turned_upright() -> None:
    img = Image.new("RGB", (800, 400), (200, 200, 200))
    exif = img.getexif()
    exif[0x0112] = 6  # stored sideways, as phones do
    out = io.BytesIO()
    img.save(out, "JPEG", exif=exif.tobytes())
    with Image.open(io.BytesIO(base64.b64decode(shots.prepare(out.getvalue())))) as upright:
        assert upright.height > upright.width


@pytest.mark.parametrize(
    ("data", "says"),
    [
        (b"", "empty"),
        (b"%PDF-1.7 not an image", "couldn't open"),
        (b"x" * (shots.MAX_BYTES + 1), "larger than 10 MB"),
    ],
    ids=["empty", "not-an-image", "too-big"],
)
def test_what_is_not_a_usable_image_is_refused_plainly(data: bytes, says: str) -> None:
    with pytest.raises(shots.ScreenshotError, match=says):
        shots.prepare(data)


def test_a_huge_image_is_refused_before_it_is_decoded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shots, "MAX_PIXELS", 1000)
    with pytest.raises(shots.ScreenshotError, match="too large"):
        shots.prepare(_png((100, 100)))


# --- what was read becomes a lookup ------------------------------------------------------------


def _out(*businesses: dict[str, Any], kind: str = "business_card") -> prompts.ScreenshotOut:
    return prompts.ScreenshotOut.model_validate({"kind": kind, "businesses": list(businesses)})


def test_the_most_prominent_business_is_looked_up_and_the_others_offered() -> None:
    out = _out(
        _business(company_name="  Acme   Jewels ", website="acme-jewels.test",
                  emails=["not an email", "sales@acme-jewels.test", "b@acme-jewels.test"],
                  phones=["12", "+1 (415) 555-2671", "+1 415 555 0000"], country="United States",
                  socials=["@acmejewels"], other=["Lab-grown bridal"]),
        _business(company_name="Bright Gems", website="brightgems.test"),
        _business(),  # nothing usable: dropped
    )  # fmt: skip
    r = shots.reading(out, Details(company="Acme Jewels Inc"))
    assert r.details.company == "Acme Jewels Inc"  # what was typed wins
    assert r.details.website == "acme-jewels.test"
    assert r.details.email == "sales@acme-jewels.test"
    assert r.details.phone == "+1 (415) 555-2671"
    assert (r.more_emails, r.more_phones) == (1, 1)
    assert r.also == [{"company": "Bright Gems", "website": "brightgems.test", "country": None}]
    shown = shots.card(r)
    assert shown["phone"] == "••• 2671"
    assert shown["email"] == "s•••@acme-jewels.test"
    assert "555" not in json.dumps(shown)  # the chat never stores the number itself


def test_contact_details_among_the_notes_are_never_kept() -> None:
    out = _out(_business(company_name="Acme", other=["Fax: 212-555-0143", "mail x@y.test",
                                                     "Site: https://acme-two.test/"]))  # fmt: skip
    r = shots.reading(out, Details())
    assert r.other == ["Fax: [number removed]", "mail [email removed]",
                       "Site: https://acme-two.test/"]  # fmt: skip


def test_an_image_with_no_business_details_says_so() -> None:
    with pytest.raises(shots.ScreenshotError, match="couldn't read a company name"):
        shots.reading(_out(_business(other=["A sunset"]), kind="other"), Details())


def test_a_social_link_is_not_taken_as_the_website() -> None:
    r = shots.reading(_out(_business(company_name="Acme", website="not a url at all")), Details())
    assert r.details.website is None


# --- end to end in the chat --------------------------------------------------------------------


class Reader:
    """Reads every screenshot as Acme's business card."""

    name = "fake"

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer
        self.requests: list[dict[str, Any]] = []

    def complete(self, **kw: Any) -> Completion:
        self.requests.append(kw)
        return Completion(json.dumps(self.answer), "end_turn", 1600, 120)


@pytest.mark.usefixtures("db_clean")
def test_a_pasted_screenshot_finds_the_customer_without_typing(
    cipher: PiiCipher, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    model = Reader(_out(_business(company_name="Acme Jewels", phones=[PHONE],
                                  emails=[EMAIL])).model_dump())  # fmt: skip
    monkeypatch.setattr(shots, "router_for", _router(model))
    client: TestClient = _client(seed.admin_email)
    response = client.post(
        "/assistant/lookup",
        data={"csrf_token": _csrf(client, "/dashboard")},
        files={"image": ("card.png", _png(), "image/png")},
    )
    assert response.status_code == 303, response.text[:400]
    thread_id = uuid.UUID(response.headers["location"].split("/")[2].split("#")[0])

    (request,) = model.requests
    image = request["content"][0]
    assert image["type"] == "image"
    assert image["source"]["media_type"] == "image/jpeg"
    with system_session() as db:
        thread = db.get(ChatThread, thread_id)
        assert thread is not None
        messages = list(db.scalars(select(ChatMessage).where(ChatMessage.thread_id == thread_id)
                                   .order_by(ChatMessage.created_at)))  # fmt: skip
        kinds = [m.kind for m in messages]
        assert kinds[:3] == ["lookup", "screenshot_read", "matches"]
        assert messages[0].body["screenshot"] is True
        assert messages[2].body["matches"][0]["id"] == str(customer_id)  # found by number/email
        stored = json.dumps([m.body for m in messages])
        assert PHONE not in stored  # masked in the chat
        assert EMAIL not in stored
        assert thread.details_enc is not None  # the numbers themselves only encrypted
        call = db.scalars(select(LLMCall).where(LLMCall.task == "screenshot")).one()
        assert call.customer_id is None
        audit = db.scalars(select(AuditLog).where(AuditLog.action == "chat.lookup")).one()
        assert audit.details["screenshot"] is True


@pytest.mark.usefixtures("db_clean")
def test_a_file_that_is_not_an_image_is_refused_and_nothing_is_started(
    cipher: PiiCipher, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = seed_tenant("A", "a@a.test")
    seed_customer_with_claims(seed, cipher)
    model = Reader({})
    monkeypatch.setattr(shots, "router_for", _router(model))
    client: TestClient = _client(seed.admin_email)
    response = client.post(
        "/assistant/lookup",
        data={"csrf_token": _csrf(client, "/dashboard")},
        files={"image": ("notes.txt", b"just text", "text/plain")},
    )
    assert response.status_code == 400
    assert "couldn&#39;t open that file as an image" in response.text
    assert model.requests == []  # nothing went to the model
    with system_session() as db:
        assert db.scalars(select(ChatThread)).first() is None


# --- the details checked against the research --------------------------------------------------


def test_details_are_checked_on_their_own_website(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.chat import thread as chat

    pages = [
        (
            "https://acme-jewels.test/contact",
            "Call us on +1 (415) 555-2671 or visit 1 Market St, San Francisco, CA 94105.",
        )
    ]
    monkeypatch.setattr(chat, "_site_pages", _pages(pages))
    customer: Any = SimpleNamespace(
        company_name="Acme Jewels", website_status="confirmed",
        resolved_website="https://acme-jewels.test",
    )  # fmt: skip
    rows = check_details(
        None,  # pyright: ignore[reportArgumentType]
        customer, company="ACME JEWELS", website="www.acme-jewels.test",
        phone="415 555 2671", email="owner@gmail.com", address="1 Market St, San Francisco 94105",
        masks=(shots.mask_phone, shots.mask_email),
    )  # fmt: skip
    verdicts = {r["label"]: (r["verdict"], r["url"]) for r in rows}
    assert verdicts["Company"][0] == "matched"
    assert verdicts["Website"] == ("confirmed", "https://acme-jewels.test")
    assert verdicts["Phone"] == ("confirmed", "https://acme-jewels.test/contact")
    assert verdicts["Address"][0] == "confirmed"
    assert verdicts["Email"][0] == "unconfirmed"  # a personal mail address
    assert all("555" not in str(r["value"]) for r in rows)


def test_a_different_site_is_reported_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.chat import thread as chat

    monkeypatch.setattr(chat, "_site_pages", _pages([]))
    customer: Any = SimpleNamespace(company_name="Acme", website_status="confirmed",
                                    resolved_website="https://acme.test")  # fmt: skip
    rows = check_details(
        None,  # pyright: ignore[reportArgumentType]
        customer, company=None, website="acme-old.test", phone=None, email=None, address=None,
        masks=(shots.mask_phone, shots.mask_email),
    )  # fmt: skip
    assert rows == [{"label": "Website", "value": "acme-old.test", "verdict": "different",
                     "note": "Research confirmed https://acme.test instead",
                     "url": "https://acme.test"}]  # fmt: skip


def test_the_screenshot_route_uses_a_reading_model() -> None:
    route = get_settings().llm_route("screenshot")
    assert route.model.startswith("claude-")
    assert route.fallback_model == "claude-sonnet-5-5"


@pytest.mark.usefixtures("db_clean")
def test_after_research_each_detail_is_checked_and_then_forgotten(
    cipher: PiiCipher, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_assistant import _researched  # pyright: ignore[reportPrivateUsage]

    seed = seed_tenant("A", "a@a.test")
    customer_id = _researched(seed, cipher)
    model = Reader(_out(_business(company_name="Acme Jewels", phones=[PHONE],
                                  emails=[EMAIL])).model_dump())  # fmt: skip
    monkeypatch.setattr(shots, "router_for", _router(model))
    client: TestClient = _client(seed.admin_email)
    response = client.post("/assistant/lookup", data={"csrf_token": _csrf(client, "/dashboard")},
                           files={"image": ("card.png", _png(), "image/png")})  # fmt: skip
    page = response.headers["location"].split("#")[0]
    with system_session() as db:  # chosen, not yet checked: the numbers are still kept
        thread = db.scalars(select(ChatThread)).one()
        assert thread.details_enc is not None
    form = {"csrf_token": _csrf(client, page), "choice": str(customer_id)}
    picked = client.post(f"{page}/pick", data=form)
    assert picked.status_code == 303
    client.get(page)  # the page builds the cards
    with system_session() as db:
        thread = db.scalars(select(ChatThread)).one()
        checked = db.scalars(select(ChatMessage).where(ChatMessage.kind == "details_checked")).one()
        labels = [r["label"] for r in checked.body["rows"]]
        assert labels[:1] == ["Company"]
        assert "Email" in labels
        assert "Phone" in labels
        assert PHONE not in json.dumps(checked.body)
        assert thread.details_enc is None  # checked, then forgotten
