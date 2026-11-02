from app.crawl.extract import extract
from app.social.discovery import (
    Candidate,
    contact_pages,
    score_candidates,
    sightings_from_page,
)

HOME = """<html><head>
<script type="application/ld+json">{"@type":"JewelryStore","name":"Acme Jewels",
 "sameAs":["https://www.instagram.com/acmejewels/"]}</script></head><body>
<header><a href="/contact-us">Contact</a><a href="/about">About</a><a href="/blog">Blog</a></header>
<main>
  <p>As featured by <a href="https://www.facebook.com/vogueindia">Vogue India</a>.</p>
  <p>Share: <a href="https://www.facebook.com/sharer/sharer.php?u=https://acme.test">fb</a></p>
  <iframe src="https://www.youtube.com/embed/xyz"></iframe>
</main>
<footer>
  <a href="https://facebook.com/AcmeJewelsOfficial">Facebook</a>
  <a href="https://www.youtube.com/@acmejewels">YouTube</a>
  <a href="https://www.linkedin.com/in/founder-person/">Founder</a>
  <a href="https://www.linkedin.com/company/acme-jewels/">LinkedIn</a>
  <p>Website designed by <a href="https://www.instagram.com/pixelstudio/">Pixel Studio</a></p>
</footer></body></html>"""

CONTACT = """<body><main><h1>Contact</h1>
<p>Follow us: <a href="https://www.instagram.com/acmejewels">Instagram</a></p></main></body>"""


def _score() -> dict[tuple[str, str], Candidate]:
    home = extract(HOME, "https://acme.test/")
    contact = extract(CONTACT, "https://acme.test/contact-us")
    sightings = sightings_from_page(home, "https://acme.test/", "home")
    sightings += sightings_from_page(contact, "https://acme.test/contact-us", "contact")
    candidates = score_candidates(sightings, company_key="acme jewels", domain="acme.test")
    return {(c.ref.platform, c.ref.handle): c for c in candidates}


def test_contact_pages_found_on_same_site_only() -> None:
    facts = extract(HOME + '<a href="https://other.test/contact">x</a>', "https://acme.test/")

    assert contact_pages(facts, "https://acme.test/") == [
        "https://acme.test/contact-us",
        "https://acme.test/about",
    ]


def test_same_as_plus_matching_handle_is_accepted() -> None:
    ig = _score()[("instagram", "acmejewels")]

    assert ig.status == "accepted"
    assert ig.discovered_via == "same_as"
    assert ig.signals["pages"] == 2
    assert ig.score >= 0.85


def test_footer_links_with_matching_handles_are_accepted() -> None:
    scored = _score()

    assert scored[("facebook", "acmejewelsofficial")].status == "accepted"
    assert scored[("youtube", "@acmejewels")].status == "accepted"
    assert scored[("linkedin", "company/acme-jewels")].status == "accepted"


def test_designer_credit_is_rejected_and_does_not_compete() -> None:
    scored = _score()

    credit = scored[("instagram", "pixelstudio")]
    assert credit.status == "rejected"
    assert credit.signals["credit_link"] is True
    assert "multiple_candidates" not in scored[("instagram", "acmejewels")].signals


def test_body_mention_of_another_brand_goes_to_review_not_accept() -> None:
    scored = _score()
    vogue = scored[("facebook", "vogueindia")]

    assert vogue.status == "review"  # mentioned in body, name does not match
    assert "multiple_candidates" not in scored[("facebook", "acmejewelsofficial")].signals


def test_two_footer_pages_for_one_platform_cap_both_at_review() -> None:
    html = """<footer><a href="https://facebook.com/acmejewels">FB</a>
              <a href="https://facebook.com/acmejewelsusa">FB US</a></footer>"""
    sightings = sightings_from_page(
        extract(html, "https://acme.test/"), "https://acme.test/", "home"
    )

    candidates = score_candidates(sightings, company_key="acme jewels", domain="acme.test")

    assert [c.status for c in candidates] == ["review", "review"]
    assert all(c.score <= 0.84 for c in candidates)
    assert candidates[0].signals["multiple_candidates"] == ["acmejewels", "acmejewelsusa"]


def test_personal_linkedin_is_rejected() -> None:
    founder = _score()[("linkedin", "in/founder-person")]

    assert founder.status == "rejected"
    assert founder.signals["personal_account"] is True


def test_share_links_and_video_embeds_are_not_profiles() -> None:
    handles = {handle for _platform, handle in _score()}

    assert not any("sharer" in h for h in handles)
    assert "xyz" not in handles


def test_unrelated_handle_in_footer_needs_review() -> None:
    html = '<footer><a href="https://instagram.com/rk_designs_22">IG</a></footer>'
    facts = extract(html, "https://acme.test/")

    (candidate,) = score_candidates(
        sightings_from_page(facts, "https://acme.test/", "home"),
        company_key="acme jewels",
        domain="acme.test",
    )

    assert candidate.status == "review"
    assert 0.5 <= candidate.score < 0.85


# Cases from Finn's 114-customer list (2026-11-02).
TRAX = """<html><head><script type="application/ld+json">{"@type":"JewelryStore",
 "sameAs":["https://www.instagram.com/traxnyc/","https://www.facebook.com/traxnyc"]}</script>
</head><body><footer><a href="https://www.instagram.com/traxnyc/">Instagram</a>
<a href="https://www.facebook.com/1800-loose-diamonds">Facebook</a>
<a href="https://www.facebook.com/1800loosediamonds">Facebook</a></footer></body></html>"""


def _trax() -> dict[tuple[str, str], Candidate]:
    sightings = sightings_from_page(
        extract(TRAX, "https://traxnyc.com/"), "https://traxnyc.com/", "home"
    )
    candidates = score_candidates(
        sightings, company_key="a s jewelry", domain=None, site="https://www.traxnyc.com/",
        names=("A & S JEWELRY",),
    )  # fmt: skip
    return {(c.ref.platform, c.ref.handle): c for c in candidates}


def test_a_handle_matching_the_confirmed_website_is_accepted() -> None:
    # "A & S Jewelry" trades online as traxnyc.com; @traxnyc on its site is clearly its own.
    ig = _trax()[("instagram", "traxnyc")]
    assert ig.signals["handle_similarity"] == 1.0
    assert ig.status == "accepted"


def test_spelling_variants_of_one_handle_are_one_profile_not_rivals() -> None:
    facebook = [c for (platform, _), c in _trax().items() if platform == "facebook"]
    variants = [c for c in facebook if c.ref.handle in ("1800-loose-diamonds", "1800loosediamonds")]
    assert len(variants) == 1
    others = [c for c in facebook if c not in variants]
    # traxnyc and the 1800 variant are genuinely different pages: both stay in review.
    assert all("multiple_candidates" in c.signals for c in [*variants, *others])
