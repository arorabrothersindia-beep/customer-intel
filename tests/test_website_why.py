"""Why Culet asks about a website (D142)."""

from types import SimpleNamespace
from typing import Any

from app.web.website_why import plain_error, record_error, website_why


def _customer(**kw: Any) -> Any:
    base: dict[str, Any] = {"website_url": None, "resolved_website": None, "website_signals": {}}
    return SimpleNamespace(**{**base, **kw})


def test_the_record_site_error_is_shown_as_seen_from_india() -> None:
    # Ozel Fine Jewelry: their own site answered 402 to the server, a search found another.
    c = _customer(
        website_url="https://ozeljewelry.com",
        resolved_website="https://www.ozelspd.com/",
        website_signals={"attempts": [
            {"url": "https://www.ozeljewelry.com", "error": "connection failed"},
            {"url": "https://ozeljewelry.com", "error": "HTTP 402"},
            {"url": "http://www.ozeljewelry.com", "error": "HTTP 409"},
        ]},
    )  # fmt: skip
    assert record_error(c) == "error 402 (store unavailable)"
    said = website_why(c)
    assert said.startswith(
        "Culet couldn't open the website in their record, ozeljewelry.com, from its server in "
        "India: error 402 (store unavailable). Some sites block visits from India"
    )
    assert "closed" not in said  # never a guess about the site itself


def test_no_answer_at_all_says_so() -> None:
    c = _customer(
        website_url="http://acme-gems.com/",
        resolved_website="https://acmegems.net",
        website_signals={"attempts": [{"url": "http://acme-gems.com/", "error": "timed out"}]},
    )
    assert "acme-gems.com, from its server in India: no answer in time." in website_why(c)


def test_without_a_failed_record_site_the_plain_question_stays() -> None:
    found = _customer(resolved_website="https://acmegems.net")
    assert record_error(found) is None
    assert website_why(found).startswith("Culet found a site but isn't sure")
    # Their own site, found again (www and http differ only): nothing failed to explain.
    same = _customer(
        website_url="http://acmegems.net",
        resolved_website="https://www.acmegems.net/",
        website_signals={"attempts": [{"url": "https://acmegems.net", "error": "HTTP 402"}]},
    )
    assert website_why(same).startswith("Culet found a site")
    blocked = _customer(resolved_website="https://x.com", website_signals={"refused_bots": True})
    assert website_why(blocked).startswith("Their website turns automated visits away")


def test_errors_keep_their_code() -> None:
    assert plain_error("HTTP 402") == "error 402 (store unavailable)"
    assert plain_error("HTTP 403") == "error 403 (access denied)"
    assert plain_error("HTTP 520") == "error 520 (server error)"
    assert plain_error("HTTP 418") == "error 418"
    assert plain_error("host not found") == "address not found"
    assert plain_error("crawler HTTP 500") == "crawler HTTP 500"
