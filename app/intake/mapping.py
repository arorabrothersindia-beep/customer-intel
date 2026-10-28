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
            # Accounting exports: "A/c ID", "A/c No", "Acct ID".
            "acid",
            "acno",
            "acctid",
            "acctno",
            "accountcode",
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
    **{
        k: "email"
        for k in (
            "email",
            "emailid",
            "emailaddress",
            "mail",
            "accountsemail",
            "accountemail",
            "billingemail",
            "email2",
            "otheremail",
        )
    },
    **{k: "segment" for k in ("segment", "customersegment", "customertype", "category")},
    **{k: "created_on" for k in ("datein", "createdon", "created", "customersince", "dateadded")},
    **{
        k: "last_sale"
        for k in ("lastsales", "lastsale", "lastorder", "lastpurchase", "lastinvoice")
    },
    **{k: "lead_status" for k in ("salesrep", "leadstatus", "status")},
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
            # Extra address parts fold into the one address, in column order.
            "address2",
            "addressline2",
            "address3",
            "addressline3",
            "state",
            "province",
            "region",
            "county",
            "zip",
            "zipcode",
            "postcode",
            "postalcode",
            "pincode",
        )
    },
    **{k: "city" for k in ("city", "town", "locality")},
    **{k: "country" for k in ("country", "countryname", "countrycode", "nation")},
    **{
        k: "website"
        for k in ("website", "web", "websiteurl", "url", "site", "homepage", "domain", "webaddress")
    },
    **{
        k: "notes"
        for k in (
            "notes",
            "note",
            "remarks",
            "comments",
            "comment",
            "description",
        )
    },
}

# Fields that may take several columns. Address parts are joined street first, postcode last;
# for phone the first filled column wins (a mobile backs up a missing landline). Every other
# field takes one column.
COMBINABLE: dict[CanonicalField, str | None] = {"address": ", ", "phone": None, "email": "; "}

# Where a recognised address part goes in the joined address; other columns keep file order.
_ADDRESS_PART_ORDER: dict[str, int] = {
    **dict.fromkeys(("address2", "addressline2"), 1),
    **dict.fromkeys(("address3", "addressline3"), 2),
    **dict.fromkeys(("state", "province", "region", "county"), 3),
    **dict.fromkeys(("zip", "zipcode", "postcode", "postalcode", "pincode"), 4),
}

# Headers that name a person. When one is present, it holds the contact, and a bare "Name"
# column is the company unless another column already names it: exports like
# "A/c ID, Name, ..., Contact Person" put the account in "Name".
_PERSON_HEADERS = {
    "contact",
    "contactname",
    "contactperson",
    "person",
    "owner",
    "ownername",
    "fullname",
}


class MappingError(Exception):
    pass


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.casefold())


def suggest_mapping(headers: list[str]) -> dict[str, CanonicalField | None]:
    """Best-guess field per header; each field is suggested at most once, except the
    combinable ones (address parts, a second phone)."""
    normalized = [_norm(h) for h in headers]
    names_company = any(_SYNONYMS.get(n) == "company_name" for n in normalized)
    names_person = any(n in _PERSON_HEADERS for n in normalized)
    taken: set[CanonicalField] = set()
    mapping: dict[str, CanonicalField | None] = {}
    for header, key in zip(headers, normalized, strict=True):
        target = _SYNONYMS.get(key)
        if key == "name" and names_person:
            target = None if names_company else "company_name"
        if target is not None and (target not in taken or target in COMBINABLE):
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
    duplicates = {t for t in targets if targets.count(t) > 1 and t not in COMBINABLE}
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
    columns: list[tuple[int, CanonicalField]] = sorted(
        (
            (index, target)
            for index, header in enumerate(table.headers)
            if (target := mapping.get(header)) is not None
        ),
        key=lambda col: (
            _ADDRESS_PART_ORDER.get(_norm(table.headers[col[0]]), 0) if col[1] == "address" else 0
        ),
    )
    accepted: list[MappedRow] = []
    rejected: list[RejectedRow] = []
    for row_number, cells in table.rows:
        values: dict[CanonicalField, str] = {}
        for index, target in columns:
            cell = cells[index].strip()
            if not cell:
                continue
            if target not in values:
                values[target] = cell
            elif (joiner := COMBINABLE.get(target)) is not None:
                values[target] = f"{values[target]}{joiner}{cell}"
        if not any(values.get(f) for f in _IDENTIFYING):
            rejected.append(
                RejectedRow(row_number, "No company, contact name, email, phone or website")
            )
            continue
        accepted.append(MappedRow(row_number=row_number, values=values))
    return accepted, rejected
