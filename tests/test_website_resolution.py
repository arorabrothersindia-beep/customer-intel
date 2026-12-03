import pytest

from app.crawl.fetcher import FetchError, FetchResult
from app.pii.vault import MatchHints
from app.research.inputs import ResearchInput
from app.research.website import _phone_on_page, candidates, resolve_website, score_page  # pyright: ignore[reportPrivateUsage]

THRESHOLD = 0.8


def research_input(**overrides: str | None) -> ResearchInput:
    values: dict[str, str | None] = {
        "company_name": "Shree Ganesh Jewellers Pvt Ltd",
        "company_key": "shree ganesh jewellers",
        "city": "Surat",
        "country": "IN",
        "supplied_url": None,
        "business_domain": "shreeganesh.in",
    }
    values.update(overrides)
    return ResearchInput(**values)  # pyright: ignore[reportArgumentType]


def html_page(
    url: str, html: str, *, final_url: str | None = None, redirects: tuple[str, ...] = ()
) -> FetchResult:
    return FetchResult(
        url=url,
        final_url=final_url or url,
        status=200,
        content_type="text/html; charset=utf-8",
        body=html.encode(),
        truncated=False,
        redirects=redirects,
    )


class StubFetcher:
    def __init__(self, pages: dict[str, FetchResult | FetchError]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def fetch(self, url: str, *, accept: tuple[str, ...] = ()) -> FetchResult:
        self.calls.append(url)
        page = self.pages.get(url, FetchError("connection failed", url))
        if isinstance(page, FetchError):
            raise page
        return page


MATCHING = """<title>Shree Ganesh Jewellers | Surat</title>
<meta property="og:site_name" content="Shree Ganesh Jewellers">
<p>Shree Ganesh Jewellers has made gold and diamond jewellery in Surat since 1985.</p>"""


def test_matching_site_from_email_domain_is_confirmed() -> None:
    fetcher = StubFetcher({"https://shreeganesh.in": html_page("https://shreeganesh.in", MATCHING)})

    result = resolve_website(research_input(), fetcher, confirm_threshold=THRESHOLD)

    assert result.outcome == "confirmed"
    assert result.url == "https://shreeganesh.in"
    assert result.source == "email"
    assert result.confidence >= THRESHOLD
    assert result.signals["city_on_page"] is True


def test_generic_name_only_match_goes_to_review() -> None:
    other = "<title>Ganesh Jewellers Mumbai</title><p>Ganesh Jewellers, gold since 1990.</p>"
    fetcher = StubFetcher({"https://example.in": html_page("https://example.in", other)})

    result = resolve_website(
        research_input(business_domain="example.in", city="Delhi"),
        fetcher,
        confirm_threshold=THRESHOLD,
    )

    assert result.outcome == "review"
    assert result.confidence < THRESHOLD


def test_unrelated_site_scores_low() -> None:
    page = html_page("https://acme.example", "<title>Cloud hosting</title><p>Servers and VPS.</p>")

    result = score_page(research_input(business_domain="acme.example"), page, "email")

    assert result.confidence < 0.5


@pytest.mark.parametrize(
    "html",
    [
        "<title>shreeganesh.in is for sale!</title><p>Buy this domain today.</p>",
        "<p>This domain may be for sale. Contact us.</p>",
    ],
)
def test_parked_domain_rejected(html: str) -> None:
    fetcher = StubFetcher({"https://shreeganesh.in": html_page("https://shreeganesh.in", html)})

    result = resolve_website(research_input(), fetcher, confirm_threshold=THRESHOLD)

    assert result.outcome == "rejected"
    assert result.gap == "Domain is parked or for sale"


def test_redirect_to_parking_host_rejected() -> None:
    page = html_page(
        "https://shreeganesh.in",
        "<p>Make an offer</p>",
        final_url="https://www.sedo.com/search/details/?domain=shreeganesh.in",
        redirects=("https://shreeganesh.in",),
    )
    result = resolve_website(
        research_input(), StubFetcher({"https://shreeganesh.in": page}), confirm_threshold=THRESHOLD
    )

    assert result.outcome == "rejected"


def test_no_company_name_cannot_verify_the_email_domain() -> None:
    fetcher = StubFetcher({"https://shreeganesh.in": html_page("https://shreeganesh.in", MATCHING)})

    result = resolve_website(
        research_input(company_name=None, company_key=None), fetcher, confirm_threshold=THRESHOLD
    )

    # Nothing to match the page against: below the floor, so the brief uses ERP facts only,
    # and the unverified candidate is kept for a person to look at.
    assert (result.outcome, result.url) == ("missing", None)
    assert result.signals["below_floor"]["url"] == "https://shreeganesh.in"


BARE = """<title>Welcome | Shop</title>
<p>Visit our showroom. Call (212) 221-4400. 48 West 47th Street, New York, NY 10036.</p>"""


def test_phone_and_zip_on_file_lift_a_bare_page_into_review() -> None:
    data = research_input(
        company_name="Brightstone Gems", company_key="brightstone gems", city=None,
        country="US", business_domain="bsg-nyc.com",
    )  # fmt: skip
    page: dict[str, FetchResult | FetchError] = {
        "https://bsg-nyc.com": html_page("https://bsg-nyc.com", BARE)
    }

    without = resolve_website(data, StubFetcher(page), confirm_threshold=THRESHOLD)
    hints = MatchHints(phone_digits="2122214400", postcode="10036")
    with_hints = resolve_website(data, StubFetcher(page), confirm_threshold=THRESHOLD, hints=hints)

    assert without.outcome == "missing"
    assert with_hints.outcome == "review"
    assert with_hints.signals["phone_on_page"] is True
    assert with_hints.signals["postcode_on_page"] is True
    assert "phone number on file appears on the site" in with_hints.signals["evidence"]
    assert "2122214400" not in str(with_hints.signals)  # only whether, never the number
    assert with_hints.signals["method"] == "email"


def test_phone_match_needs_the_whole_number() -> None:
    assert _phone_on_page("2122214400", "tel:+1-212-221-4400")
    assert _phone_on_page("2122214400", "212.221.4400")
    assert not _phone_on_page("2122214400", "212-221-44001")
    assert not _phone_on_page("2122214400", "212 221 4401")


def test_unreachable_supplied_site_goes_to_review_with_gap() -> None:
    result = resolve_website(
        research_input(supplied_url="https://shreeganesh.in", business_domain="shreeganesh.in"),
        StubFetcher({}),
        confirm_threshold=THRESHOLD,
    )

    assert result.outcome == "review"
    assert result.url == "https://shreeganesh.in"
    assert result.gap is not None
    assert "could not be fetched" in result.gap


def test_unreachable_email_domain_rejected() -> None:
    result = resolve_website(research_input(), StubFetcher({}), confirm_threshold=THRESHOLD)

    assert result.outcome == "rejected"
    assert result.url is None


def test_missing_when_nothing_to_start_from() -> None:
    fetcher = StubFetcher({})

    result = resolve_website(
        research_input(business_domain=None), fetcher, confirm_threshold=THRESHOLD
    )

    assert result.outcome == "missing"
    assert fetcher.calls == []


def test_candidates_order_and_fallbacks() -> None:
    urls = candidates(research_input(supplied_url="https://shreeganesh.in/shop"))

    assert urls == [
        ("https://shreeganesh.in/shop", "supplied"),
        ("https://www.shreeganesh.in/shop", "supplied"),
        ("https://shreeganesh.in", "email"),
        ("https://www.shreeganesh.in", "email"),
        ("http://shreeganesh.in/shop", "supplied"),
        ("http://www.shreeganesh.in/shop", "supplied"),
        ("http://shreeganesh.in", "email"),
        ("http://www.shreeganesh.in", "email"),
    ]


def test_falls_back_to_www_when_apex_fails() -> None:
    fetcher = StubFetcher(
        {"https://www.shreeganesh.in": html_page("https://www.shreeganesh.in", MATCHING)}
    )

    result = resolve_website(research_input(), fetcher, confirm_threshold=THRESHOLD)

    assert result.outcome == "confirmed"
    assert fetcher.calls[:2] == ["https://shreeganesh.in", "https://www.shreeganesh.in"]
    assert result.attempts == [{"url": "https://shreeganesh.in", "error": "connection failed"}]


def test_an_acronym_name_matches_its_spelled_out_site() -> None:
    page = "<title>47th Diamond District Corp.</title><p>Wholesale diamonds in New York.</p>"
    pages: dict[str, FetchResult | FetchError] = {
        "https://47ddc.com": html_page("https://47ddc.com", page)
    }
    data = research_input(
        company_name="47 DDC", company_key="47 ddc", city="New York", country="US",
        business_domain="47ddc.com",
    )  # fmt: skip
    result = resolve_website(data, StubFetcher(pages), confirm_threshold=THRESHOLD)

    assert result.signals["acronym"] is True
    assert result.outcome == "confirmed"


def test_an_email_domain_that_blocks_bots_goes_to_review() -> None:
    blocked = FetchResult(
        url="http://acme.example", final_url="http://acme.example", status=403,
        content_type="text/html", body=b"Forbidden", redirects=(), truncated=False,
    )  # fmt: skip
    pages: dict[str, FetchResult | FetchError] = {"http://acme.example": blocked}
    data = research_input(business_domain="acme.example")
    result = resolve_website(data, StubFetcher(pages), confirm_threshold=THRESHOLD)

    assert (result.outcome, result.url, result.source) == ("review", "http://acme.example", "email")
    assert result.gap is not None
    assert "blocks automated visits" in result.gap


def test_a_given_website_that_refuses_robots_is_never_swapped_for_a_search_hit() -> None:
    """D134: Weston Jewelers' own site (from their ERP screen) answered 403 to Culet, and a
    search offered a locked page of another Weston instead."""
    from decimal import Decimal

    from app.research.search import SearchCall, SearchHit

    blocked = FetchResult(
        url="https://weston.example", final_url="https://weston.example", status=403,
        content_type="text/html", body=b"Just a moment...", redirects=(), truncated=False,
    )  # fmt: skip
    other = html_page("https://other-weston.example/password",
                      "<title>Weston Jewelers</title><p>Jewelry in Weston.</p>")  # fmt: skip
    pages: dict[str, FetchResult | FetchError] = {
        **{u: blocked for u in ("https://weston.example", "https://www.weston.example",
                                "http://weston.example", "http://www.weston.example")},
        "https://other-weston.example/password": other,
    }  # fmt: skip

    class Search:
        name = "stub"

        def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
            hits = [SearchHit("https://other-weston.example/password", "Weston Jewelers")]
            return hits, SearchCall(self.name, 1, Decimal(0), 1, "ok")

    data = research_input(company_name="Weston Jewelers Inc", company_key="weston jewelers",
                          supplied_url="https://weston.example")  # fmt: skip
    result = resolve_website(data, StubFetcher(pages), confirm_threshold=THRESHOLD,
                             search=Search())  # type: ignore[arg-type]  # fmt: skip
    assert (result.outcome, result.source) == ("review", "supplied")
    assert result.url is not None
    assert "weston.example" in result.url
    assert "other-weston" not in result.url
    assert result.gap is not None
    assert result.gap.startswith("Their website blocks automated visits")
