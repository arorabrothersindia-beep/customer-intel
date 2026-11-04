"""Eval scorer: website, social and fact matching, and golden-file checks. No network."""

import copy
import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from tests.eval.golden import GoldenError, parse_golden
from tests.eval.report import compare
from tests.eval.run import TEMPLATE
from tests.eval.scoring import (
    CallStats,
    FoundClaim,
    fact_problem,
    fact_topics,
    match_fact,
    parse_flag,
    rejected_hit,
    same_website,
    social_false_accepts,
    social_score,
    website_verdict,
)


def claim(text: str, status: str = "verified", field: str = "product", quote: str | None = None):
    return FoundClaim(field, text, status, (quote or text,))  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("expected", "found", "same"),
    [
        ("https://www.acme.com/", "https://acme.com/home", True),
        ("https://ACME.com", "http://www.acme.com", True),
        ("https://acme.com/", "https://shop.acme.com/", True),
        ("https://acme.com/", "https://evil-acme.com/", False),
        ("https://acme.com/", "https://acme.co/", False),
    ],
)
def test_same_website(expected: str, found: str, same: bool) -> None:
    assert same_website(expected, found) is same


@pytest.mark.parametrize(
    ("expected", "outcome", "found", "verdict"),
    [
        ("https://acme.com/", "confirmed", "https://www.acme.com/", "correct"),
        ("https://acme.com/", "review", "https://www.acme.com/", "review"),
        ("https://acme.com/", "confirmed", "https://acme-blog.com/", "wrong"),
        ("https://acme.com/", "missing", None, "missed"),
        (None, "missing", None, "correct"),
        (None, "review", "https://namesake.com/", "wrong"),
    ],
)
def test_website_verdict(expected: str | None, outcome: str, found: str | None, verdict: str):
    assert website_verdict(expected, outcome, found) == verdict


def test_social_matches_profiles_not_spellings() -> None:
    score = social_score(
        [
            "https://www.instagram.com/AcmeJewels/",
            "https://facebook.com/acmejewels",
            "https://www.youtube.com/@acme",
        ],
        [
            "https://instagram.com/acmejewels",
            "https://m.facebook.com/acmejewels/",
            "https://www.instagram.com/someone.else/",
            "https://acme.com/not-a-profile",
        ],
    )
    assert (score.hits, score.found, score.expected) == (2, 3, 3)
    assert score.precision == pytest.approx(2 / 3)
    assert score.recall == pytest.approx(2 / 3)


def test_social_rates_are_none_without_profiles() -> None:
    score = social_score([], [])
    assert score.precision is None
    assert score.recall is None
    assert (score + social_score(["https://x.com/acme"], [])).recall == 0.0


def test_flags_are_parsed_and_checked() -> None:
    assert parse_flag("Lab_Grown") == ("lab_grown", None)
    assert parse_flag("business_model = wholesale") == ("business_model", "wholesale")
    assert parse_flag("sells lab-grown diamonds") is None
    assert fact_problem("business_model=online") == (
        "business_model must be one of wholesale, retail, both"
    )
    assert fact_problem("colour=blue") is not None
    assert fact_problem("ok") == "too short to match"
    assert fact_problem("bridal focus") is None


def test_fact_found_by_fuzzy_text() -> None:
    claims = [claim("Sells certified loose lab grown diamonds to jewelers.")]
    match = match_fact("sells loose lab-grown diamonds", claims)
    assert match.found
    assert (match.status, match.how) == ("verified", "text")
    assert match.score >= 80


def test_fact_found_by_jewelry_flag_when_wording_differs() -> None:
    # "solitaires" is a bridal keyword in app.research.jewelry, so "bridal focus" is found
    claims = [claim("Specializes in diamond solitaires and halo designs.")]
    match = match_fact("bridal focus", claims)
    assert (match.status, match.how) == ("verified", "flag")
    assert fact_topics("bridal focus") == {"bridal"}


def test_fact_with_two_topics_needs_both() -> None:
    claims = [claim("We sell wholesale to the trade.", field="b2b_terms")]
    assert not match_fact("wholesale and retail showrooms", claims).found
    claims.append(claim("Visit our showroom in Austin.", field="location"))
    assert match_fact("wholesale and retail showrooms", claims).found


def test_named_flags() -> None:
    claims = [
        claim("Grows CVD diamonds.", quote="we grow CVD diamonds"),
        claim("Rings are priced from $1,800 to $4,000.", field="price"),
    ]
    assert match_fact("lab_grown", claims).how == "flag"
    assert match_fact("diamond_type=lab_grown", claims).found
    assert not match_fact("diamond_type=both", claims).found
    assert match_fact("price_tier=mid", claims).found
    assert not match_fact("watches", claims).found


def test_inferred_claims_count_separately_and_unverified_never() -> None:
    inferred = [claim("Sells loose lab-grown diamonds.", status="inferred")]
    assert match_fact("loose lab-grown diamonds", inferred).status == "inferred"
    unverified = [claim("Sells loose lab-grown diamonds.", status="unverified")]
    assert not match_fact("loose lab-grown diamonds", unverified).found
    unquoted = [FoundClaim("product", "Sells loose lab-grown diamonds.", "verified", ())]
    assert not match_fact("loose lab-grown diamonds", unquoted).found


def test_missed_fact_reports_its_best_score() -> None:
    match = match_fact("sells luxury watches", [claim("Designs engagement rings.")])
    assert not match.found
    assert 0 <= match.score < 80


def test_json_validity_ignores_errors_and_refusals() -> None:
    stats = CallStats()
    for status in ("ok", "ok", "ok", "invalid", "error", "refused"):
        stats.add(status, Decimal("0.5"), 100)
    assert stats.json_valid_rate == 0.75
    assert (stats.calls, stats.error, stats.refused) == (6, 1, 1)
    assert stats.cost_inr == Decimal(3)
    assert CallStats().json_valid_rate is None


# --- Golden file ------------------------------------------------------------------------------


def template() -> dict[str, Any]:
    return json.loads(TEMPLATE.read_text(encoding="utf-8"))


def test_template_is_valid_and_maps_like_intake() -> None:
    companies = parse_golden(template())
    assert [c.id for c in companies] == [
        "fake-aurora-lab",
        "fake-bellmont-bridal",
        "fake-cobalt-finch",
    ]
    aurora, bellmont, cobalt = (c.research_input() for c in companies)
    assert aurora.business_domain == "auroralabdiamonds.test"
    assert aurora.company_key == "aurora lab diamonds"
    assert aurora.country == "US"
    assert bellmont.business_domain is None
    assert cobalt.business_domain is None  # free mail is not a business domain
    assert cobalt.country == "HK"
    assert companies[2].expected_website is None


def test_supplied_website_is_the_domain() -> None:
    data = template()
    data["companies"][0]["input"]["website"] = "https://www.aurora-alt.test/home"
    item = parse_golden(data)[0].research_input()
    assert (item.supplied_url, item.business_domain) == (
        "https://www.aurora-alt.test/home",
        "aurora-alt.test",
    )


Change = Callable[[dict[str, Any]], object]
BAD_ROWS: list[tuple[Change, str]] = [
    (lambda c: c["input"].update(contact_person="Jane Doe"), "unknown key(s) contact_person"),
    (lambda c: c["input"].update(phone="+1 212 555 0100"), "unknown key(s) phone"),
    (lambda c: c["input"].update(email_domain="jane@acme.com"), "part after '@' only"),
    (
        lambda c: c["expected"]["social"].append("https://www.linkedin.com/in/jane-doe"),
        "personal profile",
    ),
    (lambda c: c["expected"]["social"].append("https://acme.com/"), "not a social profile"),
    (lambda c: c["expected"]["facts"].append("diamond_type=moissanite"), "diamond_type must"),
    (lambda c: c["expected"].pop("website"), "expected.website is required"),
    (lambda c: c["input"].update(country="Atlantis"), "not recognized"),
    (lambda c: c["expected"].update(website="acme.com"), "must start with https://"),
]


@pytest.mark.parametrize(("change", "message"), BAD_ROWS)
def test_golden_file_rejects(change: Change, message: str) -> None:
    data = template()
    change(data["companies"][0])
    with pytest.raises(GoldenError, match=message.replace("(", r"\(").replace(")", r"\)")):
        parse_golden(data)


def test_golden_ids_are_unique() -> None:
    data = template()
    data["companies"].append(copy.deepcopy(data["companies"][0]))
    with pytest.raises(GoldenError, match="used twice"):
        parse_golden(data)


def test_compare_marks_better_and_worse() -> None:
    before = {"website_accuracy": 0.8, "cost_inr_per_company": 4.0, "claims": 10, "label": "x"}
    now = {"website_accuracy": 0.7, "cost_inr_per_company": 2.0, "claims": 12, "label": "y"}
    lines = {line.split()[0]: line for line in compare(now, before).splitlines()[1:]}
    assert lines["website_accuracy"].endswith("WORSE")
    assert lines["cost_inr_per_company"].endswith("better")
    assert lines["claims"].endswith("changed")
    assert "label" not in lines


def test_ruled_out_sites_and_profiles_count_as_mistakes() -> None:
    """D73: a site or profile a person rejected in Review must not be accepted again."""
    rejected = ("https://www.namesake-jewelers.com/",)
    assert rejected_hit(rejected, "confirmed", "https://namesake-jewelers.com/about")
    assert not rejected_hit(rejected, "review", "https://namesake-jewelers.com/")  # Review decides
    assert not rejected_hit(rejected, "confirmed", "https://the-right-one.com/")
    assert not rejected_hit((), "confirmed", "https://anything.com/")
    wrong = ["https://www.instagram.com/partnerbrand/"]
    assert social_false_accepts(wrong, ["https://instagram.com/PartnerBrand"]) == 1
    assert social_false_accepts(wrong, ["https://instagram.com/ourshop"]) == 0


def test_golden_takes_ruled_out_answers_and_checks_them() -> None:
    data = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    data["companies"][0]["expected"]["not_website"] = ["https://wrong.test/"]
    data["companies"][0]["expected"]["not_social"] = ["https://www.instagram.com/someoneelse/"]
    [first, *_] = parse_golden(data)
    assert first.not_website == ("https://wrong.test/",)
    assert first.not_social == ("https://www.instagram.com/someoneelse/",)
    data["companies"][0]["expected"]["not_website"] = ["wrong.test"]
    with pytest.raises(GoldenError, match="not_website"):
        parse_golden(data)
