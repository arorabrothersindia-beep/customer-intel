"""Ask Culet (D91): find a customer from any detail, research them, chat about the pitch."""

import datetime as dt
import json
import re
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.admin.deletion import erase, request_deletion
from app.admin.retention import run_retention
from app.chat import thread as chat
from app.chat.answer import drain_answers
from app.chat.lookup import Details, find_customers
from app.config import get_settings
from app.db.session import system_session, tenant_session
from app.llm.router import Completion, Router
from app.models import (
    ChatMessage,
    ChatThread,
    Customer,
    CustomerPii,
    ImportBatch,
    LLMCall,
    ResearchRun,
)
from app.pii.crypto import PiiCipher
from tests.factories import Seed, add_user, seed_tenant
from tests.test_reports_e2e import (
    PitchModel,
    _client,  # pyright: ignore[reportPrivateUsage]
    _csrf,  # pyright: ignore[reportPrivateUsage]
    run_pipeline,
    save_profile_via_ui,
    seed_customer_with_claims,
)

pytestmark = pytest.mark.usefixtures("db_clean")

EMAIL = "owner.secret@acme-jewels.test"
PHONE = "+14155552671"


class ChatModel:
    """Answers chat questions like a sloppy model: one backed fact, one fact citing the wrong
    fact, one piece of general advice, one sensitive line. Writes pitches like PitchModel."""

    name = "fake"

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.pitch = PitchModel()

    def complete(self, **kw: Any) -> Completion:
        self.requests.append(kw)
        if not kw["system"].startswith("You help a salesperson"):
            return self.pitch.complete(**kw)
        text = " ".join(c.get("text", "") for c in kw["content"] if c["type"] == "text")
        rings = re.search(r"^(C\d+) \[verified\] \(product\)[^\n]*engagement rings", text, re.M)
        bridal = re.search(r"^(C\d+) \[verified\] \(product\)[^\n]*bridal", text, re.M)
        assert rings
        assert bridal
        data: dict[str, Any] = {
            "parts": [
                {"text": "They design lab-grown diamond engagement rings.", "source": "facts",
                 "refs": [rings.group(1)]},
                {"text": "They run a chain of forty watch stores.", "source": "facts",
                 "refs": [bridal.group(1)]},
                {"text": "Jewellers often ask for certificates, so have yours ready.",
                 "source": "general", "refs": []},
                {"text": "The owner is Muslim, so avoid Fridays.", "source": "general",
                 "refs": []},
            ],
            "pitch_lines": ["Your engagement rings would suit our certified solitaires.",
                            "We give a lifetime warranty on every stone."],
        }  # fmt: skip
        return Completion(json.dumps(data), "end_turn", 1200, 150)


def _post(client: TestClient, path: str, page: str, **form: str) -> Any:
    return client.post(path, data={"csrf_token": _csrf(client, page), **form})


def _lookup(client: TestClient, **form: str) -> uuid.UUID:
    response = _post(client, "/assistant/lookup", "/assistant", **form)
    assert response.status_code == 303, response.text[:500]
    return uuid.UUID(response.headers["location"].split("/")[2].split("#")[0])


def _thread(thread_id: uuid.UUID) -> tuple[ChatThread, list[ChatMessage]]:
    with system_session() as db:
        thread = db.get(ChatThread, thread_id)
        assert thread is not None
        messages = list(
            db.scalars(
                select(ChatMessage)
                .where(ChatMessage.thread_id == thread_id)
                .order_by(ChatMessage.created_at)
            )
        )
        db.expunge_all()
        return thread, messages


def _researched(seed: Seed, cipher: PiiCipher) -> uuid.UUID:
    customer_id = seed_customer_with_claims(seed, cipher)
    assert save_profile_via_ui(_client(seed.admin_email)) == 303
    run_pipeline(PitchModel())
    return customer_id


def test_any_detail_finds_the_customer_and_other_tenants_never_match(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    other = seed_tenant("B", "b@b.test")

    def found(tenant: uuid.UUID, **details: str) -> list[tuple[uuid.UUID, list[str]]]:
        with tenant_session(tenant) as db:
            return [
                (m.customer.id, m.reasons) for m in find_customers(db, cipher, Details(**details))
            ]

    assert found(seed.tenant_id, email=EMAIL.upper()) == [(customer_id, ["Same email"])]
    # No "+" and no country: tried with the countries this tenant's customers are in.
    assert found(seed.tenant_id, phone="(415) 555-2671") == [(customer_id, ["Same mobile number"])]
    assert found(seed.tenant_id, website="www.acme-jewels.test/shop") == [
        (customer_id, ["Same website"])
    ]
    assert found(seed.tenant_id, email="sales@acme-jewels.test")[0][1] == [
        "Email on their website's domain"
    ]
    assert found(seed.tenant_id, company="Acme Jewels Inc")[0][0] == customer_id
    assert found(seed.tenant_id, company="Acme Jewls")[0][1] == ["Similar company name"]
    assert found(seed.tenant_id, company="Acme")[0][0] == customer_id  # part of the name
    assert found(seed.tenant_id, company="Jewels") == []  # a generic word alone matches no one
    both = found(seed.tenant_id, email=EMAIL, website="acme-jewels.test")
    assert both[0][1] == ["Same email", "Same website"]
    assert found(seed.tenant_id, company="Bellmont Bridal") == []
    assert found(other.tenant_id, email=EMAIL) == []  # tenancy holds


def test_customers_search_finds_an_exact_email_or_mobile(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    seed_customer_with_claims(seed, cipher)
    client = _client(seed.admin_email)
    assert "Acme Jewels" in client.get("/customers", params={"q": EMAIL}).text
    assert "Acme Jewels" in client.get("/customers", params={"q": PHONE}).text
    assert "Acme Jewels" not in client.get("/customers", params={"q": "owner.secret"}).text


def test_picking_a_researched_customer_shows_their_business_and_pitch_at_once(
    cipher: PiiCipher,
) -> None:
    seed = seed_tenant("A", "a@a.test")
    _researched(seed, cipher)
    client = _client(seed.admin_email)
    thread_id = _lookup(client, email=EMAIL, phone=PHONE)
    thread, messages = _thread(thread_id)
    assert [m.kind for m in messages] == ["lookup", "matches"]
    assert thread.state == "matching"
    assert thread.details_enc is not None
    # Typed contact details are kept only encrypted, never in a message.
    stored = json.dumps([m.body for m in messages])
    assert EMAIL not in stored
    assert PHONE not in stored
    assert "2671" not in stored
    assert EMAIL.encode() not in thread.details_enc

    choice = messages[1].body["matches"][0]["id"]
    page = f"/assistant/{thread_id}"
    assert _post(client, f"{page}/pick", page, choice=choice).status_code == 303
    thread, messages = _thread(thread_id)
    kinds = [m.kind for m in messages]
    assert thread.state == "ready"
    assert thread.details_enc is None
    assert "profile" in kinds
    assert "pitch" in kinds
    pitch = next(m for m in messages if m.kind == "pitch").body
    assert pitch["talking_points"]
    assert pitch["talking_points"]
    html = client.get(page).text
    assert "Your cold-call pitch" in html
    assert "data-copy-line=" in html
    # The script's view of the same thread: nothing new after the last message.
    updates = client.get(f"{page}/updates", params={"after": str(messages[-1].id)}).json()
    assert updates["messages"] == []
    assert updates["state"] == "ready"
    assert updates["waiting"] is False


def test_a_new_customer_joins_chat_lookups_and_is_researched_even_by_a_rep(
    cipher: PiiCipher,
) -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    rep = _client("rep@a.test")
    thread_id = _lookup(
        rep, company="Brand New Gems", website="brandnewgems.com",
        email="info@brandnewgems.com", phone="+14155550123", country="US",
    )  # fmt: skip
    thread, messages = _thread(thread_id)
    assert thread.state == "matching"  # nothing on file: it asks before spending
    assert messages[-1].body == {"matches": [], "can_add": True}
    assert thread.customer_id is None
    page = f"/assistant/{thread_id}"
    assert _post(rep, f"{page}/pick", page, choice="new").status_code == 303
    thread, messages = _thread(thread_id)
    assert thread.state == "researching"
    assert thread.customer_id is not None
    assert [m.kind for m in messages][-1] == "progress"
    with system_session() as db:
        customer = db.get(Customer, thread.customer_id)
        assert customer is not None
        assert customer.company_name == "Brand New Gems"
        batch = db.get(ImportBatch, customer.batch_id)
        assert batch is not None
        assert batch.is_chat
        assert batch.file_name == "Chat lookups"
        assert batch.research_status == "running"
        pii = db.get(CustomerPii, customer.id)
        assert pii is not None
        assert pii.email_bidx == cipher.blind_index("email", "info@brandnewgems.com")
        assert pii.phone_bidx == cipher.blind_index("phone", "+14155550123")
        run = db.scalar(select(ResearchRun).where(ResearchRun.customer_id == customer.id))
        assert run is not None
        assert run.status == "queued"
        assert customer.business_domain == "brandnewgems.com"

    # Looking them up again finds them: no duplicate customer.
    _again, messages = _thread(_lookup(rep, email="INFO@brandnewgems.com"))
    assert messages[-1].kind == "matches"
    assert messages[-1].body["matches"][0]["id"] == str(thread.customer_id)
    with system_session() as db:
        assert len(db.scalars(select(Customer)).all()) == 1


def test_a_mobile_number_alone_asks_for_a_name_and_saves_nothing() -> None:
    seed = seed_tenant("A", "a@a.test")
    client = _client(seed.admin_email)
    thread, messages = _thread(_lookup(client, phone="+14155550199"))
    assert thread.state == "needs_details"
    assert thread.customer_id is None
    assert "company name or website" in messages[-1].body["text"]
    with system_session() as db:
        assert db.scalars(select(Customer)).first() is None
    bad = _post(client, "/assistant/lookup", "/assistant", email="not-an-email")
    assert bad.status_code == 400
    assert "email address" in bad.text


def test_the_website_question_is_answered_in_the_chat(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.website_status = "review"
        run = db.scalar(select(ResearchRun).where(ResearchRun.customer_id == customer_id))
        assert run is not None
        run.status, run.step = "review", "website"
        db.commit()
    client = _client(seed.admin_email)
    thread_id = _lookup(client, website="acme-jewels.test")
    page = f"/assistant/{thread_id}"
    _, messages = _thread(thread_id)
    _post(client, f"{page}/pick", page, choice=messages[-1].body["matches"][0]["id"])
    # On the next look the run is waiting in Review: the chat asks.
    client.get(page)
    thread, messages = _thread(thread_id)
    assert thread.state == "confirm_website"
    assert messages[-1].kind == "website_confirm"
    assert messages[-1].body["url"] == "https://acme-jewels.test"
    response = _post(client, f"{page}/website", page, action="yes")
    assert response.status_code == 303
    thread, messages = _thread(thread_id)
    assert thread.state == "researching"
    assert messages[-1].kind == "progress"
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        assert customer.website_status == "confirmed"
        run = db.scalar(select(ResearchRun).where(ResearchRun.customer_id == customer_id))
        assert run is not None
        assert run.status == "queued"


def test_answers_cite_checked_facts_or_say_they_are_general(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = _researched(seed, cipher)
    client = _client(seed.admin_email)
    created = _post(
        client, f"/assistant/customer/{customer_id}", f"/customers/{customer_id}/report"
    )
    thread_id = uuid.UUID(created.headers["location"].split("/")[2].split("#")[0])
    page = f"/assistant/{thread_id}"
    question = f"What do they sell? My notes say {EMAIL} and {PHONE}."
    assert _post(client, f"{page}/ask", page, question=question).status_code == 303
    _, messages = _thread(thread_id)
    asked = [m for m in messages if m.kind == "text" and m.role == "user"][-1]
    assert EMAIL not in asked.body["text"]
    assert "[email removed]" in asked.body["text"]
    assert "[number removed]" in asked.body["text"]
    assert messages[-1].kind == "answer"
    assert messages[-1].status == "pending"
    # One question at a time.
    busy = _post(client, f"{page}/ask", page, question="And their prices?")
    assert busy.status_code == 400
    assert "still answering" in busy.text

    model = ChatModel()
    settings = get_settings()
    assert drain_answers(Router(model, settings), settings) == 1  # pyright: ignore[reportArgumentType]
    _, messages = _thread(thread_id)
    answer = messages[-1]
    assert answer.status == "done", answer.body
    parts = answer.body["parts"]
    assert parts[0]["source"] == "facts"
    assert parts[0]["refs"]
    # A figure the cited fact does not hold ("forty") is dropped, not passed off as general
    # knowledge (D92).
    assert not any("forty" in p["text"] for p in parts)
    assert answer.body["dropped"]["number not in the facts"] == 1
    assert parts[1] == {"text": "Jewellers often ask for certificates, so have yours ready.",
                        "source": "general", "refs": []}  # fmt: skip
    assert not any("Muslim" in p["text"] for p in parts)
    assert answer.body["pitch_lines"] == [
        "Your engagement rings would suit our certified solitaires."
    ]
    assert answer.body["sources"][parts[0]["refs"][0]].startswith("Designs lab-grown")
    sent = json.dumps(model.requests, default=str)
    assert EMAIL not in sent
    assert PHONE not in sent
    assert "Owner Secretname" not in sent
    with system_session() as db:
        call = db.scalar(select(LLMCall).where(LLMCall.task == "chat"))
        assert call is not None
        assert call.customer_id == customer_id
        assert call.run_id is None
    html = client.get(page).text
    assert "General knowledge, not checked for this customer" in html


def test_a_chat_stops_answering_at_its_spending_limit(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = _researched(seed, cipher)
    with system_session() as db:
        thread = ChatThread(tenant_id=seed.tenant_id, user_id=seed.admin_id,
                            customer_id=customer_id, title="Acme", state="ready")  # fmt: skip
        db.add(thread)
        db.flush()
        chat.ask(db, thread, "What do they sell?")
        thread_id = thread.id
        db.commit()
    settings = get_settings().model_copy(update={"chat_cap_inr": Decimal("0.0001")})
    drain_answers(Router(ChatModel(), settings), settings)  # pyright: ignore[reportArgumentType]
    _, messages = _thread(thread_id)
    assert messages[-1].status == "failed"
    assert "spending limit" in messages[-1].body["error"]


def test_chats_are_private_erased_with_the_customer_and_unfinished_details_expire(
    cipher: PiiCipher,
) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = _researched(seed, cipher)
    add_user(seed, "lead@a.test", "lead")
    owner = _client(seed.admin_email)
    thread_id = _lookup(owner, email=EMAIL)
    assert _client("lead@a.test").get(f"/assistant/{thread_id}").status_code == 404
    unfinished = _lookup(owner, company="Acme Jewels", phone="+14155550111")  # left at the matches

    with system_session() as db:  # a day later, the unfinished lookup's details are gone
        stale = db.get(ChatThread, unfinished)
        assert stale is not None
        assert stale.details_enc is not None
        stale.created_at = dt.datetime.now(dt.UTC) - dt.timedelta(days=2)
        db.commit()
    run_retention()
    with system_session() as db:
        stale = db.get(ChatThread, unfinished)
        assert stale is not None
        assert stale.details_enc is None

    page = f"/assistant/{thread_id}"
    _, messages = _thread(thread_id)
    _post(owner, f"{page}/pick", page, choice=messages[-1].body["matches"][0]["id"])
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        request = request_deletion(db, customer=customer, reason="asked", suppress=False,
                                   user_id=seed.admin_id, ip=None)  # fmt: skip
        counts = erase(db, cipher, request=request, user_id=seed.admin_id, ip=None)
        db.commit()
        assert counts["chats"] == 1
        assert db.get(ChatThread, thread_id) is None
        assert not db.scalars(select(ChatMessage).where(ChatMessage.thread_id == thread_id)).all()


def test_scrubbing_takes_out_emails_and_numbers_but_keeps_sizes() -> None:
    text = chat.scrub_contacts("Call +1 (415) 555-2671 or mail a.b@shop.co.uk about 1.5 ct stones")
    assert text == "Call [number removed] or mail [email removed] about 1.5 ct stones"


def test_asked_for_something_to_say_the_answer_is_lines_to_use_not_general_knowledge() -> None:
    from app.chat.answer import AnswerPart, ChatAnswer, validate

    line = "Hello, it's Sam from LGD USA. How do you source lab-grown diamonds today?"
    out = ChatAnswer(parts=[AnswerPart(text=line, source="general")])
    shown = validate(out, {}, "Acme", set(), question="Make the opener shorter")
    assert shown["parts"] == []
    assert shown["pitch_lines"] == [line]
    # A question, not a writing request: the same text stays general knowledge.
    asked = validate(out, {}, "Acme", set(), question="What do they sell most?")
    assert asked["parts"][0]["source"] == "general"
    assert asked["pitch_lines"] == []


def test_an_empty_answer_is_a_failure_you_can_ask_again(cipher: PiiCipher) -> None:
    from app.chat.answer import ChatAnswer

    seed = seed_tenant("A", "a@a.test")
    customer_id = _researched(seed, cipher)
    with system_session() as db:
        thread = ChatThread(tenant_id=seed.tenant_id, user_id=seed.admin_id,
                            customer_id=customer_id, title="Acme", state="ready")  # fmt: skip
        db.add(thread)
        db.flush()
        chat.ask(db, thread, "What do they sell most?")
        thread_id = thread.id
        db.commit()

    class Empty(ChatModel):
        def complete(self, **kw: Any) -> Completion:
            if kw["system"].startswith("You help a salesperson"):
                return Completion(ChatAnswer(parts=[]).model_dump_json(), "end_turn", 900, 10)
            return super().complete(**kw)

    settings = get_settings()
    drain_answers(Router(Empty(), settings), settings)  # pyright: ignore[reportArgumentType]
    _, messages = _thread(thread_id)
    assert messages[-1].status == "failed"
    assert "Ask again" in messages[-1].body["error"]
    html = _client(seed.admin_email).get(f"/assistant/{thread_id}").text
    assert "General knowledge" not in html.split('id="m-' + str(messages[-1].id))[1]
    assert 'name="question" value="What do they sell most?"' in html


def test_an_address_finds_the_customer_at_that_street_number_and_is_kept_for_someone_new(
    cipher: PiiCipher,
) -> None:
    from app.intake.records import CleanRecord
    from app.pii.vault import build_pii_row, read_address

    seed = seed_tenant("A", "a@a.test")
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="f.csv",
                            row_count=2, status="imported")  # fmt: skip
        db.add(batch)
        db.flush()
        ids: list[uuid.UUID] = []
        for row, (name, address) in enumerate(
            [("Gem Tower Co", "580 5th Ave, Suite 1201, New York, NY 10036"),
             ("Next Door Gems", "576 5th Ave, New York, NY 10036")], start=2):  # fmt: skip
            customer = Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=row,
                                kind="company", company_name=name, country="US",
                                quality_score=80, status="ready")  # fmt: skip
            db.add(customer)
            db.flush()
            db.add(build_pii_row(cipher, tenant_id=seed.tenant_id, customer_id=customer.id,
                                 record=CleanRecord(row, "company", address=address),
                                 source="test"))  # fmt: skip
            ids.append(customer.id)
        db.commit()

    def found(**details: str) -> list[tuple[uuid.UUID, list[str]]]:
        with tenant_session(seed.tenant_id) as db:
            return [
                (m.customer.id, m.reasons) for m in find_customers(db, cipher, Details(**details))
            ]

    # Same postcode and street number: only that building, not its neighbour on 10036.
    assert found(address="580 Fifth Avenue, NYC, NY 10036", country="US") == [
        (ids[0], ["Same building"])  # same number and postcode, written differently
    ]
    assert found(address="580 5th Ave, Suite 1201, New York, NY 10036", country="US") == [
        (ids[0], ["Same address"])  # word for word
    ]
    assert found(address="590 5th Ave, New York, NY 10036", country="US") == []

    client = _client(seed.admin_email)
    thread_id = _lookup(
        client, company="Brand New Gems", address="12 Hatton Garden, London EC1N 8AN"
    )
    thread, messages = _thread(thread_id)
    assert messages[0].body["address"] is True
    assert "Hatton" not in json.dumps([m.body for m in messages])  # never in a message
    page = f"/assistant/{thread_id}"
    _post(client, f"{page}/pick", page, choice="new")
    thread, _ = _thread(thread_id)
    with system_session() as db:
        pii = db.get(CustomerPii, thread.customer_id)
        assert pii is not None
        assert read_address(cipher, pii) == "12 Hatton Garden, London EC1N 8AN"


def test_chat_forms_post_to_their_own_address() -> None:
    """The website check's forms carry a field named "action", so form.action returns that
    field, not the URL, and the post fails with 405. Scripts read getAttribute("action")."""
    from pathlib import Path

    for script in Path("app/static").glob("*.js"):
        text = script.read_text(encoding="utf-8")
        assert not re.search(r"\bform\.action\b(?!\s*=)", text), script.name
    chat_page = Path("app/templates/_chat_message.html").read_text(encoding="utf-8")
    assert 'name="action"' in chat_page  # the reason for the rule above still exists
