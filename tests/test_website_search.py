"""Website lookup by company name and city, for customers with no website or business email."""

import json
from decimal import Decimal

import httpx
import pytest

from app.config import get_settings
from app.research.inputs import ResearchInput
from app.research.search import (
    BraveSearch,
    GoogleSearch,
    SearchCall,
    SearchError,
    SearchHit,
    query_for,
    website_candidates,
)
from app.research.website import resolve_website
from tests.test_website_resolution import (
    MATCHING,
    THRESHOLD,
    StubFetcher,
    html_page,
    research_input,
)

PARKED = "<title>harbourluxe.com</title><p>This domain is for sale. Buy this domain today.</p>"


class FakeSearch:
    name = "search:fake"

    def __init__(self, urls: list[str], *, fail: bool = False) -> None:
        self.urls = urls
        self.fail = fail
        self.queries: list[str] = []

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        self.queries.append(query)
        if self.fail:
            raise SearchError("search:fake: HTTP 429 (rate_limited)")
        hits = [SearchHit(u, "") for u in self.urls]
        return hits, SearchCall(self.name, len(hits), Decimal("0.45"), 12, "ok")


def _no_website(**overrides: str | None) -> ResearchInput:
    return research_input(business_domain=None, supplied_url=None, **overrides)


def test_candidates_skip_directories_and_social_and_keep_homepages() -> None:
    hits = [
        SearchHit("https://www.yelp.com/biz/shree-ganesh-surat", ""),
        SearchHit("https://www.facebook.com/shreeganesh", ""),
        SearchHit("https://shreeganesh.in/about-us?ref=x", ""),
        SearchHit("https://www.shreeganesh.in/contact", ""),  # same site again
        SearchHit("https://maps.google.com/?q=x", ""),
        SearchHit("ftp://files.example.org/x", ""),
        SearchHit("https://ganeshgems.co.in/", ""),
    ]
    assert website_candidates(hits) == ["https://shreeganesh.in/", "https://ganeshgems.co.in/"]
    assert query_for("Shree Ganesh Jewellers", "Surat", "IN") == "Shree Ganesh Jewellers Surat IN"


def test_search_finds_and_confirms_the_matching_site() -> None:
    search = FakeSearch(["https://www.yelp.com/biz/x", "https://shreeganesh.in/products"])
    fetcher = StubFetcher(
        {"https://shreeganesh.in/": html_page("https://shreeganesh.in/", MATCHING)}
    )

    result = resolve_website(_no_website(), fetcher, confirm_threshold=THRESHOLD, search=search)

    assert search.queries == ["Shree Ganesh Jewellers Pvt Ltd Surat IN"]
    assert (result.outcome, result.url, result.source) == (
        "confirmed",
        "https://shreeganesh.in/",
        "search",
    )
    assert [c.cost_inr for c in result.searches] == [Decimal("0.45")]


def test_a_weak_search_match_is_no_website_and_parked_results_are_skipped() -> None:
    search = FakeSearch(["https://harbourluxe.com/", "https://otherjewels.com/"])
    other = "<title>Other Jewels | Mumbai</title><p>Rings and bangles.</p>"
    fetcher = StubFetcher({
        "https://harbourluxe.com/": html_page("https://harbourluxe.com/", PARKED),
        "https://otherjewels.com/": html_page("https://otherjewels.com/", other),
    })  # fmt: skip

    result = resolve_website(_no_website(), fetcher, confirm_threshold=THRESHOLD, search=search)

    # Below 0.5: not this customer's site. Research carries on from ERP facts alone.
    assert (result.outcome, result.url) == ("missing", None)
    assert result.signals["below_floor"]["url"] == "https://otherjewels.com/"


def test_an_unconfirmed_email_domain_falls_back_to_search() -> None:
    search = FakeSearch(["https://harbourluxe.com/"])
    real = "<title>Harbour Luxe | Fine Jewellery Surat</title><p>Harbour Luxe in Surat.</p>"
    fetcher = StubFetcher({
        "https://harbourluxe.in": html_page("https://harbourluxe.in", PARKED),
        "https://harbourluxe.com/": html_page("https://harbourluxe.com/", real),
    })  # fmt: skip
    data = research_input(
        company_name="Harbour Luxe", company_key="harbour luxe", supplied_url=None,
        business_domain="harbourluxe.in",
    )  # fmt: skip

    result = resolve_website(data, fetcher, confirm_threshold=THRESHOLD, search=search)

    assert (result.outcome, result.url, result.source) == (
        "confirmed",
        "https://harbourluxe.com/",
        "search",
    )
    assert result.signals["method"] == "search"


def test_query_adds_state_and_trade_terms() -> None:
    assert (
        query_for("SIGNATURE 801", "Montreal", "CA", region="QC", terms="jewelry diamonds")
        == "SIGNATURE 801 Montreal QC jewelry diamonds"
    )


def test_nothing_usable_from_search_waits_in_review_without_a_url() -> None:
    parked_only = FakeSearch(["https://harbourluxe.com/"])
    fetcher = StubFetcher(
        {"https://harbourluxe.com/": html_page("https://harbourluxe.com/", PARKED)}
    )
    parked = resolve_website(
        _no_website(), fetcher, confirm_threshold=THRESHOLD, search=parked_only
    )
    assert (parked.outcome, parked.url) == ("missing", None)

    empty = resolve_website(
        _no_website(), StubFetcher({}), confirm_threshold=THRESHOLD, search=FakeSearch([])
    )
    assert (empty.outcome, empty.gap) == (
        "missing",
        "Website search found no site of its own for this company",
    )
    failed = resolve_website(
        _no_website(),
        StubFetcher({}),
        confirm_threshold=THRESHOLD,
        search=FakeSearch([], fail=True),
    )
    assert (failed.outcome, failed.gap) == (
        "missing",
        "Website search failed; add the website in Review",
    )
    assert [c.status for c in failed.searches] == ["error"]


def test_search_is_not_used_when_the_file_gives_a_starting_point() -> None:
    search = FakeSearch(["https://elsewhere.com/"])
    fetcher = StubFetcher({"https://shreeganesh.in": html_page("https://shreeganesh.in", MATCHING)})

    result = resolve_website(research_input(), fetcher, confirm_threshold=THRESHOLD, search=search)

    assert result.outcome == "confirmed"
    assert search.queries == []  # the email domain was enough; no paid search


def _client(
    payload: dict[str, object], status: int = 200
) -> tuple[httpx.Client, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, content=json.dumps(payload))

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_brave_and_google_responses_are_read() -> None:
    settings = get_settings()
    brave_client, brave_seen = _client(
        {"web": {"results": [{"url": "https://a.com/", "title": "A"}, {"title": "no url"}]}}
    )
    hits, call = BraveSearch(settings, "k1", brave_client).search("A Co NYC US", country="US")
    assert [h.url for h in hits] == ["https://a.com/"]
    assert (call.adapter, call.results, call.status) == ("search:brave", 1, "ok")
    assert brave_seen[0].headers["X-Subscription-Token"] == "k1"
    assert "country" not in brave_seen[0].url.params  # the country rides in the query

    google_client, google_seen = _client({"items": [{"link": "https://b.com/x", "title": "B"}]})
    hits, call = GoogleSearch(settings, "k2", "cx9", google_client).search("B", country="GB")
    assert [h.url for h in hits] == ["https://b.com/x"]
    assert google_seen[0].url.params["cx"] == "cx9"
    assert google_seen[0].url.params["gl"] == "gb"

    denied, _ = _client({"error": "bad key"}, status=401)
    with pytest.raises(SearchError, match="auth"):
        BraveSearch(settings, "bad", denied).search("x", country=None)


@pytest.mark.usefixtures("db_clean")
def test_the_website_step_records_the_search_and_its_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy import select, update

    from app.db.session import system_session
    from app.models import Customer, ProviderCall, ResearchRun
    from app.research import pipeline
    from app.worker import drain
    from tests.factories import seed_tenant
    from tests.test_research_queue import make_batch, start_batch

    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    with system_session() as db:  # "Co 0" with no website and no email, like most of the export
        db.execute(
            update(Customer).values(
                company_name="Shree Ganesh Jewellers", city="Surat",
                company_key="shree ganesh jewellers", country="IN",
            )
        )  # fmt: skip
        db.commit()
    start_batch(seed, batch_id)
    search = FakeSearch(["https://shreeganesh.in/"])
    monkeypatch.setattr(pipeline, "get_search", lambda _settings: search)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    fetcher = StubFetcher(
        {"https://shreeganesh.in/": html_page("https://shreeganesh.in/", MATCHING)}
    )

    drain(worker_id="w1", fetcher=fetcher, settings=get_settings(),  # pyright: ignore[reportArgumentType]
          steps=[("website", pipeline.website_step)])  # fmt: skip

    with system_session() as db:
        customer = db.scalars(select(Customer)).one()
        call = db.scalars(select(ProviderCall)).one()
        run = db.scalars(select(ResearchRun)).one()
    assert (customer.website_status, customer.website_source) == ("confirmed", "search")
    assert (call.platform, call.adapter, call.operation) == ("web", "search:fake", "search")
    assert run.cost_inr == Decimal("0.45")


def test_serper_exa_and_firecrawl_responses_are_read() -> None:
    from app.research.search import ExaSearch, FirecrawlSearch, SerperSearch

    settings = get_settings()
    serper, serper_seen = _client({"organic": [{"link": "https://s.com/", "title": "S"}]})
    hits, call = SerperSearch(settings, "ks", serper).search("S Co", country="US")
    assert ([h.url for h in hits], call.adapter) == (["https://s.com/"], "search:serper")
    assert serper_seen[0].method == "POST"
    assert serper_seen[0].headers["X-API-KEY"] == "ks"
    assert json.loads(serper_seen[0].content)["gl"] == "us"

    exa, exa_seen = _client({"results": [{"url": "https://e.com/", "title": None}]})
    hits, call = ExaSearch(settings, "ke", exa).search("E Co", country=None)
    assert ([h.url for h in hits], call.adapter) == (["https://e.com/"], "search:exa")
    assert exa_seen[0].headers["x-api-key"] == "ke"

    fire, fire_seen = _client({"success": True, "data": [{"url": "https://f.com/x", "title": "F"}]})
    hits, call = FirecrawlSearch(settings, "kf", fire).search("F Co", country="gb")
    assert ([h.url for h in hits], call.adapter) == (["https://f.com/x"], "search:firecrawl")
    assert fire_seen[0].headers["Authorization"] == "Bearer kf"
    assert json.loads(fire_seen[0].content)["country"] == "GB"


def test_resolving_by_name_returns_every_scored_candidate() -> None:
    from app.research.website import resolve_company_website

    search = FakeSearch(["https://ganeshgems.co.in/", "https://shreeganesh.in/"])
    other = "<title>Ganesh Gems | Jaipur</title><p>Coloured stones.</p>"
    fetcher = StubFetcher({
        "https://ganeshgems.co.in/": html_page("https://ganeshgems.co.in/", other),
        "https://shreeganesh.in/": html_page("https://shreeganesh.in/", MATCHING),
    })  # fmt: skip

    result = resolve_company_website(
        "Shree Ganesh Jewellers", "IN", city="Surat", fetcher=fetcher, search=search,
        confirm_threshold=THRESHOLD,
    )  # fmt: skip

    assert (result.outcome, result.url) == ("confirmed", "https://shreeganesh.in/")
    candidates = result.signals["candidates"]
    assert [c["url"] for c in candidates] == [
        "https://shreeganesh.in/",
        "https://ganeshgems.co.in/",
    ]
    assert candidates[0]["confidence"] > candidates[1]["confidence"]


def test_searxng_needs_no_key_and_ddgs_backs_it_up() -> None:
    from app.research.search import DdgsSearch, FallbackSearch, SearxngSearch, get_search

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["format"] == "json"
        return httpx.Response(200, json={"results": [
            {"url": "https://chumbak.com/", "title": "Chumbak"}, {"title": "no url"},
        ]})  # fmt: skip

    client = httpx.Client(base_url="http://sx", transport=httpx.MockTransport(handler))
    hits, call = SearxngSearch("http://sx", timeout=5, count=5, client=client).search(
        "Chumbak Bengaluru IN", country="IN"
    )
    assert ([h.url for h in hits], call.adapter, call.cost_inr) == (
        ["https://chumbak.com/"], "search:searxng", Decimal(0),
    )  # fmt: skip

    asked: list[str] = []

    def text(query: str, max_results: int) -> list[dict[str, object]]:
        asked.append(query)
        return [{"href": "https://gymshark.com/", "title": "Gymshark"}]

    backup = DdgsSearch(count=5, text=text)
    down = FakeSearch([], fail=True)
    empty = FakeSearch([])
    for primary in (down, empty):
        hits, call = FallbackSearch(primary, backup).search("Gymshark", country=None)
        assert ([h.url for h in hits], call.adapter) == (["https://gymshark.com/"], "search:ddgs")
    assert len(asked) == 2
    # The main search is logged too: it may be billed even when it finds nothing.
    _, empty_call = FallbackSearch(empty, backup).search("Gymshark", country=None)
    assert [(c.adapter, c.status, c.cost_inr) for c in empty_call.prior] == [
        ("search:fake", "ok", Decimal("0.45"))
    ]
    _, down_call = FallbackSearch(down, backup).search("Gymshark", country=None)
    assert [(c.adapter, c.status) for c in down_call.prior] == [("search:fake", "error")]

    settings = get_settings().model_copy(
        update={"search_provider": "searxng", "search_api_key": None, "search_fallback": None}
    )
    assert isinstance(get_search(settings), SearxngSearch)  # works without any key
    with_backup = settings.model_copy(update={"search_fallback": "ddgs"})
    assert isinstance(get_search(with_backup), FallbackSearch)


def test_an_unconfirmed_search_hit_does_not_replace_the_email_domain() -> None:
    search = FakeSearch(["https://namesake.blogspot.com/"])
    own = "<title>Compare The Diamond</title><p>Engagement rings, London.</p>"
    blog = "<title>diamond geezer</title><p>diamond geezer writes about London.</p>"
    fetcher = StubFetcher({
        "https://diamondgeezer.test": html_page("https://diamondgeezer.test", own),
        "https://namesake.blogspot.com/": html_page("https://namesake.blogspot.com/", blog),
    })  # fmt: skip
    data = research_input(
        company_name="DIAMOND GEEZER", company_key="diamond geezer", city="London",
        country="GB", supplied_url=None, business_domain="diamondgeezer.test",
    )  # fmt: skip

    result = resolve_website(data, fetcher, confirm_threshold=THRESHOLD, search=search)

    assert (result.outcome, result.source) == ("review", "email")
    assert result.url == "https://diamondgeezer.test"
