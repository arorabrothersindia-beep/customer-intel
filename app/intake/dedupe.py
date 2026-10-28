"""Duplicate candidates within an upload and against existing customers (FR-4).

Works on match keys only: email and phone arrive as blind indexes, so the same code runs
against database rows whose contact fields stay encrypted. Matches are candidates for review;
nothing is merged here.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations

from rapidfuzz import fuzz

from app.intake.normalize import city_key
from app.intake.quality import postcode_of
from app.intake.records import CleanRecord
from app.pii.crypto import PiiCipher

NAME_SIMILARITY_THRESHOLD = 92.0


@dataclass(frozen=True, slots=True)
class MatchKeys:
    ref: str  # row number for new rows ("row:12") or customer id for existing ones
    is_existing: bool
    email_bidx: str | None
    phone_bidx: str | None
    domain: str | None  # business domain only; free-mail domains must not be passed
    company_key: str | None
    city_key: str | None
    country: str | None
    account_ref: str | None = None  # the file's customer ID
    postcode: str | None = None  # new rows only: the address stays encrypted for stored rows


@dataclass(frozen=True, slots=True)
class DuplicateCandidate:
    a: str
    b: str
    reasons: tuple[str, ...]


def keys_for_record(record: CleanRecord, cipher: PiiCipher, ref: str | None = None) -> MatchKeys:
    return MatchKeys(
        ref=ref or f"row:{record.row_number}",
        is_existing=False,
        email_bidx=cipher.blind_index("email", record.email) if record.email else None,
        phone_bidx=cipher.blind_index("phone", record.phone_e164) if record.phone_e164 else None,
        domain=record.business_domain,
        company_key=record.company_key,
        city_key=city_key(record.city),
        country=record.country,
        account_ref=record.external_ref,
        postcode=postcode_of(record.address, record.country),
    )


def find_duplicates(
    new: Sequence[MatchKeys], existing: Sequence[MatchKeys] = ()
) -> list[DuplicateCandidate]:
    keys = [*new, *existing]
    reasons: dict[tuple[str, str], set[str]] = defaultdict(set)

    def add_pairs(group: Iterable[MatchKeys], reason: str) -> None:
        for left, right in combinations(group, 2):
            if left.is_existing and right.is_existing:
                continue
            pair = (left.ref, right.ref) if left.ref < right.ref else (right.ref, left.ref)
            reasons[pair].add(reason)

    for reason, attr in (
        ("account id", "account_ref"),
        ("email", "email_bidx"),
        ("phone", "phone_bidx"),
        ("domain", "domain"),
    ):
        buckets: dict[str, list[MatchKeys]] = defaultdict(list)
        for key in keys:
            value: str | None = getattr(key, attr)
            if value:
                buckets[value].append(key)
        for group in buckets.values():
            if len(group) > 1:
                add_pairs(group, reason)

    # Fuzzy company name only within the same city (or postcode) and country, so 5,000 rows
    # stay cheap and common names in different places are not flagged.
    for reason, attr in (("name+city", "city_key"), ("name+zip", "postcode")):
        by_place: dict[tuple[str | None, str], list[MatchKeys]] = defaultdict(list)
        for key in keys:
            place: str | None = getattr(key, attr)
            if place and key.company_key:
                by_place[(key.country, place)].append(key)
        for group in by_place.values():
            for left, right in combinations(group, 2):
                similarity = fuzz.token_sort_ratio(left.company_key or "", right.company_key or "")
                if similarity >= NAME_SIMILARITY_THRESHOLD:
                    add_pairs((left, right), reason)

    return [
        DuplicateCandidate(a=a, b=b, reasons=tuple(sorted(found)))
        for (a, b), found in sorted(reasons.items())
    ]
