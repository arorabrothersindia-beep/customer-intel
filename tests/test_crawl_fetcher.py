import gzip
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.crawl.extract import extract
from app.crawl.fetcher import FetchError, ascii_url
from tests.sitekit import Page, serve


def test_fetches_page_and_follows_redirect() -> None:
    with serve() as (site, fetcher):
        site.add("acme.test", "/", Page(301, b"", {"Location": "/home"}))
        site.html("acme.test", "/home", "<title>Acme Jewels</title><p>Fine rings</p>")

        result = fetcher.fetch("http://acme.test/")

    assert result.final_url == "http://acme.test/home"
    assert result.redirects == ("http://acme.test/",)
    assert "Fine rings" in result.text()


def test_redirect_to_private_address_is_blocked() -> None:
    with serve({"evil.test": ["10.0.0.5"]}) as (site, fetcher):
        site.add("acme.test", "/", Page(302, b"", {"Location": "http://evil.test/admin"}))

        with pytest.raises(FetchError) as info:
            fetcher.fetch("http://acme.test/")

    assert info.value.reason == "blocked address"


@pytest.mark.parametrize(
    "location",
    ["http://169.254.169.254/latest/meta-data/", "file:///etc/passwd", "http://acme.test:8080/"],
)
def test_redirect_to_unsafe_url_is_refused(location: str) -> None:
    with serve() as (site, fetcher):
        site.add("acme.test", "/", Page(302, b"", {"Location": location}))

        with pytest.raises(FetchError):
            fetcher.fetch("http://acme.test/")


def test_redirect_loop_stops() -> None:
    with serve() as (site, fetcher):
        site.add("acme.test", "/a", Page(302, b"", {"Location": "/b"}))
        site.add("acme.test", "/b", Page(302, b"", {"Location": "/a"}))

        with pytest.raises(FetchError) as info:
            fetcher.fetch("http://acme.test/a")

    assert info.value.reason == "too many redirects"


def test_body_capped_at_max_bytes() -> None:
    with serve(max_bytes=1000) as (site, fetcher):
        site.html("acme.test", "/", "x" * 50_000)

        result = fetcher.fetch("http://acme.test/")

    assert result.truncated
    assert len(result.body) == 1000


def test_gzip_bomb_is_capped() -> None:
    bomb = gzip.compress(b"\0" * 50_000_000)
    with serve(max_bytes=10_000) as (site, fetcher):
        site.add(
            "acme.test",
            "/",
            Page(body=bomb, headers={"Content-Type": "text/html", "Content-Encoding": "gzip"}),
        )

        result = fetcher.fetch("http://acme.test/")

    assert len(result.body) <= 10_000


def test_gzip_page_decoded() -> None:
    with serve() as (site, fetcher):
        site.add(
            "acme.test",
            "/",
            Page(
                body=gzip.compress(b"<p>compressed hello</p>"),
                headers={"Content-Type": "text/html", "Content-Encoding": "gzip"},
            ),
        )

        assert "compressed hello" in fetcher.fetch("http://acme.test/").text()


def test_non_text_content_rejected() -> None:
    with serve() as (site, fetcher):
        site.add("acme.test", "/", Page(body=b"%PDF", headers={"Content-Type": "application/pdf"}))

        with pytest.raises(FetchError, match="content type"):
            fetcher.fetch("http://acme.test/")


def test_robots_disallow_obeyed() -> None:
    with serve() as (site, fetcher):
        robots = Page(
            body=b"User-agent: *\nDisallow: /private\n", headers={"Content-Type": "text/plain"}
        )
        site.add("acme.test", "/robots.txt", robots)
        site.html("acme.test", "/private/x", "secret")
        site.html("acme.test", "/public", "ok")

        assert fetcher.fetch("http://acme.test/public").status == 200
        with pytest.raises(FetchError, match="robots"):
            fetcher.fetch("http://acme.test/private/x")
        assert ("acme.test", "/private/x") not in {(h, p) for h, p, _ in site.hits}


def test_robots_server_error_means_do_not_crawl() -> None:
    with serve() as (site, fetcher):
        site.add("acme.test", "/robots.txt", Page(status=503))
        site.html("acme.test", "/", "page")

        with pytest.raises(FetchError, match="robots"):
            fetcher.fetch("http://acme.test/")


def test_requests_to_one_host_are_spaced() -> None:
    with serve(host_interval=0.4) as (site, fetcher):
        site.html("acme.test", "/a", "a")
        site.html("acme.test", "/b", "b")

        fetcher.fetch("http://acme.test/a")
        fetcher.fetch("http://acme.test/b")

    times = [t for _, path, t in site.hits if path in ("/a", "/b")]
    # Starts are spaced (D144); the server sees the first a little late when it had to connect.
    assert times[1] - times[0] >= 0.35


def test_pages_of_one_host_load_together_but_start_a_pace_apart() -> None:
    # D144: three slow pages open at once, each started at least the interval after the last.
    with serve(host_interval=0.2, host_concurrency=3) as (site, fetcher):
        for path in ("/a", "/b", "/c"):
            site.html("acme.test", path, path, delay=0.8)
        fetcher.fetch("http://acme.test/robots.txt")  # read once, before the pages
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(fetcher.fetch, ["http://acme.test/a", "http://acme.test/b",
                                          "http://acme.test/c"]))  # fmt: skip
        took = time.monotonic() - started

    times = sorted(t for _, path, t in site.hits if path in ("/a", "/b", "/c"))
    assert took < 2.0  # one at a time would be 2.4s or more
    # Starts are 0.2s apart; each opens its own connection, so arrivals can be a little closer.
    assert times[1] - times[0] >= 0.15
    assert times[2] - times[1] >= 0.15


def test_a_redirect_is_followed_without_waiting_its_turn() -> None:
    # D144: /necklaces -> /necklaces/ is one page load, so the second hop is not spaced out.
    with serve(host_interval=0.6) as (site, fetcher):
        site.add("acme.test", "/rings", Page(301, b"", {"Location": "/rings/"}))
        site.html("acme.test", "/rings/", "rings")
        fetcher.fetch("http://acme.test/robots.txt")
        time.sleep(0.7)

        assert fetcher.fetch("http://acme.test/rings").final_url == "http://acme.test/rings/"

    times = {path: t for _, path, t in site.hits}
    assert times["/rings/"] - times["/rings"] < 0.3


def test_a_crawl_delay_in_robots_txt_is_kept() -> None:
    with serve(host_interval=0.0, host_concurrency=3) as (site, fetcher):
        robots = Page(body=b"User-agent: *\nCrawl-delay: 1\n",
                      headers={"Content-Type": "text/plain"})  # fmt: skip
        site.add("acme.test", "/robots.txt", robots)
        site.html("acme.test", "/a", "a")
        site.html("acme.test", "/b", "b")
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(fetcher.fetch, ["http://acme.test/a", "http://acme.test/b"]))

    times = sorted(t for _, path, t in site.hits if path in ("/a", "/b"))
    assert times[1] - times[0] >= 0.99  # the site asked for a second between requests


def test_slow_server_times_out() -> None:
    with serve(timeout=0.5) as (site, fetcher):
        site.add("acme.test", "/", Page(body=b"late", delay=2.0))
        started = time.monotonic()

        with pytest.raises(FetchError, match="timed out"):
            fetcher.fetch("http://acme.test/")

    assert time.monotonic() - started < 2.0


def test_unknown_host_is_a_fetch_error() -> None:
    with serve() as (_site, fetcher), pytest.raises(FetchError):
        fetcher.fetch("http://does-not-exist.test/")


def test_extract_reads_structured_data_and_skips_scripts() -> None:
    html = """<html><head><title> Acme  Jewels | Home </title>
      <meta property="og:site_name" content="Acme Jewels">
      <script type="application/ld+json">{"@context":"https://schema.org","@graph":[
        {"@type":"JewelryStore","name":"Acme Jewels LLC",
         "sameAs":["https://www.instagram.com/acmejewels","https://www.youtube.com/@acme"]}]}</script>
      <script>var secret = "do not index";</script><style>.x{}</style></head>
      <body><h1>Welcome</h1><p>Handmade <b>diamond</b> rings in San Francisco.</p>
      <a href="/about">About us</a><a href="https://facebook.com/acmejewels">Facebook</a></body></html>"""

    facts = extract(html, "https://acme.test/")

    assert facts.title == "Acme Jewels | Home"
    assert facts.site_names[0] == "Acme Jewels LLC"
    assert facts.same_as == [
        "https://www.instagram.com/acmejewels",
        "https://www.youtube.com/@acme",
    ]
    assert "Handmade diamond rings in San Francisco." in facts.text
    assert "do not index" not in facts.text
    links = {(link.url, link.text) for link in facts.links}
    assert ("https://acme.test/about", "About us") in links
    assert ("https://facebook.com/acmejewels", "Facebook") in links


def test_extract_link_regions_embeds_and_context() -> None:
    html = """<body>
      <header><a href="https://instagram.com/acme">IG</a></header>
      <main><p>Read our <a href="https://facebook.com/somepress">press feature</a>.</p>
        <iframe src="https://www.youtube.com/embed/abc123"></iframe></main>
      <div class="site-footer"><ul class="social-icons"><li><a href="https://x.com/acme">X</a></li></ul>
        <p>Website designed by <a href="https://instagram.com/webstudio">WebStudio</a></p></div>
      <footer><img src="logo.png"><a href="https://linkedin.com/company/acme">in</a></footer>
    </body>"""

    links = {link.url: link for link in extract(html, "https://acme.test/").links}

    assert links["https://instagram.com/acme"].region == "header"
    assert links["https://facebook.com/somepress"].region == "body"
    assert links["https://www.youtube.com/embed/abc123"].embed
    assert links["https://x.com/acme"].region == "social"
    assert links["https://instagram.com/webstudio"].context.endswith("Website designed by")
    assert links["https://linkedin.com/company/acme"].region == "footer"


def test_non_ascii_links_are_percent_encoded() -> None:
    assert ascii_url("https://shop.test/bagues-fiançailles?q=é") == (
        "https://shop.test/bagues-fian%C3%A7ailles?q=%C3%A9"
    )
    assert ascii_url("https://bücher.test/a%20b") == "https://xn--bcher-kva.test/a%20b"
    assert ascii_url("https://plain.test/x?y=1") == "https://plain.test/x?y=1"


def test_a_broken_compressed_body_is_a_fetch_error() -> None:
    """D73: a body labelled gzip that is neither gzip nor deflate fails this page only."""
    from app.crawl.fetcher import _decode_encoding  # pyright: ignore[reportPrivateUsage]

    with pytest.raises(FetchError, match="broken gzip body"):
        _decode_encoding("gzip", b"definitely not compressed", 1_000_000)
