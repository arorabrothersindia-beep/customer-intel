"""ERP export cleaning (pipeline step 0+1): names, emails, segments, dates, missing data."""

import datetime as dt

import pytest

from app.intake.erp import clean_name, normalize_segment, parse_date, region_of, split_emails
from app.intake.mapping import apply_mapping
from app.intake.normalize import normalize_country, normalize_phone
from app.intake.parse import Table
from app.intake.quality import clean_row, postcode_of
from app.intake.records import CanonicalField, MappedRow


def _row(**values: str) -> MappedRow:
    fields: dict[CanonicalField, str] = {}
    for key, value in values.items():
        fields[key] = value  # pyright: ignore[reportArgumentType]  # test keys are canonical
    return MappedRow(row_number=2, values=fields)


@pytest.mark.parametrize(
    ("raw", "legal", "trading", "search"),
    [
        ("9066 - 3808 QUEBEC INC. DBA SIGNATURE 801", "3808 QUEBEC INC", "SIGNATURE 801",
         "SIGNATURE 801"),
        ("1/EXIMCO", "EXIMCO", "EXIMCO", "EXIMCO"),
        ("1 JUANH", "1 JUANH", "1 JUANH", "1 JUANH"),  # a number and a space may be the name
        ("47 DDC", "47 DDC", "47 DDC", "47 DDC"),
        ("77 DIAMONDS LTD", "77 DIAMONDS LTD", "77 DIAMONDS LTD", "77 DIAMONDS"),
        ("3G Co.", "3G Co", "3G Co", "3G"),
        ("651 LIBERTY AVE LLC", "651 LIBERTY AVE LLC", "651 LIBERTY AVE LLC", "651 LIBERTY AVE"),
        ("ACME GEMS LTD T/A ROSE & CO", "ACME GEMS LTD", "ROSE & CO", "ROSE & CO"),
        ("1-800-LOOSE DIAMONDS", "1-800-LOOSE DIAMONDS", "1-800-LOOSE DIAMONDS",
         "1-800-LOOSE DIAMONDS"),
    ],
)  # fmt: skip
def test_clean_name(raw: str, legal: str, trading: str, search: str) -> None:
    name = clean_name(raw)
    assert name is not None
    assert (name.legal_name, name.trading_name, name.search_name) == (legal, trading, search)


def test_clean_name_of_blank_is_none() -> None:
    assert clean_name("  ") is None


def test_split_emails_lowercases_and_dedupes() -> None:
    assert split_emails("A@X.com; b@y.com ,a@x.com\n<c@z.com>") == ["a@x.com", "b@y.com", "c@z.com"]
    assert split_emails(None) == []


def test_business_email_is_primary_and_personal_ones_are_flagged() -> None:
    record = clean_row(
        _row(company_name="77 DIAMONDS", email="owner@gmail.com; Sales@77Diamonds.com")
    )
    assert record.emails == ["sales@77diamonds.com", "owner@gmail.com"]
    assert record.email_domain == "77diamonds.com"
    assert record.is_free_mail is False
    assert record.business_domain == "77diamonds.com"


@pytest.mark.parametrize("domain", ["gmail.com", "yahoo.com", "hotmail.com", "icloud.com"])
def test_personal_only_email_gives_no_business_domain(domain: str) -> None:
    record = clean_row(_row(company_name="Northlight Jewelers", email=f"owner@{domain}"))
    assert record.is_free_mail is True
    assert record.business_domain is None  # resolved by search instead
    assert "FREE_MAIL_NO_WEBSITE" in {issue.code for issue in record.issues}


def test_one_bad_address_keeps_the_good_ones() -> None:
    record = clean_row(_row(company_name="Acme", email="broken@; info@acmegems.com"))
    assert record.emails == ["info@acmegems.com"]
    assert "INVALID_EMAIL" in {issue.code for issue in record.issues}


def test_country_and_phone() -> None:
    assert normalize_country("ENGLAND") == "GB"
    assert normalize_country("USA") == "US"
    assert normalize_country("Hong Kong") == "HK"
    assert normalize_phone("212-221-4400", "US") == ("+12122214400", None)
    assert normalize_phone("020 7946 0000", "GB")[0] == "+442079460000"
    assert normalize_phone("12", "US")[1] == "INVALID_PHONE"


@pytest.mark.parametrize(
    ("raw", "label", "kind"),
    [
        ("Overseas.", "Overseas", "overseas"),
        ("Wholesalers.", "Wholesalers", "wholesaler"),
        ("local retailers", "Local Retailers", "retailer"),
        ("Etailers", "Etailers", "etailer"),
        ("Distributors.", "Distributors", "other"),
        ("", None, None),
    ],
)
def test_segment_trailing_dot_and_case(raw: str, label: str | None, kind: str | None) -> None:
    assert normalize_segment(raw) == (label, kind)


def test_dates() -> None:
    assert parse_date("2022-05-05 11:51:59.962000") == dt.date(2022, 5, 5)
    assert parse_date("45000") == dt.date(2023, 3, 15)  # Excel serial
    assert parse_date("not a date") is None
    record = clean_row(_row(company_name="Acme", created_on="someday", last_sale="2024-01-09"))
    assert record.created_on is None
    assert record.last_sale_on == dt.date(2024, 1, 9)
    assert "INVALID_DATE" in {issue.code for issue in record.issues}


def test_empty_rows_are_rejected_not_imported() -> None:
    table = Table(
        headers=["A/c ID", "Name", "Segment"],
        rows=[(2, ["", "", ""]), (3, ["X1", "", "Overseas."]), (4, ["X2", "ACME", ""])],
    )
    accepted, rejected = apply_mapping(
        table, {"A/c ID": "external_ref", "Name": "company_name", "Segment": "segment"}
    )
    assert [row.row_number for row in accepted] == [4]
    assert [row.row_number for row in rejected] == [2, 3]


def test_missing_data_suggestions() -> None:
    record = clean_row(_row(company_name="Acme", country="USA", address="12 Elm Road"))
    codes = {issue.code for issue in record.issues}
    assert {"MISSING_EMAIL", "MISSING_PHONE", "MISSING_CONTACT", "MISSING_POSTCODE"} <= codes
    assert all("Acme" not in issue.suggestion for issue in record.issues)  # no values echoed


def test_postcodes() -> None:
    assert postcode_of("48 W 47th St, NY, 10036") == "10036"
    assert postcode_of("1 Main, ON, M5V 3L9") == "M5V3L9"
    assert postcode_of("Hatton Garden, London, EC1N 8DX") == "EC1N8DX"
    assert postcode_of("Unit 5, Harbour Tower, Kowloon") is None
    assert postcode_of("12 ELM ROAD, CT, 6443", "US") == "06443"  # Excel dropped the zero


def test_region_comes_from_the_state_before_the_zip() -> None:
    assert region_of("48 W 47TH ST, SUITE 1210, NY, 10036", "US") == "NY"
    assert region_of("12 ELM ROAD, CT, 6443", "US") == "CT"
    assert region_of("1 Main, ON, M5V 3L9", "CA") == "ON"
    assert region_of("Unit 5, Harbour Tower, Kowloon", "HK") is None
    record = clean_row(_row(company_name="Acme", country="USA", address="1 Main St, NJ, 07030"))
    assert record.region == "NJ"
