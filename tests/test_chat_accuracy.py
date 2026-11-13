"""Ask Culet accuracy and reliability (D92): misplaced details, name variants, answer checks,
briefing-matched source numbers, the worker notice and answer ratings."""

import datetime as dt
import re
import uuid
from typing import Any

import pytest

from app.chat import thread as chat
from app.chat.answer import AnswerPart, ChatAnswer, drain_answers, is_writing, numbers_backed
from app.chat.answer import validate as validate_answer
from app.chat.lookup import Details, find_customers, route
from app.config import get_settings
from app.db.session import system_session, tenant_session
from app.llm.router import Router
from app.models import ChatThread, Customer, ImportBatch, WorkerHeartbeat
from app.ops import quality
from app.pii.crypto import PiiCipher
from app.reports.generate import promises_unoffered
from app.research.website import registrable
from tests.factories import seed_tenant
from tests.test_assistant import (
    ChatModel,
    _post,  # pyright: ignore[reportPrivateUsage]
    _researched,  # pyright: ignore[reportPrivateUsage]
    _thread,  # pyright: ignore[reportPrivateUsage]
)
from tests.test_reports_e2e import _client  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("db_clean")


# --- Lookup -------------------------------------------------------------------------------


def test_a_pasted_line_in_company_name_goes_to_the_right_boxes() -> None:
    routed = route(Details(company="Acme Jewels, acme-jewels.test; owner@acme-jewels.test | "
                                   "+1 415 555 2671"))  # fmt: skip
    assert routed.company == "Acme Jewels"
    assert routed.website == "acme-jewels.test"
    assert routed.email == "owner@acme-jewels.test"
    assert routed.phone == "+1 415 555 2671"
    # Initials with dots are a name, not a website.
    assert route(Details(company="A.S.I.R. Diamonds")).company == "A.S.I.R. Diamonds"
    # An email in the Website box moves to Email; a box already filled is never overwritten.
    assert route(Details(website="owner@acme.com")).email == "owner@acme.com"
    kept = route(Details(company="sales@other.com", email="owner@acme.com"))
    assert kept.email == "owner@acme.com"
    assert kept.company == "sales@other.com"


def test_subdomains_share_the_registrable_domain() -> None:
    assert registrable("shop.acme-jewels.co.uk") == "acme-jewels.co.uk"
    assert registrable("www.acme.com") == "acme.com"


def _customers(tenant_id: uuid.UUID, admin_id: uuid.UUID, names: list[str]) -> list[uuid.UUID]:
    with system_session() as db:
        batch = ImportBatch(tenant_id=tenant_id, uploaded_by=admin_id, file_name="f.csv",
                            row_count=len(names), status="imported")  # fmt: skip
        db.add(batch)
        db.flush()
        ids: list[uuid.UUID] = []
        for row, name in enumerate(names, start=2):
            customer = Customer(tenant_id=tenant_id, batch_id=batch.id, source_row=row,
                                kind="company", company_name=name,
                                company_key=name.lower().split(" dba ")[0], country="US",
                                quality_score=80, status="ready")  # fmt: skip
            db.add(customer)
            db.flush()
            ids.append(customer.id)
        db.commit()
        return ids


def test_trading_names_typos_and_ampersands_find_the_customer(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    dba, amp, other = _customers(
        seed.tenant_id, seed.admin_id,
        ["Shree Ganesh Jewellers Pvt Ltd Dba Ganesh Gems", "Rose & Thorn Diamonds",
         "Bellmont Bridal Studio"],
    )  # fmt: skip

    def top(**details: str) -> uuid.UUID | None:
        with tenant_session(seed.tenant_id) as db:
            found = find_customers(db, cipher, Details(**details))
            return found[0].customer.id if found else None

    assert top(company="Ganesh Gems") == dba  # the trading name after "Dba"
    assert top(company="Shree Ganesh Jewellers") == dba  # the legal name
    assert top(company="Shree Ganesh Jewelers") == dba  # one letter off
    assert top(company="Rose and Thorn Diamonds") == amp
    assert top(company="Bellmont Bridal") == other
    assert top(company="Totally Unrelated Traders") is None


# --- Answer checks ------------------------------------------------------------------------


def test_numbers_must_come_from_the_facts_written_as_digits_or_words() -> None:
    facts = ["They have 12 stores across Texas.", "Founded in 1998."]
    assert numbers_backed("They run 12 stores and opened in 1998.", facts)
    assert numbers_backed("They run twelve stores.", facts)
    assert not numbers_backed("They run 40 stores.", facts)
    assert not numbers_backed("They run forty stores.", facts)
    assert numbers_backed("They sell bridal rings.", facts)  # no number to check


def test_writing_requests_are_told_apart_from_questions() -> None:
    for asked in ("Make the opener shorter", "Write a short follow-up email",
                  "Can you give me a voicemail script?", "Draft a LinkedIn message"):  # fmt: skip
        assert is_writing(asked), asked
    for asked in ("What do they sell most?", "Who are their competitors?",
                  "Is their email on the website?"):  # fmt: skip
        assert not is_writing(asked), asked


def test_discounts_and_free_returns_are_unoffered_terms() -> None:
    for line in ("We can give you 10% off the first order.", "We offer free returns.",
                 "We'll price match any supplier.", "Ask about our rebate scheme."):  # fmt: skip
        assert promises_unoffered(line, ""), line
    assert not promises_unoffered("We offer free returns.", "Free returns within 30 days.")


def test_invented_past_calls_numbers_and_dates_in_answers() -> None:
    out = ChatAnswer(
        parts=[
            AnswerPart(text="As we discussed, they want bridal stock.", source="general"),
            AnswerPart(text="Call them before 12/03/2026, their stock-take.", source="general"),
            AnswerPart(text="Their buyer is on +1 415 555 2671.", source="general"),
        ],
        pitch_lines=["Following up on our call last week about solitaires."],
    )
    shown = validate_answer(out, {}, "Acme", set(), question="What should I know?")
    texts = [p["text"] for p in shown["parts"]]
    assert texts[0] == "Call them before 12/03/2026, their stock-take."  # a date is kept
    assert texts[1] == "Their buyer is on [number removed]."
    assert shown["pitch_lines"] == []
    assert shown["dropped"] == {"invented past conversation": 2}
    # After a real call, the rep can say so.
    after = validate_answer(out, {}, "Acme", set(),
                            question="Write a follow-up after our call yesterday")  # fmt: skip
    assert after["pitch_lines"] == ["Following up on our call last week about solitaires."]


# --- The chat as a whole ------------------------------------------------------------------


def _chat_with_answer(cipher: PiiCipher) -> tuple[Any, uuid.UUID, uuid.UUID]:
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
    return seed, customer_id, thread_id


def test_sources_are_numbered_as_on_the_briefing_and_the_model_is_recorded(
    cipher: PiiCipher,
) -> None:
    seed, customer_id, thread_id = _chat_with_answer(cipher)
    settings = get_settings()
    assert drain_answers(Router(ChatModel(), settings), settings) == 1  # pyright: ignore[reportArgumentType]
    _, messages = _thread(thread_id)
    answer = messages[-1]
    assert answer.status == "done"
    assert answer.body["model"]
    briefing = _client(seed.admin_email).get(f"/customers/{customer_id}/report").text
    for ref, text in answer.body["sources"].items():
        number = ref.removeprefix("C")
        item = briefing.split(f'id="c{number}"', 1)[1].split("</li>", 1)[0]
        assert text[:30] in re.sub(r"\s+", " ", item), (ref, text)


def test_the_page_says_when_the_worker_is_not_running(cipher: PiiCipher) -> None:
    seed, _, thread_id = _chat_with_answer(cipher)
    client = _client(seed.admin_email)
    page = f"/assistant/{thread_id}"
    headers = {"X-Requested-With": "fetch"}
    assert client.get(f"{page}/updates", headers=headers).json()["worker_down"] is True
    html = client.get(page).text
    notice = html.split("data-worker-notice", 1)[1][:20]
    assert "hidden" not in notice
    now = dt.datetime.now(dt.UTC)
    with system_session() as db:
        db.add(WorkerHeartbeat(worker_id="w1", started_at=now, last_beat_at=now, threads=1))
        db.commit()
    assert client.get(f"{page}/updates", headers=headers).json()["worker_down"] is False


def test_reps_rate_answers_and_the_quality_page_counts_them(cipher: PiiCipher) -> None:
    seed, _, thread_id = _chat_with_answer(cipher)
    settings = get_settings()
    drain_answers(Router(ChatModel(), settings), settings)  # pyright: ignore[reportArgumentType]
    _, messages = _thread(thread_id)
    answer = messages[-1]
    client = _client(seed.admin_email)
    page = f"/assistant/{thread_id}"
    done = _post(client, f"{page}/feedback", page, message=str(answer.id), verdict="wrong")
    assert done.status_code == 303
    _, messages = _thread(thread_id)
    assert messages[-1].body["feedback"] == "wrong"
    # Only answers in your own chat can be rated, and only Helpful or Not right.
    bad = _post(client, f"{page}/feedback", page, message=str(answer.id), verdict="great")
    assert bad.status_code == 400
    question = next(m for m in messages if m.kind == "text" and m.role == "user")
    assert _post(client, f"{page}/feedback", page, message=str(question.id),
                 verdict="helpful").status_code == 400  # fmt: skip

    with tenant_session(seed.tenant_id) as db:
        stats = quality.report(db, days=30).chat
    assert stats.answers == 1
    assert stats.failed == 0
    assert stats.wrong == 1
    assert stats.fact_parts >= 1
    assert stats.general_parts >= 1
    assert sum(stats.by_model.values()) == 1
    assert stats.dropped.get("sensitive") == 1
    html = client.get("/admin/quality").text
    assert "Ask Culet answers" in html
    assert "Sentences backed by verified facts" in html


def _verified(text: str, field: str = "product") -> Any:
    from app.models import Claim

    return Claim(text=text, status="verified", field=field, basis="text")


def test_lines_to_say_pass_the_same_backing_as_facts() -> None:
    """Audit H3: "Lines you can use" carry no citations, so an invented detail about the
    customer or an invented figure must not reach the rep as something to say on the call."""
    claims = {
        "C1": _verified("Sells bridal rings and engagement settings."),
        "C2": _verified("Opened a second showroom in Dallas in 2026."),
    }
    offer = "IGI-certified lab-grown diamonds, 0.5 to 3 ct, two-day shipping."
    out = ChatAnswer(
        parts=[],
        pitch_lines=[
            "Congrats on opening your 4th Dallas store last month!",  # invented figure
            "I saw you just launched a watch line.",  # invented detail about them
            "Congrats on the new Dallas showroom.",  # backed by C2
            "We ship IGI-certified stones from 0.5 to 3 ct in two days.",  # the product profile
            "How do you source lab-grown diamonds for your bridal line today?",  # a question
        ],
    )
    shown = validate_answer(out, claims, "Acme Jewels", set(), offer, "Write an opener")
    assert shown["pitch_lines"] == [
        "Congrats on the new Dallas showroom.",
        "We ship IGI-certified stones from 0.5 to 3 ct in two days.",
        "How do you source lab-grown diamonds for your bridal line today?",
    ]
    assert shown["dropped"]["number in a line not in the facts"] == 1
    assert shown["dropped"]["line about them not in the facts"] == 1


def test_a_fact_that_failed_its_check_is_never_turned_into_a_line() -> None:
    claims = {"C1": _verified("Sells bridal rings.")}
    out = ChatAnswer(
        parts=[
            AnswerPart(text="They just opened a watch boutique.", source="facts", refs=["C1"]),
            AnswerPart(text="Ask which certificates their buyers trust.", source="general"),
        ]
    )
    shown = validate_answer(out, claims, "Acme Jewels", set(), "", "Write a short opener")
    assert shown["pitch_lines"] == ["Ask which certificates their buyers trust."]
    assert shown["parts"] == []


@pytest.mark.usefixtures("db_clean")
def test_a_question_that_waited_in_line_is_claimed_once() -> None:
    """Audit M4: staleness counts from when a worker claimed the answer, not from when it was
    asked, so a question that waited ten minutes is not answered (and paid for) twice."""
    from app.chat.answer import STALE_WORK, claim_next_answer
    from app.models import ChatMessage
    from tests.factories import seed_tenant

    seed = seed_tenant("A", "a@a.test")
    long_ago = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=20)
    with system_session() as db:
        thread = ChatThread(tenant_id=seed.tenant_id, user_id=seed.admin_id, title="Acme",
                            state="ready")  # fmt: skip
        db.add(thread)
        db.flush()
        db.add(ChatMessage(tenant_id=seed.tenant_id, thread_id=thread.id, role="assistant",
                           kind="answer", status="pending", created_at=long_ago))  # fmt: skip
        db.commit()

    first = claim_next_answer()
    assert first is not None
    assert claim_next_answer() is None  # just claimed: not stale, however old the question
    with system_session() as db:
        message = db.get(ChatMessage, first)
        assert message is not None
        message.claimed_at = dt.datetime.now(dt.UTC) - STALE_WORK - dt.timedelta(minutes=1)
        db.commit()
    assert claim_next_answer() == first  # a crashed worker's claim is taken over
