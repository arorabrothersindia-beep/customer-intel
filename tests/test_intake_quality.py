from app.intake.quality import clean_row, quality_score
from app.intake.records import CanonicalField, MappedRow


def _row(**values: str) -> MappedRow:
    typed: dict[CanonicalField, str] = values  # pyright: ignore[reportAssignmentType]
    return MappedRow(row_number=2, values=typed)


def _codes(row: MappedRow) -> set[str]:
    return {issue.code for issue in clean_row(row).issues}


def test_complete_record_scores_100_with_no_issues() -> None:
    record = clean_row(
        _row(
            company_name="Acme Jewels LLC",
            contact_name="Jane Roe",
            email="jane@acmejewels.com",
            phone="(415) 555-2671",
            city="San Francisco",
            country="USA",
            website="acmejewels.com",
        )
    )

    assert record.issues == []
    assert quality_score(record) == 100
    assert record.phone_e164 == "+14155552671"
    assert record.country == "US"
    assert record.company_key == "acme jewels"
    assert record.kind == "company"


def test_free_mail_without_website_gets_fix_suggestion() -> None:
    record = clean_row(_row(company_name="Acme", email="acme.jewels@gmail.com", country="India"))

    issue = next(i for i in record.issues if i.code == "FREE_MAIL_NO_WEBSITE")
    assert "ask the customer for their website" in issue.suggestion
    assert record.business_domain is None
    assert record.is_researchable


def test_business_email_domain_counts_toward_website() -> None:
    record = clean_row(_row(company_name="Acme", email="jane@acmejewels.com", country="US"))

    assert record.business_domain == "acmejewels.com"
    assert "MISSING_WEBSITE" not in {i.code for i in record.issues}
    assert quality_score(record) == 25 + 15 + 15 + 15


def test_not_researchable_is_a_blocker() -> None:
    record = clean_row(_row(contact_name="Jane Roe", email="jane@gmail.com", country="UK"))

    blocker = next(i for i in record.issues if i.code == "NOT_RESEARCHABLE")
    assert blocker.severity == "blocker"
    assert record.kind == "individual"
    assert not record.is_researchable


def test_invalid_values_flagged() -> None:
    codes = _codes(
        _row(company_name="Acme", email="nope", phone="12", country="Atlantis", website="x y")
    )

    assert {"INVALID_EMAIL", "PHONE_NEEDS_COUNTRY", "INVALID_COUNTRY", "INVALID_WEBSITE"} <= codes


def test_phone_without_country_needs_country() -> None:
    codes = _codes(_row(company_name="Acme", phone="98765 43210"))

    assert {"PHONE_NEEDS_COUNTRY", "MISSING_COUNTRY"} <= codes


def test_suggestions_never_contain_field_values() -> None:
    values = {
        "company_name": "Zyxw Jewels",
        "contact_name": "Quentin Qwerty",
        "email": "quentin.qwerty@gmail.com",
        "phone": "55501",
        "address": "77 Secret Lane",
        "country": "Narnia",
        "website": "bad site",
    }
    record = clean_row(_row(**values))

    text = " ".join(issue.suggestion for issue in record.issues).casefold()
    assert record.issues
    for value in values.values():
        assert value.casefold() not in text
