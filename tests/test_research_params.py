"""Additional research parameters (D114): what a customer's website shows by its build, and
their Google business profile and reviews."""

import datetime as dt
import hashlib
import json
import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session
from app.models import Claim, Customer, Evidence, ImportBatch, ProviderCall, ResearchRun, Source
from app.research import places as places_mod
from app.research.analyze import load_docs
from app.research.places import (
    PLACES_ADAPTER,
    REVIEWS_ADAPTER,
    Place,
    PlacesClient,
    match,
    places_step,
)
from app.research.site_facts import site_facts, store_site_facts
from tests.factories import seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")
NOW = dt.datetime.now(dt.UTC)
SITE = "https://acme-jewels.test"


def _seed(city: str | None = "Austin") -> tuple[uuid.UUID, uuid.UUID]:
    seed = seed_tenant("LGD", "admin@lgd.test")
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="f.csv",
                            row_count=2, status="imported")  # fmt: skip
        db.add(batch)
        db.flush()
        customer = Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=2,
                            kind="company", company_name="Acme Jewels", company_key="acme jewels",
                            quality_score=90, status="ready", website_status="confirmed",
                            resolved_website=SITE, city=city, country="US")  # fmt: skip
        db.add(customer)
        db.flush()
        run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch.id,
                          step="collect")  # fmt: skip
        db.add(run)
        db.commit()
        return customer.id, run.id


def _page(db: Any, customer: Customer, url: str, raw: str, text: str) -> None:
    db.add(Source(tenant_id=customer.tenant_id, customer_id=customer.id, url=url,
                  final_url=url, fetched_at=NOW, http_status=200, content_type="text/html",
                  content_hash=hashlib.sha256(raw.encode()).hexdigest(), raw=raw.encode(),
                  text=text, adapter="website:1"))  # fmt: skip


def test_the_site_build_becomes_verified_facts_with_their_quote() -> None:
    customer_id, run_id = _seed()
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        run = db.get(ResearchRun, run_id)
        assert customer is not None
        assert run is not None
        _page(
            db,
            customer,
            f"{SITE}/",
            '<script src="https://cdn.shopify.com/s/x.js"></script>'
            '<iframe src="https://instantinventory.rapnet.com/x"></iframe>',
            "Build your own ring with our ring builder. Pay over time with Affirm.",
        )
        _page(db, customer, f"{SITE}/rings", "<p>rings</p>",
              "Oval ring $1,250 Pear ring $2,400 Halo ring $3,100 Band $650 Studs $480 "
              "Gift card $5")  # fmt: skip
        _page(db, customer, "https://other-shop.test/", "<p>myshopify.com</p>", "Shopify")
        db.flush()
        facts = {f.text for f in site_facts(db, customer)}
        assert "Their online store runs on Shopify." in facts
        assert "Their website shows diamond listings from RapNet." in facts
        assert "They offer customer financing through Affirm." in facts
        assert any(t.startswith("Their website has a ring builder") for t in facts)
        price = next(t for t in facts if t.startswith("Prices on their website"))
        assert "from $480 to $3,100" in price  # the $5 gift card is not a price
        assert "5 prices seen" in price

        assert store_site_facts(db, customer, run) == len(facts)
        assert store_site_facts(db, customer, run) == len(facts)  # replaced, not doubled
        db.flush()
        claims = db.scalars(select(Claim).where(Claim.run_id == run.id)).all()
        assert len(claims) == len(facts)
        assert {c.status for c in claims} == {"verified"}
        assert {c.basis for c in claims} == {"site"}
        ring = next(c for c in claims if c.text.startswith("Their website has a ring builder"))
        evidence = db.scalars(select(Evidence).where(Evidence.claim_id == ring.id)).one()
        assert evidence.quote is not None
        assert "ring builder" in evidence.quote  # the words a visitor reads, not the code
        assert evidence.quote_found


def test_no_confirmed_site_no_facts() -> None:
    customer_id, _ = _seed()
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        _page(db, customer, f"{SITE}/", "cdn.shopify.com", "")
        customer.website_status = "review"
        db.flush()
        assert site_facts(db, customer) == []


def _place(**kw: Any) -> Place:
    base: dict[str, Any] = {"title": "Acme Jewels", "category": "Jewelry store", "rating": 4.8,
                            "rating_count": 312, "address": "1 Main St, Austin, TX",
                            "website": f"{SITE}/", "cid": "123"}  # fmt: skip
    return Place(**{**base, **kw})


def test_the_listing_must_be_theirs() -> None:
    customer: Any = SimpleNamespace(
        website_status="confirmed",
        resolved_website=SITE,
        trading_name=None,
        company_name="Acme Jewels",
        city="Austin",
    )
    other = _place(title="Acme Jewels", website="https://acme-jewels-dallas.test",
                   address="Dallas, TX", cid="9")  # fmt: skip
    assert match(customer, [other, _place()]) is not None
    assert match(customer, [other, _place()]).cid == "123"  # type: ignore[union-attr]
    assert match(customer, [other]) is None  # same name, wrong town and site
    by_name = _place(website=None, cid="7")
    assert match(customer, [by_name]) is by_name  # no site, same name in their town
    # A near-identical name of another trade is not them (found live: a kitchen remodeler).
    namesake = _place(title="Acme Jewels", website=None, category="Kitchen remodeler", cid="8")
    assert match(customer, [namesake]) is None
    near: Any = SimpleNamespace(
        website_status="confirmed",
        resolved_website="https://an.test",
        trading_name=None,
        company_name="A & N Design",
        city="Austin",
    )
    assert match(near, [_place(title="A & G Design", website=None, cid="6")]) is None


def _transport(seen: list[str]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/places":
            return httpx.Response(200, json={"places": [
                {"title": "Acme Jewels", "category": "Jewelry store", "rating": 4.8,
                 "ratingCount": 312, "address": "1 Main St, Austin, TX",
                 "website": f"{SITE}/", "cid": "123", "phoneNumber": "+1 512 555 0100"},
            ]})  # fmt: skip
        return httpx.Response(200, json={"reviews": [
            {"rating": 5, "isoDate": "2026-10-02T10:00:00Z", "user": {"name": "Jane Doe"},
             "snippet": "Our custom ring took eight weeks but was worth it."},
            {"rating": 2, "isoDate": "2026-09-01T10:00:00Z", "user": {"name": "John Roe"},
             "snippet": "The oval we wanted was sold out."},
        ]})  # fmt: skip

    return httpx.MockTransport(handle)


def test_the_google_step_stores_the_listing_and_reviews_without_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    customer_id, run_id = _seed()
    seen: list[str] = []
    key = SecretStr("test-key")
    settings = get_settings().model_copy(
        update={"search_provider": "serper", "search_api_key": key}
    )

    def client(key: str, timeout: float = 20) -> PlacesClient:
        return PlacesClient(key, httpx.Client(transport=_transport(seen)))

    monkeypatch.setattr(places_mod, "PlacesClient", client)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        run = db.get(ResearchRun, run_id)
        ctx: Any = SimpleNamespace(db=db, customer=customer, run=run, settings=settings)
        result = places_step(ctx)
        db.commit()
        assert result.cost_inr == settings.search_inr_per_query * 2
        assert seen == ["/places", "/reviews"]
        places_step(ctx)  # read in the last 30 days: not paid for again
        assert seen == ["/places", "/reviews"]
    with system_session() as db:
        stored = {s.adapter: s for s in db.scalars(select(Source))}
        listing, reviews = stored[PLACES_ADAPTER], stored[REVIEWS_ADAPTER]
        assert "Google rating 4.8 from 312 reviews" in (listing.text or "")
        assert "eight weeks" in (reviews.text or "")
        assert b"Jane" not in reviews.raw
        assert b"555" not in listing.raw  # the listing's phone is not kept
        calls = db.scalars(select(ProviderCall)).all()
        assert sorted(c.adapter for c in calls) == ["places:serper", "reviews:serper"]
        assert sum((c.cost_inr for c in calls), Decimal(0)) == result.cost_inr
        customer = db.get(Customer, customer_id)
        docs = load_docs(SimpleNamespace(db=db, customer=customer))  # pyright: ignore[reportArgumentType]
        labels = [d.label for d in docs]
        assert any(label.startswith("Google business profile") for label in labels)
        assert any(label.startswith("Google reviews") for label in labels)


def test_without_serper_the_step_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    customer_id, run_id = _seed()
    settings = get_settings().model_copy(update={"search_provider": "brave",
                                                 "search_api_key": SecretStr("k")})  # fmt: skip
    with system_session() as db:
        ctx: Any = SimpleNamespace(db=db, customer=db.get(Customer, customer_id),
                                   run=db.get(ResearchRun, run_id), settings=settings)  # fmt: skip
        assert places_step(ctx).cost_inr == 0
        assert db.scalars(select(Source)).first() is None


def test_extraction_asks_what_customers_say() -> None:
    from app.reports.view import FIELD_LABELS
    from app.research import prompts

    assert "reputation" in prompts.ClaimField.__args__
    assert "Never name reviewers or staff" in prompts.EXTRACT_SYSTEM
    assert FIELD_LABELS["reputation"] == "What customers say"
    assert FIELD_LABELS["sourcing"] == "Diamond sourcing"
    assert json.dumps(FIELD_LABELS)  # labels stay plain strings
