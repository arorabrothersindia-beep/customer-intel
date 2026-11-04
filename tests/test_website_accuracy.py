"""Website accuracy (D73): distinctive words, one way of reading names and pages, location
evidence before a search hit confirms, a wider search, and listing sites never taken for a
customer's own website. Made-up companies and pages; no network."""

import httpx
import pytest

from app.config import get_settings
from app.intake.normalize import is_free_mail, is_listing_host
from app.intake.records import CleanRecord
from app.pii.vault import MatchHints
from app.research.search import SearchError, SerperSearch
from app.research.website import (
    _phone_on_page,  # pyright: ignore[reportPrivateUsage]
    _registrable,  # pyright: ignore[reportPrivateUsage]
    candidates,
    distinctive,
    join_letters,
    plain,
    resolve_website,
    score_page,
    second_query,
)
from tests.test_website_resolution import THRESHOLD, StubFetcher, html_page, research_input
from tests.test_website_search import FakeSearch


def _searching(name: str, key: str, city: str, **more: str | None):
    return research_input(
        company_name=name, company_key=key, city=city, business_domain=None, supplied_url=None,
        **more,
    )  # fmt: skip


def test_names_and_pages_are_read_the_same_way() -> None:
    assert plain("Bijoux Élégance & Co.") == "bijoux elegance and co"
    assert join_letters("a and d diamonds") == "ad diamonds"
    assert join_letters(plain("A & D Diamonds")) == join_letters(plain("AD Diamonds"))
    assert distinctive("smith diamonds") == ["smith"]
    assert distinctive("diamond co") == []  # nothing but trade words
    assert distinctive("a and b wholesale diamonds") == ["ab"]


def test_a_namesake_in_another_town_waits_for_a_person() -> None:
    data = _searching("Lamden Jewelers", "lamden", "Los Angeles", region="CA", country="US")
    away = (
        "<title>Lamden Jewelers</title><p>Lamden Jewelers, fine jewellery in Leeds since 1972.</p>"
    )
    here = "<title>Lamden Jewelers</title><p>Lamden Jewelers, 550 S Hill St, Los Angeles, CA.</p>"
    for page, outcome in ((away, "review"), (here, "confirmed")):
        fetcher = StubFetcher({"https://lamden.com/": html_page("https://lamden.com/", page)})
        result = resolve_website(
            data, fetcher, confirm_threshold=THRESHOLD, search=FakeSearch(["https://lamden.com/"])
        )
        assert result.outcome == outcome
    assert result.signals["located"] is True


def test_a_trade_word_domain_is_not_the_company() -> None:
    data = _searching("Smith Diamonds", "smith diamonds", "Austin", region="TX", country="US")
    page = "<title>Diamonds</title><p>Diamonds for every budget. Austin, TX. Ask for Mr Smith.</p>"
    result = score_page(data, html_page("https://diamonds.com/", page), "search")
    assert result.signals["name"] == 0.0  # "Diamonds" shares only a trade word
    assert result.signals["domain"] <= 0.5
    assert result.confidence < THRESHOLD


def test_ampersand_and_accents_match_like_the_name() -> None:
    data = _searching("A & D Diamonds Inc", "a and d diamonds", "Montréal", country="CA")
    page = "<title>A&amp;D Diamonds</title><p>A&amp;D Diamonds, Montréal, QC. Loose stones.</p>"
    result = score_page(data, html_page("https://addiamonds.ca/", page), "search")
    assert result.signals["name"] == 1.0
    assert result.signals["text"] == 1.0
    assert result.signals.get("city_on_page") is True


def test_a_city_inside_another_word_is_not_the_city() -> None:
    data = _searching("Harbour Gems", "harbour gems", "Troy", region="NY", country="US")
    page = "<title>Harbour Gems</title><p>Nothing can destroy a well-cut diamond.</p>"
    result = score_page(data, html_page("https://harbourgems.com/", page), "search")
    assert "city_on_page" not in result.signals


def test_two_part_domain_endings_keep_the_company_label() -> None:
    assert _registrable("www.lojabrilho.com.br") == "lojabrilho.com.br"
    assert _registrable("shop.tokyogems.co.jp") == "tokyogems.co.jp"


def test_a_phone_number_needs_real_separators() -> None:
    assert _phone_on_page("2122214400", "Call (212) 221-4400 today")
    assert not _phone_on_page("2122214400", "var a=[2,1,2,2,2,1,4,4,0,0];")


def test_a_parked_website_on_file_falls_back_to_search() -> None:
    parked = "<title>for sale</title><p>This domain is for sale. Buy this domain today.</p>"
    real = "<title>Shree Ganesh Jewellers</title><p>Shree Ganesh Jewellers, Surat.</p>"
    fetcher = StubFetcher({
        "https://oldganesh.in": html_page("https://oldganesh.in", parked),
        "https://shreeganesh.co.in/": html_page("https://shreeganesh.co.in/", real),
    })  # fmt: skip
    data = research_input(supplied_url="https://oldganesh.in", business_domain=None)
    result = resolve_website(
        data,
        fetcher,
        confirm_threshold=THRESHOLD,
        search=FakeSearch(["https://shreeganesh.co.in/"]),
    )
    assert (result.outcome, result.url, result.source) == (
        "confirmed", "https://shreeganesh.co.in/", "search",
    )  # fmt: skip


def test_a_facebook_page_in_the_website_column_is_not_tried() -> None:
    data = research_input(supplied_url="https://www.facebook.com/shreeganesh", business_domain=None)
    assert candidates(data) == []
    record = CleanRecord(
        row_number=2, kind="company", website_host="facebook.com", email_domain="shreeganesh.in"
    )
    assert record.business_domain == "shreeganesh.in"
    assert is_listing_host("m.facebook.com")
    assert is_listing_host("www.justdial.com")


def test_internet_provider_mail_is_not_a_business_domain() -> None:
    for domain in ("optonline.net", "sbcglobal.net", "rogers.com", "yahoo.ca"):
        assert is_free_mail(domain)


class TwoQueries(FakeSearch):
    """Nothing for the first query, the site for the second."""

    def search(self, query: str, *, country: str | None):
        hits, call = super().search(query, country=country)
        return (hits if len(self.queries) > 1 else []), call


def test_a_second_search_without_trade_words_finds_what_the_first_missed() -> None:
    data = _searching("Lamden Jewelers LLC", "lamden jewelers", "Los Angeles", region="CA",
                      country="US")  # fmt: skip
    page = "<title>Lamden Jewelers</title><p>Lamden Jewelers, Los Angeles, CA.</p>"
    fetcher = StubFetcher({"https://lamden.com/": html_page("https://lamden.com/", page)})
    search = TwoQueries(["https://lamden.com/"])
    result = resolve_website(data, fetcher, confirm_threshold=THRESHOLD, search=search,
                             terms="jewelry diamonds")  # fmt: skip
    assert search.queries == [
        "Lamden Jewelers LLC Los Angeles CA jewelry diamonds",
        "lamden Los Angeles CA",
    ]
    assert (result.outcome, result.url) == ("confirmed", "https://lamden.com/")
    assert len(result.searches) == 2


def test_a_reply_that_is_not_json_is_a_search_error() -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text="<html>"))
    )
    search = SerperSearch(get_settings(), "test-key", client)
    with pytest.raises(SearchError, match="not JSON"):
        search.search("anything", country="US")


def test_the_phone_on_file_counts_as_location() -> None:
    data = _searching("Lamden Jewelers", "lamden", "Pasadena", region="CA", country="US")
    page = "<title>Lamden Jewelers</title><p>Lamden Jewelers. Call (212) 221-4400.</p>"
    result = score_page(
        data, html_page("https://lamden.com/", page), "search", MatchHints("2122214400", None)
    )
    assert result.signals["located"] is True


def test_a_name_of_initials_needs_the_sites_whole_name() -> None:
    data = _searching("A & M Diamond Co", "a and m diamond", "Austin", region="TX", country="US")
    radio = "<title>AM Radio Sports</title><p>AM Radio Sports, Austin, TX. Rings of the week.</p>"
    own = "<title>A&amp;M Diamond</title><p>A&amp;M Diamond, Austin, TX. Engagement rings.</p>"
    assert (
        score_page(data, html_page("https://amradio.test/", radio), "search").signals["name"] < 0.5
    )
    assert (
        score_page(data, html_page("https://amdiamond.test/", own), "search").signals["name"] == 1.0
    )
    assert second_query(data) is None  # "am Austin TX" would find anything


def test_initials_on_a_site_the_customer_gave_us_match_leniently() -> None:
    """D75: the initials rule guards against namesakes found by search. The customer's own
    website or business email domain is theirs unless the page says otherwise."""
    page = (
        "<title>A&amp;M Custom Jewelry</title>"
        "<p>A&amp;M Custom Jewelry: Cuban chains, pendants and custom rings.</p>"
    )
    url = "https://amcustomjewelry.test"  # the first address an email domain is tried at
    for supplied, domain, source in (
        (url, None, "supplied"),
        (None, "amcustomjewelry.test", "email"),
    ):
        data = research_input(
            company_name="A&M Company", company_key="a and m", city="Fort Lee",
            supplied_url=supplied, business_domain=domain,
        )  # fmt: skip
        fetcher = StubFetcher({url: html_page(url, page)})
        result = resolve_website(data, fetcher, confirm_threshold=THRESHOLD)
        assert (result.outcome, result.source) == ("confirmed", source)
        assert result.signals["name"] == 1.0

    # The same site found only by search still needs the whole name and a person.
    searched = _searching("A&M Company", "a and m", "Fort Lee", region="NJ", country="US")
    found = score_page(searched, html_page(url, page), "search")
    assert found.signals["name"] < 0.5
    fetcher = StubFetcher({url: html_page(url, page)})
    result = resolve_website(
        searched, fetcher, confirm_threshold=THRESHOLD, search=FakeSearch([url])
    )
    assert result.outcome != "confirmed"


def test_a_supplied_site_that_names_someone_else_still_waits() -> None:
    """Lenient is not blind: an initials name whose own site says nothing about them stays in
    Review rather than confirming on the website column alone."""
    page = "<title>Home</title><p>Welcome. Opening hours and directions.</p>"
    url = "https://xq.test/"
    data = research_input(
        company_name="X Q", company_key="x q", city="Leeds", supplied_url=url, business_domain=None
    )
    result = resolve_website(
        data, StubFetcher({url: html_page(url, page)}), confirm_threshold=THRESHOLD
    )
    assert result.outcome == "review"


def test_a_name_inside_a_longer_unrelated_name_is_not_a_match() -> None:
    data = _searching("A Stern Diamonds", "a stern diamonds", "Rockville", region="MD",
                      country="US")  # fmt: skip
    page = (
        "<title>Andy Stern's Office Furniture</title>"
        "<p>Andy Stern's Office Furniture, Rockville, MD. Desks and chairs.</p>"
    )
    fetcher = StubFetcher({"https://andysterns.test/": html_page("https://andysterns.test/", page)})
    result = resolve_website(
        data, fetcher, confirm_threshold=THRESHOLD, search=FakeSearch(["https://andysterns.test/"])
    )
    assert result.outcome == "review"
    assert result.signals["name"] < 0.8


def test_a_site_outside_the_jewellery_trade_never_confirms_alone() -> None:
    data = _searching("Harbour Holt", "harbour holt", "Leeds", country="GB")
    page = "<title>Harbour Holt</title><p>Harbour Holt: plumbing and heating, Leeds.</p>"
    result = score_page(data, html_page("https://harbourholt.test/", page), "search")
    assert result.signals.get("trade") is None
    fetcher = StubFetcher(
        {"https://harbourholt.test/": html_page("https://harbourholt.test/", page)}
    )
    settled = resolve_website(
        data, fetcher, confirm_threshold=THRESHOLD, search=FakeSearch(["https://harbourholt.test/"])
    )
    assert (settled.outcome, settled.signals.get("off_trade")) == ("review", True)


def test_a_long_name_matches_a_near_spelling_on_the_page() -> None:
    data = _searching("A. Benjamini & Co", "a benjamini and", "Houston", region="TX", country="US")
    page = "<title>Benjamin and Company Jewelry</title><p>Fine jewelry since 1960.</p>"
    result = score_page(data, html_page("https://benjamincompany.test/", page), "search")
    assert result.signals["text"] == 1.0
