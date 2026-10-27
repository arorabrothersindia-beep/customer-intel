"""The accounting export Finn's team uploads: account code, company in "Name", a separate
contact person, address in parts, landline plus mobile. Synthetic rows only."""

import io
from collections.abc import Sequence

from openpyxl import Workbook

from app.intake.mapping import apply_mapping, suggest_mapping
from app.intake.parse import read_table
from app.intake.quality import clean_row

HEADERS = ["A/c ID", "Name", "Phone", "Sales Rep.", "E-mail", "Account's E-mail",
           "Contact Person", "City", "State", "ZIP", "Country", "Mobile", "Address1",
           "Address2", "DateIn", "Segment", "Last Sales"]  # fmt: skip

ROWS: list[list[object]] = [
    ["BRIGHTST", "BRIGHTSTONE GEMS LLC", "212-221-4400", "PROSPECT", "SALES@BRIGHTSTONEGEMS.COM",
     "SALES@BRIGHTSTONEGEMS.COM", "ROBIN ALDER", "NEW YORK", "NY", 10036, "USA", "9175550142",
     "48 WEST 47TH STREET\n", "SUITE 1210", "2021-03-02 10:00:00", "Wholesalers",
     "2025-11-20 12:00:00"],
    ["HARBRLUX", "1/HARBOUR LUXE", None, "PROSPECT", None, None, "SAM QUILL", "T.S.T.",
     "KOWLOON", None, "HONG KONG", "+85221110000", "UNIT 5, 9TH FLOOR", "HARBOUR TOWER",
     "2018-06-11 09:00:00", "Overseas.", None],
    ["NORTHLGT", "NORTHLIGHT JEWELERS", "203-555-0181", "PROSPECT", "OWNER@GMAIL.COM", None,
     None, "MADISON", "CT", 6443, "USA", None, "12 ELM ROAD", None, "2022-05-05 11:00:00",
     "Local Retailers", "2024-01-09 15:00:00"],
]  # fmt: skip


def xlsx_bytes(rows: Sequence[Sequence[object]]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    for row in rows:
        sheet.append(list(row))  # pyright: ignore[reportArgumentType]  # openpyxl types cells narrowly
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_the_export_maps_itself() -> None:
    assert suggest_mapping(HEADERS) == {
        "A/c ID": "external_ref",
        "Name": "company_name",  # a Contact Person column exists, so Name is the account
        "Phone": "phone",
        "Sales Rep.": None,
        "E-mail": "email",
        "Account's E-mail": None,
        "Contact Person": "contact_name",
        "City": "city",
        "State": "address",
        "ZIP": "address",
        "Country": "country",
        "Mobile": "phone",
        "Address1": "address",
        "Address2": "address",
        "DateIn": None,
        "Segment": "notes",
        "Last Sales": None,
    }


def test_name_stays_a_person_unless_a_contact_column_names_one() -> None:
    assert suggest_mapping(["Name", "Email"])["Name"] == "contact_name"
    both = suggest_mapping(["Company", "Name", "Contact Person"])
    assert (both["Company"], both["Name"], both["Contact Person"]) == (
        "company_name",
        None,
        "contact_name",
    )  # with both explicit columns, a bare Name is left for the lead to decide


def test_address_parts_join_in_order_and_mobile_backs_up_phone() -> None:
    table = read_table("export.xlsx", xlsx_bytes([HEADERS, *ROWS]), max_rows=10)
    accepted, rejected = apply_mapping(table, suggest_mapping(table.headers))
    assert rejected == []
    first, second, third = (row.values for row in accepted)

    assert first["address"] == "48 WEST 47TH STREET, SUITE 1210, NY, 10036"
    assert first["phone"] == "212-221-4400"  # the landline wins when both are filled
    assert second["address"] == "UNIT 5, 9TH FLOOR, HARBOUR TOWER, KOWLOON"
    assert second["phone"] == "+85221110000"  # no landline: the mobile is used
    assert third["address"] == "12 ELM ROAD, CT, 6443"
    assert third["phone"] == "203-555-0181"


def test_every_row_of_the_export_is_a_researchable_company() -> None:
    table = read_table("export.xlsx", xlsx_bytes([HEADERS, *ROWS]), max_rows=10)
    accepted, _ = apply_mapping(table, suggest_mapping(table.headers))
    records = [clean_row(row) for row in accepted]

    assert [r.kind for r in records] == ["company", "company", "company"]
    assert [r.external_ref for r in records] == ["BRIGHTST", "HARBRLUX", "NORTHLGT"]
    assert [r.contact_name for r in records] == ["ROBIN ALDER", "SAM QUILL", None]
    assert [r.country for r in records] == ["US", "HK", "US"]
    assert records[0].business_domain == "brightstonegems.com"
    assert records[2].business_domain is None  # free mail gives no website to start from
    assert [r.notes for r in records] == ["Wholesalers", "Overseas.", "Local Retailers"]
    assert all(r.is_researchable for r in records)
