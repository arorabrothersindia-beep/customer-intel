"""Golden-set file: hand-labelled companies the eval scores the pipeline against.

Company facts only. A golden file never holds contact people, phone numbers or email
addresses: the loader rejects unknown keys, and an email domain with an "@" in it.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from app.intake.normalize import company_key, is_free_mail, normalize_country
from app.research.inputs import ResearchInput
from app.social.urls import parse_profile
from tests.eval.scoring import fact_problem

GOLDEN_VERSION = 1
_TOP_KEYS = {"version", "companies", "about"}
_COMPANY_KEYS = {"id", "input", "expected", "notes"}
_INPUT_KEYS = {"company_name", "city", "region", "country", "email_domain", "website"}
_EXPECTED_KEYS = {"website", "social", "facts", "not_website", "not_social"}


class GoldenError(ValueError):
    """The golden file is not valid; the message lists every problem found."""


@dataclass(frozen=True, slots=True)
class GoldenCompany:
    id: str
    company_name: str
    city: str | None
    region: str | None
    country: str | None  # ISO 3166-1 alpha-2, as intake stores it
    email_domain: str | None  # the part after "@" only
    website: str | None  # a website already on file in the ERP, if any
    expected_website: str | None  # None: the company has no website of its own
    expected_social: tuple[str, ...]
    expected_facts: tuple[str, ...]
    # Answers a person ruled out (D73): sites and profiles that are not this company's.
    not_website: tuple[str, ...] = ()
    not_social: tuple[str, ...] = ()

    def research_input(self) -> ResearchInput:
        """What the worker would know about this row (intake rules: free mail is no domain)."""
        domain = None
        if self.website:
            domain = (urlsplit(self.website).hostname or "").removeprefix("www.") or None
        elif self.email_domain and not is_free_mail(self.email_domain):
            domain = self.email_domain
        return ResearchInput(
            company_name=self.company_name,
            company_key=company_key(self.company_name),
            city=self.city,
            country=self.country,
            supplied_url=self.website,
            business_domain=domain,
            region=self.region,
        )


def load_golden(path: Path) -> list[GoldenCompany]:
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GoldenError(f"{path}: {exc}") from exc
    return parse_golden(data)


def parse_golden(data: object) -> list[GoldenCompany]:
    problems: list[str] = []
    if not isinstance(data, dict):
        raise GoldenError("The file must hold one JSON object with a 'companies' list")
    top = cast(dict[str, Any], data)
    _unknown(top, _TOP_KEYS, "file", problems)
    if top.get("version") != GOLDEN_VERSION:
        problems.append(f"file: 'version' must be {GOLDEN_VERSION}")
    rows: object = top.get("companies")
    if not isinstance(rows, list) or not rows:
        raise GoldenError("\n".join([*problems, "file: 'companies' must be a non-empty list"]))
    companies: list[GoldenCompany] = []
    seen: set[str] = set()
    for number, row in enumerate(cast(list[object], rows), start=1):
        company = _company(row, number, problems)
        if company is None:
            continue
        if company.id in seen:
            problems.append(f"{company.id}: id is used twice")
        seen.add(company.id)
        companies.append(company)
    if problems:
        raise GoldenError("\n".join(problems))
    return companies


def _company(row: object, number: int, problems: list[str]) -> GoldenCompany | None:
    if not isinstance(row, dict):
        problems.append(f"company #{number}: must be an object")
        return None
    item = cast(dict[str, Any], row)
    where = str(item.get("id") or f"company #{number}")
    _unknown(item, _COMPANY_KEYS, where, problems)
    raw_input: object = item.get("input")
    raw_expected: object = item.get("expected")
    if not isinstance(raw_input, dict) or not isinstance(raw_expected, dict):
        problems.append(f"{where}: needs an 'input' and an 'expected' object")
        return None
    given = cast(dict[str, Any], raw_input)
    expected = cast(dict[str, Any], raw_expected)
    _unknown(given, _INPUT_KEYS, f"{where} input", problems)
    _unknown(expected, _EXPECTED_KEYS, f"{where} expected", problems)

    ident = _text(item, "id", where, problems)
    name = _text(given, "company_name", where, problems)
    country_text = _text(given, "country", where, problems)
    country = normalize_country(country_text)
    if country_text and country is None:
        problems.append(f"{where}: country {country_text!r} is not recognized")
    domain = _text(given, "email_domain", where, problems)
    if domain is not None:
        domain = domain.casefold().strip(".")
        if "@" in domain or "." not in domain or " " in domain:
            problems.append(f"{where}: email_domain is the part after '@' only, e.g. acme.com")
    website = _url(given, "website", where, problems)
    expected_website = _url(expected, "website", where, problems)
    if "website" not in expected:
        problems.append(f"{where}: expected.website is required (null if it has no website)")

    social = _texts(expected, "social", where, problems)
    for url in social:
        ref = parse_profile(url)
        if ref is None:
            problems.append(f"{where}: {url!r} is not a social profile URL the app recognizes")
        elif ref.personal:
            problems.append(f"{where}: {url!r} is a personal profile; list company pages only")
    facts = _texts(expected, "facts", where, problems)
    not_website = _texts(expected, "not_website", where, problems)
    for url in not_website:
        if urlsplit(url).scheme not in ("http", "https"):
            problems.append(f"{where}: not_website {url!r} must start with https:// or http://")
    not_social = _texts(expected, "not_social", where, problems)
    for url in not_social:
        if parse_profile(url) is None:
            problems.append(f"{where}: {url!r} is not a social profile URL the app recognizes")
    for fact in facts:
        if problem := fact_problem(fact):
            problems.append(f"{where}: fact {fact!r}: {problem}")
    if ident is None or name is None:
        if name is None:
            problems.append(f"{where}: input.company_name is required")
        if ident is None:
            problems.append(f"{where}: id is required")
        return None
    return GoldenCompany(
        id=ident,
        company_name=name,
        city=_text(given, "city", where, problems),
        region=_text(given, "region", where, problems),
        country=country,
        email_domain=domain,
        website=website,
        expected_website=expected_website,
        expected_social=tuple(social),
        expected_facts=tuple(facts),
        not_website=tuple(not_website),
        not_social=tuple(not_social),
    )


def _unknown(item: dict[str, Any], allowed: set[str], where: str, problems: list[str]) -> None:
    extra = sorted(set(item) - allowed)
    if extra:
        problems.append(
            f"{where}: unknown key(s) {', '.join(extra)} (allowed: {', '.join(sorted(allowed))})"
        )


def _text(item: dict[str, Any], key: str, where: str, problems: list[str]) -> str | None:
    value: object = item.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        problems.append(f"{where}: {key} must be text or null")
        return None
    return value.strip() or None


def _url(item: dict[str, Any], key: str, where: str, problems: list[str]) -> str | None:
    value = _text(item, key, where, problems)
    if value is not None and urlsplit(value).scheme not in ("http", "https"):
        problems.append(f"{where}: {key} must start with https:// or http://")
        return None
    return value


def _texts(item: dict[str, Any], key: str, where: str, problems: list[str]) -> list[str]:
    value: object = item.get(key, [])
    if not isinstance(value, list) or not all(
        isinstance(v, str) and v.strip() for v in cast(list[object], value)
    ):
        problems.append(f"{where}: {key} must be a list of non-empty texts")
        return []
    return [v.strip() for v in cast(list[str], value)]
