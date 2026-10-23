"""Map spreadsheet headers to canonical customer fields."""

import re

from app.intake.parse import Table
from app.intake.records import CANONICAL_FIELDS, CanonicalField, MappedRow, RejectedRow

# Normalized header text -> canonical field. Normalization: lowercase, alphanumerics only.
_SYNONYMS: dict[str, CanonicalField] = {
    **{
        k: "external_ref"
        for k in (
            "id",
            "customerid",
            "custid",
            "customerno",
            "customernumber",
            "accountid",
            "accountno",
            "ref",
            "reference",
            "code",
            "customercode",
            "clientid",
        )
    },
    **{
        k: "company_name"
        for k in (
            "company",
            "companyname",
            "business",
            "businessname",
            "organisation",
            "organization",
            "account",
            "accountname",
            "firm",
            "customer",
            "customername",
            "client",
            "clientname",
            "store",
            "storename",
        )
    },
    **{
        k: "contact_name"
        for k in (
            "name",
            "contact",
            "contactname",
            "contactperson",
            "fullname",
            "person",
            "owner",
            "ownername",
            "firstlastname",
        )
    },
    **{
        k: "phone"
        for k in (
            "phone",
            "phoneno",
            "phonenumber",
            "mobile",
            "mobileno",
            "mobilenumber",
            "cell",
            "cellphone",
            "tel",
            "telephone",
            "whatsapp",
            "whatsappno",
            "contactno",
            "contactnumber",
        )
    },
    **{k: "email" for k in ("email", "emailid", "emailaddress", "mail")},
    **{
        k: "address"
        for k in (
            "address",
            "streetaddress",
            "address1",
            "addressline1",
            "street",
            "fulladdress",
            "billingaddress",
            "shippingaddress",
        )
    },
    **{k: "city" for k in ("city", "town", "locality")},
    **{k: "country" for k in ("country", "countryname", "countrycode", "nation")},
    **{
        k: "website"
        for k in ("website", "web", "websiteurl", "url", "site", "homepage", "domain", "webaddress")
    },
    **{k: "notes" for k in ("notes", "note", "remarks", "comments", "comment", "description")},
}


class MappingError(Exception):
    pass


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.casefold())


def suggest_mapping(headers: list[str]) -> dict[str, CanonicalField | None]:
    """Best-guess field per header; each canonical field is suggested at most once."""
    taken: set[CanonicalField] = set()
    mapping: dict[str, CanonicalField | None] = {}
    for header in headers:
        target = _SYNONYMS.get(_norm(header))
        if target is not None and target not in taken:
            taken.add(target)
            mapping[header] = target
        else:
            mapping[header] = None
    return mapping


def validate_mapping(headers: list[str], mapping: dict[str, CanonicalField | None]) -> None:
    unknown = set(mapping) - set(headers)
    if unknown:
        raise MappingError(f"Mapping names columns not in the file: {sorted(unknown)}")
    targets = [t for t in mapping.values() if t is not None]
    bad = [t for t in targets if t not in CANONICAL_FIELDS]
    if bad:
        raise MappingError(f"Unknown target fields: {sorted(bad)}")
    duplicates = {t for t in targets if targets.count(t) > 1}
    if duplicates:
        raise MappingError(f"Several columns map to the same field: {sorted(duplicates)}")
    if not {"company_name", "email", "website"} & set(targets):
        raise MappingError("Map at least one of company name, email or website")


_IDENTIFYING: tuple[CanonicalField, ...] = (
    "company_name",
    "contact_name",
    "email",
    "phone",
    "website",
)


def apply_mapping(
    table: Table, mapping: dict[str, CanonicalField | None]
) -> tuple[list[MappedRow], list[RejectedRow]]:
    validate_mapping(table.headers, mapping)
    columns: list[tuple[int, CanonicalField]] = [
        (index, target)
        for index, header in enumerate(table.headers)
        if (target := mapping.get(header)) is not None
    ]
    accepted: list[MappedRow] = []
    rejected: list[RejectedRow] = []
    for row_number, cells in table.rows:
        values: dict[CanonicalField, str] = {
            target: cells[index] for index, target in columns if cells[index]
        }
        if not any(values.get(f) for f in _IDENTIFYING):
            rejected.append(
                RejectedRow(row_number, "No company, contact name, email, phone or website")
            )
            continue
        accepted.append(MappedRow(row_number=row_number, values=values))
    return accepted, rejected
