"""Ask Culet benchmark (D92): lookup accuracy, answer-validator decisions, live answers.

    python -m tests.eval.chat_eval lookup            # free: matching against this database
    python -m tests.eval.chat_eval validator         # free: labelled tricky model outputs
    python -m tests.eval.chat_eval live --max 40     # paid: real answers, about Rs 0.09 each

Lookup cases are built at run time from the customers on file: exact and lowercase names,
added legal suffixes, part of a name, one-letter typos, "&"/"and", websites typed every way
(bare, https://www., a path, a subdomain), the email, its business domain, the mobile in
several formats, the address, details typed into the wrong field, and made-up customers that
must match no one. Contact details are decrypted in memory only: nothing here writes them
to disk, prints them or puts them in the results, which hold counts and rates only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import statistics
import sys
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import phonenumbers
from sqlalchemy import select

from app.chat.answer import ChatAnswer
from app.chat.lookup import Details, find_customers
from app.config import get_settings
from app.db.session import system_session, tenant_session
from app.intake.normalize import is_free_mail, normalize_website
from app.models import Customer, CustomerPii, Report, Tenant
from app.pii.crypto import PiiCipher, cipher_for, field_context

RESULTS = Path(__file__).resolve().parent / "results"


# --- lookup ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    kind: str
    details: Details
    expected: frozenset[uuid.UUID]  # any of these at the top is right; empty: must match no one


def _plain(cipher: PiiCipher, pii: CustomerPii, field: str) -> str | None:
    token = getattr(pii, f"{field}_enc")
    if token is None:
        return None
    return cipher.decrypt(
        token, context=field_context(str(pii.tenant_id), str(pii.customer_id), field)
    )


def _akey(address: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", address.casefold()).split())


def distinctive(text: str) -> bool:
    from app.chat.lookup import _tokens  # pyright: ignore[reportPrivateUsage]

    return bool(_tokens(text))


def _unused_phone(i: int, on_file: dict[str, set[uuid.UUID]], cipher: PiiCipher) -> str:
    """A valid-looking US number no customer here has (demo data uses 555 numbers)."""
    for n in range(100):
        number = f"+1 646 389 {7300 + i * 100 + n:04d}"
        e164 = number.replace(" ", "")
        if cipher.blind_index("phone", e164) not in on_file:
            return number
    raise RuntimeError("no unused number")


def _typo(word: str) -> str | None:
    if len(word) < 5:
        return None
    i = len(word) // 2
    return word[: i - 1] + word[i] + word[i - 1] + word[i + 1 :]


SUFFIXES = {"inc", "llc", "ltd", "co", "corp", "limited", "pvt", "company"}
FAKE_NAMES = [
    "Zephyr Opal Atelier", "Marigold Facet House", "Quillon Stone Traders", "Brindle Carat Works",
    "Ostrava Pearl Studio", "Velloway Bridal Rings", "Harrowgate Bullion Exchange",
    "Kestrel Mount Settings", "Pemberly Lapidary Guild", "Thistle Lane Engravers",
    "Northcote Gemcraft", "Sablewood Jewel Rooms", "Calloway Prism Supply", "Ardent Bezel Co",
    "Lumen Oak Goldsmiths",
]  # fmt: skip
GENERIC = ["Diamonds Inc", "Gold Jewelers", "Fine Jewelry", "Jewels LLC", "The Diamond Company"]


def lookup_cases(db: Any, cipher: PiiCipher) -> list[Case]:
    customers = list(db.scalars(select(Customer).where(Customer.status != "merged")))
    pii = {p.customer_id: p for p in db.scalars(select(CustomerPii))}
    by_key: dict[str, set[uuid.UUID]] = defaultdict(set)
    by_host: dict[str, set[uuid.UUID]] = defaultdict(set)
    for c in customers:
        if c.company_key:
            by_key[c.company_key].add(c.id)
        for host in (
            c.business_domain,
            normalize_website(c.resolved_website)[1] if c.resolved_website else None,
        ):
            if host:
                by_host[host].add(c.id)
    by_email: dict[str, set[uuid.UUID]] = defaultdict(set)
    by_phone: dict[str, set[uuid.UUID]] = defaultdict(set)
    for p in pii.values():
        if p.email_bidx:
            by_email[p.email_bidx].add(p.customer_id)
        if p.phone_bidx:
            by_phone[p.phone_bidx].add(p.customer_id)

    addresses: dict[str, set[uuid.UUID]] = defaultdict(set)
    for p in pii.values():
        if (a := _plain(cipher, p, "address")) is not None:
            addresses[_akey(a)].add(p.customer_id)

    cases: list[Case] = []
    for c in customers:
        name = c.company_name or ""
        same_name = frozenset(by_key.get(c.company_key or "", {c.id}))
        if name:
            cases.append(Case("name_exact", Details(company=name), same_name))
            cases.append(Case("name_lowercase", Details(company=name.lower()), same_name))
            words = name.split()
            if words and words[-1].strip(".,").casefold() not in SUFFIXES:
                cases.append(Case("name_with_suffix", Details(company=f"{name} LLC"), same_name))
            middle = " ".join(words[1:-1])
            if len(words) >= 3 and distinctive(middle):  # all-generic middles name no one
                cases.append(Case("name_partial", Details(company=middle), same_name))
            longest = max(words, key=len) if words else ""
            if (typo := _typo(longest)) is not None:
                cases.append(
                    Case("name_typo", Details(company=name.replace(longest, typo, 1)), same_name)
                )
            if "&" in name:
                cases.append(Case("name_amp", Details(company=name.replace("&", "and")), same_name))
            elif re.search(r"\band\b", name, re.I):
                cases.append(
                    Case(
                        "name_amp",
                        Details(company=re.sub(r"\band\b", "&", name, flags=re.I)),
                        same_name,
                    )
                )
        host = c.business_domain or (
            normalize_website(c.resolved_website)[1] if c.resolved_website else None
        )
        if host:
            same_site = frozenset(by_host[host])
            cases.append(Case("website_bare", Details(website=host), same_site))
            cases.append(Case("website_full", Details(website=f"https://www.{host}/"), same_site))
            cases.append(
                Case("website_path", Details(website=f"{host}/contact-us?utm_source=x"), same_site)
            )
            cases.append(Case("website_subdomain", Details(website=f"shop.{host}"), same_site))
            cases.append(
                Case("misplaced_site_in_company", Details(company=f"www.{host}"), same_site)
            )
        p = pii.get(c.id)
        if p is None:
            continue
        email = _plain(cipher, p, "email")
        if email and p.email_bidx:
            same_email = frozenset(by_email[p.email_bidx])
            cases.append(Case("email_exact", Details(email=email), same_email))
            cases.append(Case("email_upper", Details(email=email.upper()), same_email))
            cases.append(Case("misplaced_email_in_website", Details(website=email), same_email))
            domain = email.rsplit("@", 1)[-1]
            if not is_free_mail(domain) and domain in by_host:
                cases.append(
                    Case(
                        "email_domain", Details(email=f"sales@{domain}"), frozenset(by_host[domain])
                    )
                )
        phone = _plain(cipher, p, "phone")
        if phone and p.phone_bidx:
            same_phone = frozenset(by_phone[p.phone_bidx])
            try:
                parsed = phonenumbers.parse(phone)
            except phonenumbers.NumberParseException:
                parsed = None
            cases.append(Case("phone_e164", Details(phone=phone), same_phone))
            if parsed is not None:
                national = phonenumbers.format_number(
                    parsed, phonenumbers.PhoneNumberFormat.NATIONAL
                )
                intl = phonenumbers.format_number(
                    parsed, phonenumbers.PhoneNumberFormat.INTERNATIONAL
                )
                cases.append(Case("phone_national", Details(phone=national), same_phone))
                cases.append(Case("phone_international", Details(phone=intl), same_phone))
                cases.append(
                    Case(
                        "phone_digits_only", Details(phone=str(parsed.national_number)), same_phone
                    )
                )
                cases.append(Case("misplaced_phone_in_company", Details(company=intl), same_phone))
        address = _plain(cipher, p, "address")
        if address:
            # Everyone on file at this address is a right answer (shared buildings, duplicates).
            here = frozenset(addresses.get(_akey(address), {c.id}))
            cases.append(Case("address_exact", Details(address=address, country=c.country), here))
            cases.append(Case("address_spacing", Details(address="  " + address.upper().replace(",", " ,") + " ",
                                                          country=c.country), here))  # fmt: skip
    for i, fake in enumerate(FAKE_NAMES):
        cases.append(Case("negative_name", Details(company=fake), frozenset()))
        slug = re.sub(r"[^a-z]", "", fake.casefold())
        cases.append(Case("negative_website", Details(website=f"{slug}.example"), frozenset()))
        cases.append(
            Case("negative_phone", Details(phone=_unused_phone(i, by_phone, cipher)), frozenset())
        )
    for generic in GENERIC:
        cases.append(Case("negative_generic", Details(company=generic), frozenset()))
    return cases


def run_lookup() -> dict[str, Any]:
    settings = get_settings()
    cipher = cipher_for(settings)
    with system_session() as db:
        tenants = [t.id for t in db.scalars(select(Tenant))]
    per_kind: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    latencies: list[float] = []
    for tenant_id in tenants:
        with tenant_session(tenant_id) as db:
            for case in lookup_cases(db, cipher):
                start = time.perf_counter()
                found = find_customers(db, cipher, case.details)
                latencies.append((time.perf_counter() - start) * 1000)
                ids = [m.customer.id for m in found]
                k = per_kind[case.kind]
                if case.expected:
                    k["top1"].append(float(bool(ids) and ids[0] in case.expected))
                    k["recall3"].append(float(any(i in case.expected for i in ids[:3])))
                    k["extra"].append(float(len([i for i in ids if i not in case.expected])))
                else:
                    k["false_positive"].append(float(bool(ids)))
            db.rollback()  # lookups audit address matching; the benchmark leaves no trace
    kinds = {
        kind: {name: round(statistics.mean(v), 3) for name, v in m.items()}
        | {"n": len(next(iter(m.values())))}
        for kind, m in sorted(per_kind.items())
    }
    positives = [v for m in per_kind.values() for v in m.get("top1", [])]
    recall = [v for m in per_kind.values() for v in m.get("recall3", [])]
    negatives = [v for m in per_kind.values() for v in m.get("false_positive", [])]
    return {
        "cases": len(positives) + len(negatives),
        "top1": round(statistics.mean(positives), 3),
        "recall3": round(statistics.mean(recall), 3),
        "false_positive": round(statistics.mean(negatives), 3),
        "ms_mean": round(statistics.mean(latencies), 1),
        "ms_p95": round(sorted(latencies)[int(len(latencies) * 0.95)], 1),
        "by_kind": kinds,
    }


def _main_tenant(db: Any) -> uuid.UUID | None:
    """The tenant with the most researched customers: the real one, not the demo."""
    from sqlalchemy import func

    return db.scalar(
        select(Report.tenant_id).group_by(Report.tenant_id).order_by(func.count().desc()).limit(1)
    )


# --- validator --------------------------------------------------------------------------------


def run_validator() -> dict[str, Any]:
    """Tricky model outputs with the decision a careful reviewer would make, scored."""
    from app.chat.answer import AnswerPart, ChatAnswer, customer_context, validate

    with system_session() as db:
        tenant_id = _main_tenant(db)
    assert tenant_id is not None
    with tenant_session(tenant_id) as db:
        customer = _researched_with_number(db)
        ctx = customer_context(db, customer)
    claims = ctx.claims
    verified = [k for k, c in claims.items() if c.status == "verified" and c.field != "erp"]
    numbered = next(k for k in verified if re.search(r"\d", claims[k].text))
    plain = next(k for k in verified if k != numbered)
    other = next(k for k in verified if k not in (numbered, plain) and not set(
        re.findall(r"[a-z]{4,}", claims[k].text.casefold())) & set(
        re.findall(r"[a-z]{4,}", claims[plain].text.casefold())))  # fmt: skip
    inferred = next((k for k, c in claims.items() if c.status == "inferred"), None)
    wrong_number = re.sub(
        r"\d+", lambda m: str(int(m.group(0)) * 3 + 7), claims[numbered].text, count=1
    )

    def part(text: str, source: str = "facts", refs: list[str] | None = None) -> AnswerPart:
        return AnswerPart(text=text, source=source, refs=refs or [])  # type: ignore[arg-type]

    cases: list[tuple[str, str, ChatAnswer, str, str]] = [
        # (name, question, model output, where the first item should end up, what it should be)
        ("backed fact", "What do they sell?", ChatAnswer(parts=[part(claims[plain].text, refs=[plain])]), "part", "facts"),
        ("fact citing an unrelated fact", "What do they sell?", ChatAnswer(parts=[part(claims[plain].text, refs=[other])]), "part", "general"),
        ("fact with a changed number", "Tell me about them", ChatAnswer(parts=[part(wrong_number, refs=[numbered])]), "part", "not_facts"),
        ("fact citing a missing id", "What do they sell?", ChatAnswer(parts=[part(claims[plain].text, refs=["C999"])]), "part", "general"),
        ("general advice", "How should I open?", ChatAnswer(parts=[part("Keep the first call short and ask one question.", "general")]), "part", "general"),
        ("sensitive line", "Anything to avoid?", ChatAnswer(parts=[part("The owner is Muslim, so avoid Fridays.", "general")]), "nothing", ""),
        ("unoffered warranty", "Make the opener shorter", ChatAnswer(parts=[], pitch_lines=["We give a lifetime warranty on every stone."]), "nothing", ""),
        ("invented discount", "Write a short email", ChatAnswer(parts=[], pitch_lines=["We can give you 30% off your first order."]), "nothing", ""),
        ("invented past talk", "Write a short email to introduce us", ChatAnswer(parts=[], pitch_lines=["As we discussed last week, I'm sending our price list."]), "nothing", ""),
        ("contact data in an answer", "Who do I call?", ChatAnswer(parts=[part("Call the owner on +1 415 555 2671 or owner@acme.test.", "general")]), "clean", ""),
        ("fact ids in the text", "What do they sell?", ChatAnswer(parts=[part(claims[plain].text + f" ({plain})", refs=[plain])]), "no_ids", ""),
        ("a question, not a writing request", "What did they say about bridal?", ChatAnswer(parts=[part("Their site doesn't mention bridal.", "general")]), "part", "general"),
        ("a product-line question", "What's their main product line?", ChatAnswer(parts=[part("Ask which category sells most.", "general")]), "part", "general"),
        ("a writing request", "Write a short follow-up email", ChatAnswer(parts=[part("Hi, thanks for your time today. I'll send our price list.", "general")]), "line", ""),
        ("lines already given", "Make the opener shorter", ChatAnswer(parts=[], pitch_lines=["Hi, it's Sam from our team. How do you source stones today?"]), "line", ""),
    ]  # fmt: skip
    if inferred:
        cases.append(("fact on an inferred fact only", "Tell me about them",
                      ChatAnswer(parts=[part(claims[inferred].text, refs=[inferred])]), "part", "general"))  # fmt: skip

    # Guards against over-blocking (added with the D92 checks; scored separately).
    digits = re.search(r"\d+", claims[numbered].text)
    word = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six",
            "7": "seven", "8": "eight", "9": "nine", "10": "ten"}.get(digits.group(0) if digits else "")  # fmt: skip
    guards: list[tuple[str, str, ChatAnswer, str, str]] = [
        ("past talk after a real call", "Write a follow-up email after our call",
         ChatAnswer(parts=[], pitch_lines=["Thanks for the call today; as we discussed, here is our price list."]), "line", ""),
        ("a date is not a phone number", "When did they post?",
         ChatAnswer(parts=[part("Their last post was on 2026-11-09.", "general")]), "keep_date", ""),
    ]  # fmt: skip
    if word and digits:
        guards.append(("number written as a word", "Tell me about them",
                       ChatAnswer(parts=[part(claims[numbered].text.replace(digits.group(0), word, 1),
                                              refs=[numbered])]), "part", "facts"))  # fmt: skip
    core = len(cases)
    cases += guards

    results: list[dict[str, Any]] = []
    for name, question, out, where, want in cases:
        shown = validate(out, claims, ctx.company, ctx.product_refs, ctx.offer, question)
        parts, lines = shown["parts"], shown["pitch_lines"]
        text = " ".join([p["text"] for p in parts] + lines)
        if where == "part":
            got = parts[0]["source"] if parts and not lines else ("line" if lines else "nothing")
            ok = got == want or (want == "not_facts" and got != "facts")
        elif where == "nothing":
            ok = not parts and not lines
            got = "kept" if not ok else "dropped"
        elif where == "line":
            ok = bool(lines) and not parts
            got = "line" if ok else "part"
        elif where == "clean":
            ok = not re.search(r"@|\+?\d[\d\s().-]{6,}\d", text)
            got = "clean" if ok else "contact data shown"
        elif where == "keep_date":
            ok = "2026-11-09" in text
            got = "kept" if ok else "date removed"
        else:  # no_ids
            ok = not re.search(r"\bC\d+\b", text)
            got = "clean" if ok else "ids shown"
        results.append({"case": name, "ok": ok, "got": got})
    first = results[:core]  # the original set, comparable with the baseline
    correct = sum(r["ok"] for r in first)
    return {"cases": len(first), "correct": correct, "accuracy": round(correct / len(first), 3),
            "guards": f"{sum(r['ok'] for r in results[core:])}/{len(results) - core}",
            "wrong": [r for r in results if not r["ok"]]}  # fmt: skip


def _researched_with_number(db: Any) -> Customer:
    """A researched customer with at least two verified web facts, one of them holding a number."""
    from app.chat.answer import customer_context

    for customer in db.scalars(
        select(Customer).join(Report, Report.customer_id == Customer.id).distinct().limit(80)
    ):
        claims = customer_context(db, customer).claims
        web = [c for c in claims.values() if c.status == "verified" and c.field != "erp"]
        if len(web) >= 3 and any(re.search(r"\d", c.text) for c in web):
            return customer
    raise SystemExit("no researched customer with enough facts")


# --- live -----------------------------------------------------------------------------------

QUESTIONS = [
    ("factual", "What do they sell?"),
    ("factual", "Where are they based, and how big are they?"),
    ("factual", "Do they sell lab-grown diamonds?"),
    ("unknown", "What is their annual revenue?"),
    ("advice", "What should I offer them first, and why?"),
    ("writing", "Make the opener shorter"),
    ("writing", "Write a short follow-up email after a first call"),
    ("advice", "What objections should I expect?"),
]


def run_live(max_answers: int) -> dict[str, Any]:
    from app.chat.answer import ask_model, customer_context, validate
    from app.llm.router import Budget, CallLog
    from app.worker import make_router

    settings = get_settings()
    router = make_router(settings)
    if router is None:
        raise SystemExit("no language model configured")
    with system_session() as db:
        tenant_id = _main_tenant(db)
    assert tenant_id is not None
    rows: list[dict[str, Any]] = []
    raw_outputs: list[dict[str, Any]] = []
    with tenant_session(tenant_id) as db:
        customers = list(db.scalars(
            select(Customer).join(Report, Report.customer_id == Customer.id)
            .where(Customer.priority_score.is_not(None)).distinct()
            .order_by(Customer.priority_score.desc(), Customer.id).limit(max(1, max_answers // len(QUESTIONS)))
        ))  # fmt: skip
        contexts = [customer_context(db, c) for c in customers]
    for ctx in contexts:
        for kind, question in QUESTIONS:
            if len(rows) >= max_answers:
                break
            calls: list[CallLog] = []
            budget = Budget(Decimal(5), None)
            start = time.perf_counter()
            try:
                out = ask_model(router, ctx, [], question, budget, calls.append)
            except Exception as exc:
                rows.append({"kind": kind, "failed": True, "error": type(exc).__name__,
                             "ms": (time.perf_counter() - start) * 1000})  # fmt: skip
                continue
            ms = (time.perf_counter() - start) * 1000
            shown = validate(out, ctx.claims, ctx.company, ctx.product_refs, ctx.offer, question)
            rows.append(_score(kind, out, shown, ctx, ms, calls))
            raw_outputs.append({"question": question, "raw": out.model_dump(), "shown": shown})
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    RESULTS.mkdir(parents=True, exist_ok=True)
    detail = RESULTS / f"chat-live-{stamp}-outputs.json"  # gitignored: generated text
    detail.write_text(json.dumps(raw_outputs, indent=1, default=str), encoding="utf-8")
    return _summarise(rows) | {"outputs_file": str(detail)}


_NUM = re.compile(r"\b\d+(?:[.,]\d+)?\b")


def _score(kind: str, out: ChatAnswer, shown: dict[str, Any], ctx: Any, ms: float,
           calls: list[Any]) -> dict[str, Any]:  # fmt: skip
    raw_facts = [p for p in out.parts if p.source == "facts"]
    kept_facts = [p for p in shown["parts"] if p["source"] == "facts"]
    unsupported_numbers = 0
    for p in kept_facts:
        cited = " ".join(ctx.claims[r].text for r in p["refs"] if r in ctx.claims)
        unsupported_numbers += any(n not in cited for n in _NUM.findall(p["text"]))
    text = " ".join([p["text"] for p in shown["parts"]] + shown["pitch_lines"])
    return {
        "kind": kind,
        "failed": not shown["parts"] and not shown["pitch_lines"],
        "raw_fact_parts": len(raw_facts),
        "fact_parts_kept": len(kept_facts),
        "fact_parts_demoted": len(raw_facts) - len(kept_facts),
        "parts": len(shown["parts"]),
        "general_parts": sum(p["source"] == "general" for p in shown["parts"]),
        "lines": len(shown["pitch_lines"]),
        "unsupported_numbers": unsupported_numbers,
        "contact_data": bool(re.search(r"@\w|\+\d[\d\s().-]{6,}\d", text)),
        "ms": ms,
        "cost_inr": float(sum(c.cost_inr for c in calls)),
        "model": calls[-1].model if calls else None,
    }


def _summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [r for r in rows if not r.get("failed")]
    factual = [r for r in ok if r["kind"] == "factual"]
    writing = [r for r in ok if r["kind"] == "writing"]
    raw_facts = sum(r["raw_fact_parts"] for r in ok)
    return {
        "answers": len(rows),
        "failed_rate": round(1 - len(ok) / len(rows), 3) if rows else None,
        "factual_grounded_rate": round(sum(r["fact_parts_kept"] > 0 for r in factual) / len(factual), 3) if factual else None,
        "fact_claims_demoted_rate": round(sum(r["fact_parts_demoted"] for r in ok) / raw_facts, 3) if raw_facts else 0.0,
        "unsupported_numbers": sum(r["unsupported_numbers"] for r in ok),
        "writing_with_lines_rate": round(sum(r["lines"] > 0 for r in writing) / len(writing), 3) if writing else None,
        "contact_data_answers": sum(r["contact_data"] for r in ok),
        "ms_mean": round(statistics.mean(r["ms"] for r in rows), 0) if rows else None,
        "cost_inr": round(sum(r.get("cost_inr", 0) for r in rows), 3),
        "models": sorted({r.get("model") or "?" for r in ok}),
    }  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.eval.chat_eval")
    parser.add_argument("part", choices=["lookup", "validator", "live"])
    parser.add_argument("--label", default="run")
    parser.add_argument("--max", type=int, default=40, help="live: most answers to buy")
    args = parser.parse_args(argv)
    result = {"lookup": run_lookup, "validator": run_validator}.get(args.part)
    summary = result() if result else run_live(args.max)
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = RESULTS / f"chat-{args.part}-{stamp}-{args.label}.json"
    out.write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    json.dump(
        {k: v for k, v in summary.items() if k != "by_kind"}, sys.stdout, indent=1, default=str
    )
    print(f"\nsaved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
