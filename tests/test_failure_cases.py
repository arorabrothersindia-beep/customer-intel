"""PRD reliability gate: every failure case ends in an honest report, a review item or a gap,
never an invented fact.

Each scenario runs the real pipeline (social discovery from the stored homepage, collection,
analysis, report) with scripted sources and a model that mixes real and fabricated claims.
Cases: private, renamed/deleted, inactive, look-alike, no posts, non-English captions,
provider outage, deleted posts, individual with only a personal account.
"""

import datetime as dt
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.crawl.fetcher import FetchError, FetchResult
from app.db.session import system_session, tenant_session
from app.llm.router import Completion, Router
from app.models import (
    Claim,
    Customer,
    CustomerKind,
    Evidence,
    ImportBatch,
    ProviderCall,
    Report,
    ResearchRun,
    SocialAccount,
    SocialPost,
    Source,
)
from app.research.pipeline import WEBSITE_ADAPTER
from app.research.queue import refresh_social
from app.sources.base import Adapter, Post, ProfileMeta
from app.worker import drain
from tests.factories import Seed, seed_tenant
from tests.test_sources_chain import Scripted

pytestmark = pytest.mark.usefixtures("db_clean")

NOW = dt.datetime.now(dt.UTC)
PAGE_TEXT = "Acme Jewels designs lab-grown diamond rings in San Francisco."
INVENTED = "Has 500 employees."
TRANSLATED = "Offers free shipping on all orders."
DOC = re.compile(r'<document id="(\w+)" type="\w+" source="[^"]*">\n(.*?)\n</document>', re.S)


class ScenarioModel:
    """Quotes the first words of every document (real), plus an invented claim and an English
    rendering of a Hindi caption (neither appears verbatim). Verifies everything."""

    name = "fake"

    def complete(self, **kw: Any) -> Completion:
        system: str = kw["system"]
        text = " ".join(c.get("text", "") for c in kw["content"] if c["type"] == "text")
        if system.startswith("You extract facts"):
            claims: list[dict[str, Any]] = [
                {"field": "other", "text": f"{doc_id} says: {' '.join(body.split()[:4])}",
                 "evidence": [{"doc": doc_id, "quote": " ".join(body.split()[:3])}]}
                for doc_id, body in DOC.findall(text) if body.strip()
            ]  # fmt: skip
            invented = {"doc": "S1", "quote": "we have 500 employees"}
            translated = {"doc": "P1", "quote": "free shipping on all orders"}
            claims.append({"field": "other", "text": INVENTED, "evidence": [invented]})
            claims.append({"field": "service", "text": TRANSLATED, "evidence": [translated]})
            data: dict[str, Any] = {"claims": claims}
        elif system.startswith("You check whether"):
            numbers = re.findall(r"^(\d+)\. Claim:", text, re.M)
            data = {"results": [{"claim": int(n), "verdict": "supported", "note": "ok"}
                                for n in numbers]}  # fmt: skip
        else:
            data = {"observations": []}
        return Completion(json.dumps(data), "end_turn", 1000, 100)


class NoContactPages:
    def fetch(self, url: str, *, accept: tuple[str, ...] = ()) -> FetchResult:
        raise FetchError("not found", url)


def _post(i: int, caption: str, days_ago: int = 3) -> Post:
    return Post(
        f"p{i}",
        f"https://www.instagram.com/p/{i}/",
        NOW - dt.timedelta(days=days_ago + i),
        caption=caption,
        metrics={"likes": 10},
    )


BUSINESS = ProfileMeta(account_type="business", posts_count=30, last_post_at=NOW)


@dataclass
class Case:
    adapters: list[Scripted]
    handle: str = "acmejewels"
    kind: CustomerKind = "company"
    company: str = "Acme Jewels"
    gap: str | None = None
    run_status: str = "partial"
    posts: int = 0
    collected: bool = True
    extra: dict[str, Any] = field(default_factory=dict[str, Any])


CASES: dict[str, Case] = {
    "private": Case(
        [Scripted("primary:1", meta=ProfileMeta(account_type="business", is_private=True))],
        gap="Instagram: profile is private",
    ),
    "renamed_or_deleted": Case(
        [Scripted("primary:1", meta="not_found")],
        gap="Instagram: profile not found (renamed or deleted?)",
    ),
    "inactive": Case(
        [
            Scripted(
                "primary:1",
                meta=ProfileMeta(
                    account_type="business",
                    posts_count=40,
                    last_post_at=NOW - dt.timedelta(days=500),
                ),
            )
        ],
        gap="Instagram: no posts in the last 365 days",
    ),
    "no_posts": Case(
        [Scripted("primary:1", meta=ProfileMeta(account_type="business", posts_count=0))],
        gap="Instagram: profile has no posts",
    ),
    "provider_outage": Case(
        [Scripted("primary:1", meta="unavailable"), Scripted("fallback:1", meta="rate_limited")],
        gap="Instagram: unavailable (all data sources failed); try again later",
        collected=False,
    ),
    "personal_account_only": Case(
        [Scripted("primary:1", meta=ProfileMeta(account_type="personal", posts_count=50))],
        kind="individual",
        company="Priya Raman",
        handle="priyaraman",
        gap="Instagram: personal account skipped",
    ),
    "look_alike": Case(
        [Scripted("primary:1", meta=BUSINESS)],
        handle="rk_designs_22",
        gap="1 social profile(s) awaiting review",
        collected=False,
    ),
    "non_english_captions": Case(
        [
            Scripted(
                "primary:1",
                meta=BUSINESS,
                posts=[
                    _post(1, "सभी ऑर्डर पर मुफ्त शिपिंग, नई ब्राइडल रेंज"),
                    _post(2, "Nueva colección de anillos de compromiso"),
                ],
            )
        ],
        posts=2,
    ),
}


def _seed(seed: Seed, case: Case) -> uuid.UUID:
    html = (
        f"<html><body><p>{PAGE_TEXT}</p><footer>"
        f'<a href="https://www.instagram.com/{case.handle}/">Instagram</a></footer></body></html>'
    )
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="f.csv",
                            row_count=1, status="imported", research_status="running")  # fmt: skip
        db.add(batch)
        db.flush()
        key = case.company.casefold()
        customer = Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=2,
                            kind=case.kind, company_name=case.company, company_key=key,
                            quality_score=90, status="ready", website_status="confirmed",
                            resolved_website="https://acme-jewels.test/",
                            business_domain="acme-jewels.test")  # fmt: skip
        db.add(customer)
        db.flush()
        db.add(Source(tenant_id=seed.tenant_id, customer_id=customer.id,
                      url="https://acme-jewels.test/", final_url="https://acme-jewels.test/",
                      fetched_at=NOW, http_status=200, content_type="text/html; charset=utf-8",
                      content_hash="x", raw=html.encode(), text=PAGE_TEXT,
                      adapter=WEBSITE_ADAPTER))  # fmt: skip
        db.add(ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch.id,
                           step="website"))  # fmt: skip
        db.commit()
        return customer.id


def _drain(adapters: list[Scripted]) -> None:
    settings = get_settings()
    sources: dict[str, list[Adapter]] = {"instagram": list(adapters)}
    drain(
        worker_id="w1",
        fetcher=NoContactPages(),
        settings=settings,
        sources=sources,
        llm=Router(ScenarioModel(), settings),
    )


def _assert_no_invented_facts() -> dict[str, Claim]:
    """Every verified or inferred claim stands on a verbatim quote from a stored document."""
    with system_session() as db:
        claims = {c.text: c for c in db.scalars(select(Claim))}
        for claim in claims.values():
            evidence = db.scalars(select(Evidence).where(Evidence.claim_id == claim.id)).all()
            if claim.status != "unverified":
                assert evidence, claim.text
                assert all(e.quote_found for e in evidence), claim.text
    if INVENTED in claims:
        assert claims[INVENTED].status == "unverified"
    if TRANSLATED in claims:
        assert claims[TRANSLATED].status == "unverified"
    return claims


@pytest.mark.parametrize("name", CASES)
def test_failure_case_ends_honestly(name: str) -> None:
    case = CASES[name]
    seed = seed_tenant("A", "a@a.test")
    customer_id = _seed(seed, case)

    _drain(case.adapters)

    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        account = db.scalars(select(SocialAccount)).one()
        posts = db.scalars(select(SocialPost)).all()
        reports = db.scalars(select(Report).where(Report.customer_id == customer_id)).all()
        calls = db.scalars(select(ProviderCall)).all()
    gaps: list[str] = run.gaps.get("items", [])
    assert run.status == case.run_status, gaps
    if case.gap:
        assert case.gap in gaps
    assert len(posts) == case.posts
    claims = _assert_no_invented_facts()

    if name == "look_alike":  # waits for a person; nothing is fetched or paid for meanwhile
        assert account.status == "review"
        assert calls == []
        assert all(a.calls == [] for a in case.adapters)
    assert len(reports) == 1  # the report exists and carries the gaps
    assert (account.collected_at is not None) == case.collected
    page_claim = f"S1 says: {' '.join(PAGE_TEXT.split()[:4])}"
    assert claims[page_claim].status == "verified"  # the website still counts
    if name == "non_english_captions":
        hindi = next(c for t, c in claims.items() if t.startswith("P") and "सभी" in t)
        assert hindi.status == "verified"  # quoted verbatim in the caption's own language
        assert any(t.startswith("P") and "Nueva" in t for t in claims)
    else:
        assert not any(t.startswith("P") for t in claims)  # no posts, no post claims


def test_deleted_posts_drop_out_of_the_next_analysis() -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = _seed(seed, Case([]))
    posts = [_post(1, "Bridal launch Friday"), _post(2, "Workshop tour today")]
    adapter = Scripted("primary:1", meta=BUSINESS, posts=posts)
    _drain([adapter])

    adapter.post_answer = [_post(2, "Workshop tour today")]  # newer p1 was deleted
    with tenant_session(seed.tenant_id) as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        assert refresh_social(db, customer=customer, user_id=seed.admin_id, ip=None)
        db.commit()
    _drain([adapter])

    with system_session() as db:
        gone = db.scalars(select(SocialPost).where(SocialPost.platform_post_id == "p1")).one()
        assert gone.removed_at is not None
        assert (gone.caption_excerpt, gone.raw) == (None, None)
        run = db.scalars(select(ResearchRun)).one()
        cited = db.scalars(
            select(Evidence.post_id)
            .join(Claim, Claim.id == Evidence.claim_id)
            .where(Claim.run_id == run.id, Evidence.post_id.is_not(None))
        ).all()
        reports = db.scalars(select(Report).order_by(Report.version)).all()
    assert gone.id not in cited
    assert len(cited) >= 1
    assert [r.version for r in reports] == [1, 2]
    _assert_no_invented_facts()
