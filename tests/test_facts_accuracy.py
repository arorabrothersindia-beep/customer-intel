"""Fact and pitch accuracy (D73): the verbatim quote check, the sensitive filter, negated
keywords, engagement from every source, and citations that must say what the line says."""

from types import SimpleNamespace

from app.reports.generate import build_prompt, citation_supported
from app.research.analyze import _engagement, is_sensitive, quote_found  # pyright: ignore[reportPrivateUsage]
from app.research.jewelry import jewelry_profile
from app.research.profile_types import Evidenced

PAGE = (
    "Harbour Gems​ supplies earring sets and loose lab-grown diamonds to retailers. "
    "Our showroom on 47th Street opened in 1998 and serves the trade six days a week. "
    "Small fancies (baguettes, tapers, ...)."
)


def test_quotes_match_whole_words_and_ignore_invisible_characters() -> None:
    assert quote_found("Harbour Gems supplies earring sets", PAGE)  # zero-width space ignored
    assert not quote_found("ring sets and loose", PAGE)  # only inside "earring"
    assert quote_found("Small fancies (baguettes, tapers, ...).", PAGE)  # a literal "..."


def test_a_shortened_quote_needs_every_part_in_order_and_close() -> None:
    assert quote_found("Our showroom on 47th Street ... serves the trade", PAGE)
    assert not quote_found("serves the trade ... Our showroom on 47th Street", PAGE)
    assert not quote_found("Our showroom ... six", PAGE)  # a part too short to prove anything


def test_the_company_name_protects_in_any_case() -> None:
    assert not is_sensitive("Jain Jewellers sells bridal sets", "JAIN JEWELLERS")
    assert is_sensitive("The owner is Jain and runs the store", None)


def test_a_negated_keyword_raises_no_flag() -> None:
    def flags(text: str) -> bool:
        item = Evidenced(value=text, status="verified", source_url=None, snippet=None)
        return bool(jewelry_profile([("product", item)]).lab_grown)

    assert flags("We sell lab-grown diamonds")
    assert not flags("We do not sell lab-grown diamonds")
    assert not flags("Natural stones only, no lab grown")
    assert flags("No minimum order on lab-grown diamonds")  # "no" belongs to another phrase


def test_engagement_reads_every_source_naming() -> None:
    assert _engagement({"likes": 10, "comments": 2}) == 12
    assert _engagement({"like_count": 7, "comment_count": 1, "view_count": 900}) == 8
    assert _engagement({}) == 0


def test_a_line_about_them_must_share_words_with_its_web_facts() -> None:
    fact = ["The business sells loose diamonds and engagement rings."]
    assert citation_supported("You sell loose diamonds, so we can quote parcels.", fact, None)
    assert not citation_supported("Your watch repair service is busy.", fact, None)
    assert citation_supported("How do you source watches?", fact, None)  # a question
    assert citation_supported("We supply IGI-certified stones.", fact, None)  # about us
    assert citation_supported("Your watch repair service is busy.", [], None)  # record only


def test_the_product_profile_comes_before_the_facts() -> None:
    profile = SimpleNamespace(
        offering="Lab-grown diamonds", segments="Jewellers", proof_points="",
        products=[{"ref": "LGD-1", "name": "Melee", "description": "Small stones"}],
    )  # fmt: skip
    claim = SimpleNamespace(
        status="verified", field="products", text="Sells bridal sets.", stale=True
    )
    prompt = build_prompt({"C1": claim}, profile)  # pyright: ignore[reportArgumentType]
    assert prompt.index("<product_profile>") < prompt.index("<customer_facts>")
    assert "C1 [verified] (products) (older than 6 months) Sells bridal sets." in prompt
