"""What is new and attractive about a company (D125): only what their own posts, reviews and pages
say, nothing personal, nothing from a page that is no longer theirs, and never a reason for the
research itself to fail."""

import datetime as dt
import json
import re
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session
from app.llm.router import Completion
from app.models import Customer, LLMCall, ResearchRun, SocialAccount, SocialPost
from app.pii.crypto import PiiCipher
from app.research import highlights as hl
from app.research.analyze import Doc
from tests.factories import seed_tenant
from tests.test_analyze_e2e import PAGE, FakeModel
from tests.test_analyze_e2e import _run as run  # pyright: ignore[reportPrivateUsage]
from tests.test_analyze_e2e import _seed as seed_sources  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("db_clean")

TODAY = dt.date(2026, 12, 2)
CAPTION = "Our biggest sale is open: 15% off studs. Family-owned on Fifth Avenue since 1980."


def post(text: str = CAPTION, days: int = 5) -> Doc:
    at = dt.datetime(2026, 12, 2, 12, tzinfo=dt.UTC) - dt.timedelta(days=days)
    return Doc("P1", "post", "x", text, f"instagram post {at:%Y-%m-%d} https://i.test/p/1", at)


def page(text: str = CAPTION) -> Doc:
    return Doc("S1", "page", "y", text, "https://acme.test/about", None)


def why(text: str, doc: Doc, kind: hl.Kind = "new", quote: str = "biggest sale is open") -> Any:
    item = hl.SeenOut(text=text, doc=doc.id, quote=quote)
    return hl._fits(kind, item, doc, "Acme Jewels", TODAY)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("text", "doc", "kind", "reason"),
    [
        ("Runs a sale of 15% on studs.", post(), "new", None),
        ("Runs a sale of 25% on studs.", post(), "new", hl.NO_FIGURE),
        ("Runs a sale on studs.", post(days=200), "new", "not a recent post"),
        ("Runs a sale on studs.", page(), "new", "not a recent post"),  # a page has no day
        ("In business since 1980.", page(), "special", None),
        ("Shows studs.", page(), "posts", "not a post"),
        ("Our biggest sale is open.", post(), "new", "copied, not told"),
        ("Our biggest sale: is open.", post(), "new", "copied, not told"),
        ("Comment your number to pick a ring.", post(), "new", "copied, not told"),
        ("Call them on +1 212 555 0199 about the sale.", post(), "new", "contact details"),
        ("Sam Sample is a gemologist.", post(), "special", "about a person"),
        ("Its founder, Sam Sample, cuts the stones.", post(), "special", "about a person"),
        ("The owner's son runs the sale.", post(), "special", "about a person"),
        ("Acme Jewels is family-owned.", post(), "special", None),  # the company, not a person
        ("The owner is Muslim.", post(), "special", "sensitive"),
    ],
)
def test_only_what_stands_is_kept(text: str, doc: Doc, kind: hl.Kind, reason: str | None) -> None:
    assert why(text, doc, kind) == reason


def test_an_invented_quote_is_thrown_away() -> None:
    assert why("Runs a sale.", post(), quote="they opened in Mumbai") == "quote not found"


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("How did the sale go for you this year?", True),
        ("What an amazing sale you had!", False),  # flattery
        ("We can give you net 30 credit terms on that.", False),  # a promise we do not make
        ("How did selling 900 studs go for you?", False),  # a figure from nowhere
        ("Is your wife still running the shop?", False),  # personal
        ("How did the trade-in work when you upgraded your wedding stack?", False),
        ("How does the trade-in work for your customers?", True),
        ("Short.", False),
    ],
)
def test_the_line_to_say(line: str, kept: bool) -> None:
    said = hl._say(line, post(), "Acme Jewels", "lab-grown")  # pyright: ignore[reportPrivateUsage]
    assert bool(said) is kept


class Reader(FakeModel):
    """Reads like a model would: good items, an old one, an invented one, and one that says too
    much, which it corrects when it gets the checker's words back."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []
        self.broken = False

    def complete(self, **kw: Any) -> Completion:
        system: str = kw["system"]
        text = " ".join(c.get("text", "") for c in kw["content"] if c["type"] == "text")
        if system.startswith("You read one company's"):
            self.asked.append(text)
            if self.broken:
                return Completion("garbage", "end_turn", 10, 2)
            data = {
                "new": [
                    {"text": "Has a bridal collection coming on Friday.", "doc": "P1",
                     "quote": "New bridal collection drops Friday",
                     "say": "How is the new bridal collection coming along?"},
                    {"text": "Opened in Mumbai.", "doc": "P1", "quote": "our Mumbai store opened",
                     "say": ""},
                ],
                "special": [
                    {"text": "LGD praises their lab-grown rings.", "doc": "S1",
                     "quote": "lab-grown diamond engagement rings", "say": ""},
                ],
                "posts": [],
            }  # fmt: skip
            return Completion(json.dumps(data), "end_turn", 2000, 300)
        if system.startswith("You correct short notes"):
            self.asked.append(text)
            data = {"new": [], "posts": [], "special": [
                {"text": "Designs lab-grown diamond engagement rings itself.", "doc": "S1",
                 "quote": "lab-grown diamond engagement rings",
                 "say": "Which of your own designs do couples ask for most?"}]}  # fmt: skip
            return Completion(json.dumps(data), "end_turn", 300, 100)
        return super().complete(**kw)


def read(customer_id: Any) -> list[hl.Highlight]:
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        return hl.stored(db, customer)


def test_the_research_reads_and_stores_them(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_sources(seed, cipher)
    model = Reader()
    run(model)
    first, second = read(customer_id)
    assert (first.kind, first.source) == ("new", "Instagram")
    assert first.text == "Has a bridal collection coming on Friday."
    assert first.say == "How is the new bridal collection coming along?"
    assert first.url == "https://www.instagram.com/p/0/"
    # The checker refused the first wording; the corrected one stands.
    assert second.text == "Designs lab-grown diamond engagement rings itself."
    assert (second.kind, second.source) == ("special", "Their website")
    assert len(model.asked) == 2
    # What the model gets: no contact details, the day, and the posts before the pages.
    assert "Secretname" not in model.asked[0]
    assert "Today is" in model.asked[0]
    assert model.asked[0].index('id="P1"') < model.asked[0].index('id="S1"')
    with system_session() as db:
        calls = db.scalars(select(LLMCall).where(LLMCall.task == "highlights")).all()
        assert len(calls) == 2
        assert all(c.run_id for c in calls)
        research = db.scalars(select(ResearchRun)).one()
        assert research.cost_inr >= sum(c.cost_inr for c in calls)  # it is in the company's cost


def test_a_failing_reading_never_fails_the_research(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_sources(seed, cipher)
    model = Reader()
    model.broken = True
    run(model)
    assert read(customer_id) == []
    with system_session() as db:
        research = db.scalars(select(ResearchRun)).one()
        assert "highlights" not in (research.analysis or {})  # so it is asked again next time
        assert (research.analysis or {})["complete"]


def test_unchanged_pages_are_read_once_and_an_older_reading_is_renewed(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_sources(seed, cipher)
    model = Reader()
    run(model)
    asked = len(model.asked)

    def again(drop: bool) -> None:
        with system_session() as db:
            research = db.scalars(select(ResearchRun)).one()
            if drop:  # researched before D125
                kept = {k: v for k, v in (research.analysis or {}).items() if k != "highlights"}
                research.analysis = kept
            research.status, research.step, research.attempts = "queued", "collect", 0
            research.next_attempt_at = dt.datetime.now(dt.UTC)
            from app.models import ImportBatch

            batch = db.get(ImportBatch, research.batch_id)
            assert batch is not None
            batch.research_status = "running"
            db.commit()
        run(model)

    again(drop=False)
    assert len(model.asked) == asked  # nothing changed: nothing is paid for twice
    extracts = sum(r["system"].startswith("You extract facts") for r in model.requests)
    again(drop=True)
    assert len(model.asked) == asked + 2
    assert sum(r["system"].startswith("You extract facts") for r in model.requests) == extracts
    assert len(read(customer_id)) == 2


def test_nothing_is_shown_from_a_page_that_is_no_longer_theirs(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_sources(seed, cipher)
    run(Reader())
    assert [h.kind for h in read(customer_id)] == ["new", "special"]
    with system_session() as db:
        account = db.scalars(select(SocialAccount)).one()
        account.status = "rejected"  # the team pressed Remove in the popup
        db.commit()
    assert [h.kind for h in read(customer_id)] == ["special"]
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.resolved_website = "https://other.test"
        db.commit()
    assert read(customer_id) == []
    with system_session() as db:
        account = db.scalars(select(SocialAccount)).one()
        account.status = "accepted"
        gone = db.scalars(select(SocialPost).where(SocialPost.permalink.like("%/p/0/"))).one()
        gone.removed_at = dt.datetime.now(dt.UTC)
        db.commit()
    assert read(customer_id) == []


def test_the_small_local_model_does_not_speak_for_a_company() -> None:
    class Router:
        def run(self, task: str, **kw: Any) -> Any:
            kw["sink"](SimpleNamespace(status="ok", model="ollama/small"))
            return hl.HighlightsOut(new=[])

    given = hl.ToRead("text", [post()], "Acme", "", "claude-haiku-5-5", TODAY)
    router: Any = Router()
    assert hl.read_highlights(given, router, SimpleNamespace(), lambda call: None) is None  # type: ignore[arg-type]


def test_the_route_and_the_page_text_fit_the_prompt() -> None:
    assert get_settings().llm_route("highlights").model
    assert len(re.findall("—|–", hl.HIGHLIGHTS_SYSTEM)) == 0  # noqa: RUF001
    assert PAGE
