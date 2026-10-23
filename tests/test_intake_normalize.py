import pytest

from app.intake.normalize import (
    clean_text,
    company_key,
    is_free_mail,
    normalize_country,
    normalize_email,
    normalize_phone,
    normalize_website,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("  Acme \t Jewels ", "Acme Jewels"), ("N/A", None), ("-", None), ("", None), (None, None)],
)
def test_clean_text(raw: str | None, expected: str | None) -> None:
    assert clean_text(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("USA", "US"), ("United States", "US"), ("us", "US"), ("UK", "GB"), ("England", "GB"),
        ("United Kingdom", "GB"), ("IND", "IN"), ("India", "IN"), ("in", "IN"), ("UAE", "AE"),
        ("Atlantis", None), (None, None),
    ],
)  # fmt: skip
def test_normalize_country(raw: str | None, expected: str | None) -> None:
    assert normalize_country(raw) == expected


@pytest.mark.parametrize(
    ("raw", "country", "expected"),
    [
        ("(415) 555-2671", "US", ("+14155552671", None)),
        ("020 7946 0958", "GB", ("+442079460958", None)),
        ("098765 43210", "IN", ("+919876543210", None)),
        ("+91 98765 43210", None, ("+919876543210", None)),
        ("0091 98765 43210", None, ("+919876543210", None)),
        ("98765 43210", None, (None, "PHONE_NEEDS_COUNTRY")),
        ("12345", "US", (None, "INVALID_PHONE")),
        ("call me", "US", (None, "INVALID_PHONE")),
        ("", "US", (None, None)),
    ],
)
def test_normalize_phone(
    raw: str, country: str | None, expected: tuple[str | None, str | None]
) -> None:
    assert normalize_phone(raw, country) == expected


def test_normalize_email_lowercases_and_extracts_domain() -> None:
    assert normalize_email(" Buyer@Acme-Jewels.COM ") == (
        "buyer@acme-jewels.com",
        "acme-jewels.com",
        None,
    )


@pytest.mark.parametrize("raw", ["not-an-email", "a@b", "a@@b.com", "a b@c.com"])
def test_normalize_email_invalid(raw: str) -> None:
    assert normalize_email(raw) == (None, None, "INVALID_EMAIL")


def test_free_mail() -> None:
    assert is_free_mail("gmail.com")
    assert is_free_mail("Rediffmail.com")
    assert not is_free_mail("acme-jewels.com")
    assert not is_free_mail(None)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("www.Acme-Jewels.com", ("https://acme-jewels.com", "acme-jewels.com", None)),
        ("http://acme.co.uk/shop/", ("http://acme.co.uk/shop", "acme.co.uk", None)),
        ("https://WWW.acme.in", ("https://acme.in", "acme.in", None)),
        ("buyer@acme.com", (None, None, "INVALID_WEBSITE")),
        ("ftp://acme.com", (None, None, "INVALID_WEBSITE")),
        ("localhost", (None, None, "INVALID_WEBSITE")),
        ("http://10.0.0.1", (None, None, "INVALID_WEBSITE")),
        ("not a site", (None, None, "INVALID_WEBSITE")),
    ],
)
def test_normalize_website(raw: str, expected: tuple[str | None, str | None, str | None]) -> None:
    assert normalize_website(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Acme Jewels Pvt. Ltd.", "acme jewels"),
        ("ACME JEWELS PRIVATE LIMITED", "acme jewels"),
        ("Acme Jewels, LLC", "acme jewels"),
        ("The Diamond Co.", "diamond"),
        ("Smith & Sons Inc", "smith and sons"),
        ("Café Brillant GmbH", "cafe brillant"),
        ("Limited", "limited"),
        (None, None),
    ],
)
def test_company_key(raw: str | None, expected: str | None) -> None:
    assert company_key(raw) == expected
