"""Fakes for `--dry-run`: the eval end to end with no network, no search bill, no model.

Three made-up websites (the companies in golden/template.json), a search that knows them, and
a model that answers like a careful but imperfect one: quotes copied from the pages, one
invented quote per company, and one truncated (invalid JSON) answer on the first check, so
every metric in the report has something to count.
"""

import base64
import json
import re
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from pydantic import SecretStr

from app.config import Settings
from app.crawl.fetcher import TEXT_TYPES, FetchError, FetchResult
from app.llm.router import Completion, Router
from app.research.search import SearchCall, SearchHit
from tests.eval.harness import Tools

_KEY = SecretStr(base64.urlsafe_b64encode(b"d" * 32).decode())
_SOCIAL_HOSTS = {"instagram.com", "facebook.com", "youtube.com", "linkedin.com", "x.com"}


def _page(title: str, body: str, *, json_ld: dict[str, Any] | None = None, footer: str = "") -> str:
    ld = f'<script type="application/ld+json">{json.dumps(json_ld)}</script>' if json_ld else ""
    return (
        f"<html><head><title>{title}</title>{ld}</head><body><main>{body}</main>"
        f"<footer>{footer}</footer></body></html>"
    )


_AURORA_FOOTER = (
    '<a href="/about">About</a> <a href="/contact">Contact</a> '
    '<a href="https://www.instagram.com/auroralabdiamonds/">Instagram</a> '
    'Website designed by <a href="https://www.instagram.com/pixelforge.studio/">Pixelforge</a>'
)
_AURORA_LD = {
    "@context": "https://schema.org",
    "@type": "Organization",
    "name": "Aurora Lab Diamonds",
    "sameAs": ["https://www.instagram.com/auroralabdiamonds/"],
}
_BELLMONT_FOOTER = (
    '<a href="/about-us">About us</a> <a href="/contact">Contact</a> '
    '<a href="https://www.facebook.com/bellmontbridal">Facebook</a> '
    '<a href="https://www.instagram.com/bellmontbridal/">Instagram</a>'
)
_BELLMONT_LD = {
    "@context": "https://schema.org",
    "@type": "JewelryStore",
    "name": "Bellmont Bridal Jewelers",
    "sameAs": ["https://www.instagram.com/bellmontbridal/"],
}

# host (without www.) -> (canonical base, path -> html)
SITES: dict[str, tuple[str, dict[str, str]]] = {
    "auroralabdiamonds.test": (
        "https://www.auroralabdiamonds.test",
        {
            "/": _page(
                "Aurora Lab Diamonds | Loose lab-grown diamonds, New York",
                (
                    "<h1>Aurora Lab Diamonds</h1>"
                    "<p>Aurora Lab Diamonds supplies certified loose lab-grown diamonds "
                    "to jewelers across North America from our office in New York.</p>"
                    "<p>Every stone over one carat comes with an IGI report.</p>"
                    '<p><a href="/wholesale">Wholesale program</a></p>'
                ),
                json_ld=_AURORA_LD,
                footer=_AURORA_FOOTER,
            ),
            "/wholesale": _page(
                "Wholesale | Aurora Lab Diamonds",
                (
                    "<h1>Wholesale</h1>"
                    "<p>We sell wholesale to the trade only and do not sell to consumers.</p>"
                    "<p>Approved retailers can take stones on memo with net 30 terms.</p>"
                ),
                footer=_AURORA_FOOTER,
            ),
            "/about": _page(
                "About | Aurora Lab Diamonds",
                (
                    "<h1>About us</h1><p>Founded in 2019, Aurora grows and cuts CVD diamonds in "
                    "partnership with growers in India.</p>"
                ),
                footer=_AURORA_FOOTER,
            ),
            "/contact": _page(
                "Contact | Aurora Lab Diamonds",
                ("<h1>Contact</h1><p>Visit our trade office on 47th Street, New York.</p>"),
                footer=_AURORA_FOOTER,
            ),
        },
    ),
    "bellmontbridal.test": (
        "https://bellmontbridal.test",
        {
            "/": _page(
                "Bellmont Bridal Jewelers - Austin engagement rings",
                (
                    "<h1>Bellmont Bridal Jewelers</h1>"
                    "<p>Bellmont Bridal Jewelers is a family-owned bridal jeweler in Austin, "
                    "Texas.</p>"
                    "<p>Visit our showroom to design custom engagement rings with lab-grown "
                    "or natural diamonds.</p>"
                    '<p><a href="/engagement-rings">Engagement rings</a></p>'
                    '<p>As seen in <a href="https://www.instagram.com/jckmagazine/">JCK</a>.</p>'
                ),
                json_ld=_BELLMONT_LD,
                footer=_BELLMONT_FOOTER,
            ),
            "/engagement-rings": _page(
                "Engagement rings | Bellmont Bridal Jewelers",
                (
                    "<h1>Engagement rings</h1>"
                    "<p>Our bridal collection features solitaires, halo rings and matching wedding "
                    "bands in 14k gold and platinum.</p>"
                    "<p>Most engagement rings are priced from $1,800 to $6,500.</p>"
                ),
                footer=_BELLMONT_FOOTER,
            ),
            "/about-us": _page(
                "About us | Bellmont Bridal Jewelers",
                (
                    "<h1>Our story</h1><p>Since 1998 three generations of the family have served "
                    "Austin couples.</p>"
                ),
                footer=_BELLMONT_FOOTER,
            ),
            "/contact": _page(
                "Contact | Bellmont Bridal Jewelers",
                (
                    "<h1>Contact</h1><p>Our showroom on South Congress Avenue is open Tuesday to "
                    "Saturday.</p>"
                ),
                footer=_BELLMONT_FOOTER,
            ),
        },
    ),
}

# Company-name words in the query -> what the search returns.
SEARCH_RESULTS: dict[str, list[SearchHit]] = {
    "bellmont bridal": [
        SearchHit("https://www.yelp.com/biz/bellmont-bridal-jewelers-austin", "Bellmont - Yelp"),
        SearchHit("https://bellmontbridal.test/", "Bellmont Bridal Jewelers"),
    ],
    "cobalt": [  # directory listings only: the company has no website of its own
        SearchHit("https://www.yelp.com/biz/cobalt-and-finch-hong-kong", "Cobalt & Finch"),
        SearchHit("https://www.facebook.com/cobaltfinchtrading", "Cobalt & Finch Trading"),
    ],
}


class FakeWeb:
    """A `PageFetcher` over SITES. Social profile pages answer 200 (they "resolve")."""

    def __init__(self) -> None:
        self.fetched: list[str] = []

    def fetch(self, url: str, *, accept: tuple[str, ...] = TEXT_TYPES) -> FetchResult:
        self.fetched.append(url)
        parts = urlsplit(url)
        host = (parts.hostname or "").casefold().removeprefix("www.")
        if host in _SOCIAL_HOSTS:
            return FetchResult(url, url, 200, "text/html", b"<html><title>Profile</title>", False)
        if host not in SITES:
            raise FetchError("dns lookup failed", url)
        base, pages = SITES[host]
        path = parts.path.rstrip("/") or "/"
        final = base + ("/" if path == "/" else path)
        html = pages.get(path)
        if html is None:
            return FetchResult(url, final, 404, "text/plain", b"not found", False)
        redirects = () if final.rstrip("/") == url.rstrip("/") else (url,)
        return FetchResult(
            url, final, 200, "text/html; charset=utf-8", html.encode(), False, redirects
        )


class FakeSearch:
    name = "fake-search"

    def __init__(self) -> None:
        self.queries: list[str] = []

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        self.queries.append(query)
        lowered = query.casefold()
        hits = next(
            (h for words, h in SEARCH_RESULTS.items() if words in lowered), list[SearchHit]()
        )
        return hits, SearchCall(self.name, len(hits), Decimal("0.03"), 12, "ok")


_DOC = re.compile(r'<document id="(?P<id>[^"]+)"[^>]*>\n(?P<body>.*?)\n</document>', re.S)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_KEYWORDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"wholesale|memo|net 30|trade", re.I), "b2b_terms"),
    (re.compile(r"lab-grown|loose|CVD|bridal|engagement|solitaire", re.I), "product"),
    (re.compile(r"showroom|office", re.I), "location"),
    (re.compile(r"\$\d", re.I), "price"),
    (re.compile(r"founded|since", re.I), "activity"),
)


class FakeModel:
    """Answers the extraction and verification prompts from the documents it is given."""

    name = "fake"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self._truncated_once = False

    def complete(
        self,
        *,
        model: str,
        system: str,
        content: list[dict[str, Any]],
        schema: dict[str, Any],
        max_tokens: int,
        effort: str,
    ) -> Completion:
        text = "".join(str(c.get("text", "")) for c in content)
        kind = str(schema.get("title", ""))
        self.calls.append(f"{kind}:{model}")
        if kind == "ExtractionOut":
            answer = json.dumps({"claims": self._claims(text), "tone": None})
        elif kind == "VerificationOut" and not self._truncated_once:
            self._truncated_once = True  # cut off mid-answer: the router tries the fallback
            return Completion('{"results": [{"claim": 1, "verd', "max_tokens", len(text) // 4, 20)
        elif kind == "VerificationOut":
            numbers = [int(n) for n in re.findall(r"^(\d+)\. Claim:", text, re.M)]
            answer = json.dumps(
                {
                    "results": [
                        {"claim": n, "verdict": "supported", "note": "The quote says so."}
                        for n in numbers
                    ]
                }
            )
        else:
            answer = json.dumps({"observations": []})
        return Completion(answer, "end_turn", len(text) // 4 + 1, len(answer) // 4 + 1)

    @staticmethod
    def _claims(text: str) -> list[dict[str, Any]]:
        claims: list[dict[str, Any]] = []
        for doc in _DOC.finditer(text):
            for sentence in _SENTENCE.split(doc["body"]):
                sentence = sentence.strip()
                field = next((f for pattern, f in _KEYWORDS if pattern.search(sentence)), None)
                if field and len(sentence) >= 20:
                    claims.append(
                        {
                            "field": field,
                            "text": sentence,
                            "evidence": [{"doc": doc["id"], "quote": sentence}],
                        }
                    )
        if claims:  # a careless claim whose quote is not on the page: never verified
            claims.append(
                {
                    "field": "other",
                    "text": "Employs 900 people worldwide.",
                    "evidence": [{"doc": "S1", "quote": "We employ 900 people"}],
                }
            )
        return claims


def dry_settings() -> Settings:
    """Fixed settings, whatever .env says: the default Haiku routes, no local model."""
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]  # never read .env here
        app_env="test",
        pii_encryption_key=_KEY,
        pii_index_key=_KEY,
        llm_local_model="off",
        llm_pitch_model="",
        crawler_backend="http",
        crawl_max_pages=12,
    )


def dry_tools(settings: Settings) -> Tools:
    web = FakeWeb()
    return Tools(
        fetcher=web, crawl_fetcher=web, search=FakeSearch(), llm=Router(FakeModel(), settings)
    )
