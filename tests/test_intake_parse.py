import io

import pytest
from openpyxl import Workbook

from app.intake.mapping import MappingError, apply_mapping, suggest_mapping
from app.intake.parse import IntakeError, read_table


def _xlsx(rows: list[list[object]]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_csv_with_bom_semicolons_and_blank_rows() -> None:
    data = "﻿Company;Email;Country\nAcme Jewels;a@acme.com;USA\n;;\nBeta;b@beta.co.uk;UK\n"

    table = read_table("list.csv", data.encode("utf-8"), max_rows=10)

    assert table.headers == ["Company", "Email", "Country"]
    assert table.rows == [
        (2, ["Acme Jewels", "a@acme.com", "USA"]),
        (4, ["Beta", "b@beta.co.uk", "UK"]),
    ]


def test_csv_cp1252_fallback() -> None:
    data = "Company,City\nCaf\xe9 Diamonds,Montr\xe9al\n".encode("cp1252")

    table = read_table("list.csv", data, max_rows=10)

    assert table.rows[0][1] == ["Café Diamonds", "Montréal"]


def test_xlsx_numbers_keep_all_digits() -> None:
    data = _xlsx([["Company", "Phone"], ["Acme", 918012345678.0], ["Beta", "+44 20 7946 0958"]])

    table = read_table("list.xlsx", data, max_rows=10)

    assert table.rows[0][1] == ["Acme", "918012345678"]
    assert table.rows[1][1] == ["Beta", "+44 20 7946 0958"]


def test_short_rows_padded_and_trailing_header_blanks_dropped() -> None:
    data = _xlsx([["Company", "Email", None], ["Acme"]])

    table = read_table("list.xlsx", data, max_rows=10)

    assert table.headers == ["Company", "Email"]
    assert table.rows == [(2, ["Acme", ""])]


@pytest.mark.parametrize(
    ("filename", "data", "message"),
    [
        ("list.txt", b"a,b", "csv or .xlsx"),
        ("list.csv", b"\n\n", "empty"),
        ("list.csv", b"Company,company\nA,B\n", "unique"),
        ("list.xlsx", b"not a zip", "readable"),
        ("list.csv", b"Company\n" + b"x\n" * 6, "limit is 5"),
    ],
)
def test_rejected_files(filename: str, data: bytes, message: str) -> None:
    with pytest.raises(IntakeError, match=message):
        read_table(filename, data, max_rows=5)


def test_suggest_mapping_recognizes_common_headers() -> None:
    headers = ["Cust ID", "Company Name", "Contact Person", "Mobile No.", "E-mail", "Website URL",
               "Country", "City", "Remarks", "Ignored Column"]  # fmt: skip

    mapping = suggest_mapping(headers)

    assert mapping == {
        "Cust ID": "external_ref",
        "Company Name": "company_name",
        "Contact Person": "contact_name",
        "Mobile No.": "phone",
        "E-mail": "email",
        "Website URL": "website",
        "Country": "country",
        "City": "city",
        "Remarks": "notes",
        "Ignored Column": None,
    }


def test_suggest_mapping_maps_two_columns_to_one_field_only_where_they_combine() -> None:
    mapping = suggest_mapping(["Website", "URL", "E-mail", "Account's E-mail", "Phone", "Mobile"])

    assert mapping == {
        "Website": "website",
        "URL": None,  # website takes one column
        "E-mail": "email",
        "Account's E-mail": "email",  # emails combine: every address is kept
        "Phone": "phone",
        "Mobile": "phone",
    }


def test_apply_mapping_rejects_rows_without_identifying_fields() -> None:
    table = read_table("l.csv", b"Company,Email,Notes\nAcme,,\n,,only a note\n", max_rows=10)

    accepted, rejected = apply_mapping(
        table, {"Company": "company_name", "Email": "email", "Notes": "notes"}
    )

    assert [row.values for row in accepted] == [{"company_name": "Acme"}]
    assert [(r.row_number, r.reason) for r in rejected] == [
        (3, "No company, contact name, email, phone or website")
    ]


@pytest.mark.parametrize(
    ("mapping", "message"),
    [
        ({"Company": "company_name", "Email": "company_name"}, "same field"),
        ({"Nope": "company_name"}, "not in the file"),
        ({"Company": "notes", "Email": None}, "at least one"),
    ],
)
def test_invalid_mappings(mapping: dict[str, str | None], message: str) -> None:
    table = read_table("l.csv", b"Company,Email\nAcme,a@acme.com\n", max_rows=10)

    with pytest.raises(MappingError, match=message):
        apply_mapping(table, mapping)  # pyright: ignore[reportArgumentType]
