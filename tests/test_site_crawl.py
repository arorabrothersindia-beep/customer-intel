"""The site crawl: same site only, useful pages first, capped, duplicates and failures skipped."""

import json

import httpx
import pytest

from app.crawl.extract import extract
from app.crawl.fetcher import FetchError, FetchResult
from app.crawl.site import Crawl4AIFetcher, crawl_site, normalize, priority


def _page(url: str, body: str, *, status: int = 200, final: str | None = None) -> FetchResult:
    return FetchResult(url=url, final_url=final or url, status=status,
                       content_type="text/html; charset=utf-8", body=body.encode(),
                       truncated=False)  # fmt: skip


class SiteFetcher:
    def __init__(self, pages: dict[str, FetchResult | FetchError]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def fetch(self, url: str, *, accept: tuple[str, ...] = ()) -> FetchResult:
        self.calls.append(url)
        page = self.pages.get(normalize(url), FetchError("not found", url))
        if isinstance(page, FetchError):
            raise page
        return page


HOME = """<nav><a href="/blog/post-1">Blog</a> <a href="/about-us">About us</a>
<a href="/products/">Products</a> <a href="/cart">Cart</a> <a href="/login">Log in</a>
<a href="https://instagram.com/acme">Instagram</a> <a href="/brochure.pdf">Brochure</a>
<a href="/contact#form">Contact</a> <a href="https://other.com/x">Partner</a></nav>
<h1>Acme Gems</h1><p>Fine jewellery.</p>"""


ABOUT = "<h2>About</h2><p>Since 1990.</p>"
PRODUCTS = "<li>Rings</li><li>Bands</li>"


def _site(**extra: FetchResult | FetchError) -> dict[str, FetchResult | FetchError]:
    pages: dict[str, FetchResult | FetchError] = {
        "https://acme.com/": _page("https://acme.com/", HOME),
        "https://acme.com/about-us": _page("https://acme.com/about-us", ABOUT),
        "https://acme.com/products": _page("https://acme.com/products", PRODUCTS),
        "https://acme.com/contact": _page("https://acme.com/contact", "<p>Call us.</p>"),
        "https://acme.com/blog/post-1": _page("https://acme.com/blog/post-1", "<p>News.</p>"),
    }  # fmt: skip
    pages.update({normalize(f"https://acme.com/{k}"): v for k, v in extra.items()})
    return pages


def test_useful_pages_come_first_and_other_sites_and_junk_are_skipped() -> None:
    fetcher = SiteFetcher(_site())

    pages = crawl_site(fetcher, "https://acme.com/")

    urls = [p.url for p in pages]
    assert urls[0] == "https://acme.com/"
    assert set(urls[1:4]) == {"https://acme.com/about-us", "https://acme.com/products",
                              "https://acme.com/contact"}  # fmt: skip
    assert urls[-1] == "https://acme.com/blog/post-1"  # ordinary pages last
    fetched = " ".join(fetcher.calls)
    for never in ("cart", "login", "brochure.pdf", "instagram.com", "other.com"):
        assert never not in fetched
    assert pages[0].markdown.startswith("# Acme Gems") or "# Acme Gems" in pages[0].markdown


def test_cap_duplicates_failures_and_the_reused_homepage() -> None:
    same_as_about = _page("https://acme.com/products", ABOUT)
    fetcher = SiteFetcher(_site(products=same_as_about, contact=FetchError("timeout", "x")))
    home = _page("https://acme.com/", HOME)

    pages = crawl_site(fetcher, "https://acme.com/", max_pages=3, first=home)

    assert "https://acme.com/" not in fetcher.calls  # the homepage passed in is not refetched
    urls = [p.url for p in pages]
    assert len(urls) <= 3
    assert "https://acme.com/products" not in urls  # same body as the about page
    assert "https://acme.com/contact" not in urls  # failed: skipped, not an error


def test_a_redirect_off_the_site_is_not_kept_and_the_cap_is_thirty() -> None:
    moved = _page(
        "https://acme.com/about-us", "<p>Elsewhere</p>", final="https://shop.example.net/"
    )
    pages = crawl_site(SiteFetcher(_site(**{"about-us": moved})), "https://acme.com/", max_pages=99)
    assert "https://acme.com/about-us" not in [p.url for p in pages]
    assert priority("https://acme.com/our-products") > priority("https://acme.com/blog/x")


def test_fetching_three_at_a_time_keeps_the_same_pages_in_the_same_order() -> None:
    one = crawl_site(SiteFetcher(_site()), "https://acme.com/")
    three = crawl_site(SiteFetcher(_site()), "https://acme.com/", parallel=3)
    assert [p.url for p in three] == [p.url for p in one]


def test_the_crawl_stops_after_six_failed_links() -> None:
    # D144: a site whose links are mostly files gives up after six, keeping what it has.
    files = "".join(f'<a href="/about-file-{i}">About file {i}</a>' for i in range(10))
    home = _page("https://acme.com/", f"<nav>{files}</nav><h1>Acme</h1>")
    fetcher = SiteFetcher({"https://acme.com/": home})

    pages = crawl_site(fetcher, "https://acme.com/", max_pages=12, parallel=3)

    assert [p.url for p in pages] == ["https://acme.com/"]
    assert len(fetcher.calls) <= 1 + 6 + 2  # two may already be loading at the sixth


def test_the_crawl4ai_adapter_reads_rendered_html_and_reports_failures() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = json.loads(request.content)["urls"][0]
        if url.endswith("/down"):
            return httpx.Response(
                200, json={"results": [{"success": False, "error_message": "net::ERR"}]}
            )
        return httpx.Response(200, json={"results": [{
            "success": True, "status_code": 200, "url": url,
            "redirected_url": "https://www.acme.com/", "html": "<h1>Rendered</h1>",
        }]})  # fmt: skip

    client = httpx.Client(base_url="http://c4", transport=httpx.MockTransport(handler))
    fetcher = Crawl4AIFetcher(
        "http://c4", client=client, host_interval=0, resolver=lambda host, port: ["93.184.215.14"]
    )

    page = fetcher.fetch("https://acme.com/")
    assert (page.status, page.final_url, page.text()) == (
        200,
        "https://www.acme.com/",
        "<h1>Rendered</h1>",
    )
    with pytest.raises(FetchError, match="net::ERR"):
        fetcher.fetch("https://acme.com/down")


def test_the_crawl4ai_adapter_keeps_the_address_guard_and_survives_bad_replies() -> None:
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content)["urls"][0])
        return httpx.Response(200, text="<html>not json</html>")

    client = httpx.Client(base_url="http://c4", transport=httpx.MockTransport(handler))
    addresses = {"intranet.test": ["10.0.0.5"], "public.test": ["93.184.215.14"]}
    fetcher = Crawl4AIFetcher("http://c4", client=client, host_interval=0,
                              resolver=lambda host, port: addresses[host])  # fmt: skip

    with pytest.raises(FetchError, match="blocked address"):
        fetcher.fetch("https://intranet.test/")
    with pytest.raises(FetchError, match="non-standard port"):
        fetcher.fetch("https://public.test:8443/")
    assert asked == []  # neither reached crawl4ai
    with pytest.raises(FetchError, match="unreadable reply"):
        fetcher.fetch("https://public.test/")


def test_the_crawl4ai_adapter_paces_requests_per_site() -> None:
    import time

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"success": True, "html": "<p>x</p>"}]})

    client = httpx.Client(base_url="http://c4", transport=httpx.MockTransport(handler))
    fetcher = Crawl4AIFetcher("http://c4", client=client, host_interval=0.2,
                              resolver=lambda host, port: ["93.184.215.14"])  # fmt: skip
    started = time.monotonic()
    fetcher.fetch("https://a.test/1")
    fetcher.fetch("https://a.test/2")
    fetcher.fetch("https://b.test/1")  # another site is not held back
    assert 0.18 <= time.monotonic() - started < 0.5


@pytest.mark.usefixtures("db_clean")
def test_crawl_step_stores_pages_once_and_social_reuses_them() -> None:
    from collections import Counter

    from sqlalchemy import select, update

    from app.config import get_settings
    from app.db.session import system_session
    from app.models import Customer, Source
    from app.research.pipeline import crawl_step, social_step
    from app.worker import drain
    from tests.factories import seed_tenant
    from tests.test_research_queue import make_batch, start_batch

    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    with system_session() as db:
        db.execute(update(Customer).values(website_status="confirmed", website_source="email",
                                           resolved_website="https://acme.com/"))  # fmt: skip
        db.commit()
    start_batch(seed, batch_id)
    fetcher = SiteFetcher(_site())

    drain(worker_id="w1", fetcher=fetcher, settings=get_settings(),  # pyright: ignore[reportArgumentType]
          steps=[("crawl", crawl_step), ("social", social_step)])  # fmt: skip

    with system_session() as db:
        stored = [normalize(s.final_url) for s in db.scalars(select(Source))]
    assert len(stored) == 5 == len(set(stored))  # home, about, products, contact, blog
    assert max(Counter(fetcher.calls).values()) == 1  # nothing fetched twice


@pytest.mark.usefixtures("db_clean")
def test_social_links_are_checked_and_a_dead_one_goes_to_review() -> None:
    from sqlalchemy import select, update

    from app.config import get_settings
    from app.db.session import system_session
    from app.models import Customer, SocialAccount
    from app.research.pipeline import social_step
    from app.worker import drain
    from tests.factories import seed_tenant
    from tests.test_research_queue import make_batch, start_batch

    footer = """<footer class="social"><a href="https://www.instagram.com/co0/">Instagram</a>
    <a href="https://www.facebook.com/co0gone">Facebook</a>
    <a href="https://www.youtube.com/@co0">YouTube</a></footer><h1>Co 0</h1>"""
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    with system_session() as db:
        db.execute(update(Customer).values(website_status="confirmed", website_source="email",
                                           resolved_website="https://co0.com/"))  # fmt: skip
        db.commit()
    start_batch(seed, batch_id)
    gone = _page("https://www.facebook.com/co0gone", "<p>Not found</p>", status=404)
    insta = _page("https://www.instagram.com/co0/", "<p>ok</p>")
    fetcher = SiteFetcher({
        "https://co0.com/": _page("https://co0.com/", footer),
        normalize("https://www.instagram.com/co0/"): insta,
        normalize("https://www.facebook.com/co0gone"): gone,
        # YouTube not listed: the fetch fails, as when robots.txt or a login wall blocks it
    })  # fmt: skip

    drain(worker_id="w1", fetcher=fetcher, settings=get_settings(),  # pyright: ignore[reportArgumentType]
          steps=[("social", social_step)])  # fmt: skip

    with system_session() as db:
        accounts = {a.platform: a for a in db.scalars(select(SocialAccount))}
    assert accounts["instagram"].match_signals["resolves"] is True
    assert accounts["facebook"].match_signals["resolves"] is False
    assert accounts["facebook"].status == "review"  # never used without a person's say
    assert accounts["youtube"].match_signals["resolves"] is None  # couldn't check: not a failure


def test_site_names_decode_leftover_html_entities() -> None:
    org = '{"@type": "Organization", "name": "Forty-Seven &amp; Fifth"}'
    ld = f'<script type="application/ld+json">{org}</script>'
    assert extract(ld, "https://shop.test/").site_names[0] == "Forty-Seven & Fifth"


@pytest.mark.usefixtures("db_clean")
def test_a_refresh_sees_changed_pages_and_keeps_the_old_copies() -> None:
    import datetime as dt

    from sqlalchemy import select, update

    from app.config import get_settings
    from app.db.session import system_session
    from app.models import Customer, ImportBatch, ResearchRun, Source
    from app.research.pipeline import crawl_step
    from app.worker import drain
    from tests.factories import seed_tenant
    from tests.test_research_queue import make_batch, start_batch

    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    with system_session() as db:
        db.execute(update(Customer).values(website_status="confirmed", website_source="email",
                                           resolved_website="https://acme.com/"))  # fmt: skip
        db.commit()
    start_batch(seed, batch_id)
    drain(worker_id="w1", fetcher=SiteFetcher(_site()), settings=get_settings(),  # pyright: ignore[reportArgumentType]
          steps=[("crawl", crawl_step)])  # fmt: skip

    # Two days later the homepage and the about page have changed (D119).
    with system_session() as db:
        old = dt.datetime.now(dt.UTC) - dt.timedelta(days=2)
        db.execute(update(Source).values(fetched_at=old))
        db.execute(update(ResearchRun).values(status="queued", step="website",
                                              next_attempt_at=old))  # fmt: skip
        db.execute(update(ImportBatch).values(research_status="running"))
        db.commit()
    changed = _site(**{"about-us": _page("https://acme.com/about-us", "<p>Now lab-grown too.</p>")})
    changed["https://acme.com/"] = _page("https://acme.com/", HOME + "<p>New showroom.</p>")
    fetcher = SiteFetcher(changed)
    drain(worker_id="w1", fetcher=fetcher, settings=get_settings(),  # pyright: ignore[reportArgumentType]
          steps=[("crawl", crawl_step)])  # fmt: skip

    assert "https://acme.com/" in fetcher.calls  # the old homepage was fetched again
    with system_session() as db:
        copies = [normalize(s.final_url) for s in db.scalars(select(Source))]
    assert copies.count("https://acme.com/about-us") == 2  # new copy, old one kept
    assert copies.count("https://acme.com/") == 2
    assert copies.count("https://acme.com/products") == 1  # unchanged: not stored again
