from app.intake.dedupe import MatchKeys, find_duplicates, keys_for_record
from app.intake.quality import clean_row
from app.intake.records import CanonicalField, MappedRow
from app.pii.crypto import PiiCipher


def _keys(cipher: PiiCipher, row_number: int, **values: str) -> MatchKeys:
    typed: dict[CanonicalField, str] = values  # pyright: ignore[reportAssignmentType]
    return keys_for_record(clean_row(MappedRow(row_number, typed)), cipher)


Pairs = dict[tuple[str, str], tuple[str, ...]]


def _pairs(new: list[MatchKeys], existing: list[MatchKeys] | None = None) -> Pairs:
    return {(c.a, c.b): c.reasons for c in find_duplicates(new, existing or [])}


def _existing(ref: str, email_bidx: str) -> MatchKeys:
    return MatchKeys(ref, True, email_bidx, None, "acme.com", "acme", None, "US")


def test_same_email_and_phone_in_file(cipher: PiiCipher) -> None:
    rows = [
        _keys(cipher, 2, company_name="Acme", email="Jane@AcmeJewels.com", phone="+1 415 555 2671"),
        _keys(
            cipher,
            3,
            company_name="ACME Inc",
            email="jane@acmejewels.com",
            phone="(415) 555-2671",
            country="US",
        ),
    ]

    assert _pairs(rows) == {("row:2", "row:3"): ("domain", "email", "phone")}


def test_free_mail_domain_is_not_a_match(cipher: PiiCipher) -> None:
    rows = [
        _keys(cipher, 2, company_name="Acme", email="a@gmail.com"),
        _keys(cipher, 3, company_name="Beta", email="b@gmail.com"),
    ]

    assert _pairs(rows) == {}


def test_fuzzy_name_requires_same_city(cipher: PiiCipher) -> None:
    rows = [
        _keys(cipher, 2, company_name="Shree Ganesh Jewellers Pvt Ltd", city="Surat", country="IN"),
        _keys(cipher, 3, company_name="Shree Ganesh Jewellers", city="surat", country="India"),
        _keys(cipher, 4, company_name="Shree Ganesh Jewellers", city="Mumbai", country="IN"),
        _keys(cipher, 5, company_name="Shree Ganesh Gems", city="Surat", country="IN"),
    ]

    assert _pairs(rows) == {("row:2", "row:3"): ("name+city",)}


def test_matches_against_existing_but_not_existing_to_existing(cipher: PiiCipher) -> None:
    email_bidx = cipher.blind_index("email", "jane@acme.com")
    existing = [_existing("cust-1", email_bidx), _existing("cust-2", email_bidx)]
    new = [_keys(cipher, 2, company_name="Acme", email="JANE@acme.com")]

    assert _pairs(new, existing) == {
        ("cust-1", "row:2"): ("domain", "email"),
        ("cust-2", "row:2"): ("domain", "email"),
    }


def test_5000_rows_run_fast(cipher: PiiCipher) -> None:
    import time

    rows = [
        MatchKeys(f"row:{i}", False, None, None, None, f"company {i}", f"city {i % 50}", "IN")
        for i in range(5000)
    ]

    started = time.perf_counter()
    find_duplicates(rows)

    assert time.perf_counter() - started < 5
