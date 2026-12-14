"""Yelp and Manta listings through Google results, and the website given when searching (D143)."""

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
from app.models import Customer, ImportBatch, ProviderCall, ResearchRun, Source
from app.pii.vault import MatchHints
from app.reports.quick import _listed  # pyright: ignore[reportPrivateUsage]
from app.research import listings as listings_mod
from app.research.analyze import load_docs
from app.research.listings import (
    MANTA,
    MANTA_ADAPTER,
    YELP,
    YELP_ADAPTER,
    Listing,
    canonical,
    directory_listings,
    listings_step,
    match,
    without_phones,
)
from app.research.review import accept_given_website
from tests.factories import seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")

YELP_HIT: dict[str, Any] = {
    "title": "Ozel Jewelers - Victorville, CA",
    "link": "https://m.yelp.com/biz/ozel-jewelers-victorville?start=20",
    "snippet": "OZEL JEWELERS, 12200 Amargosa Rd, Ste 150, Victorville, CA 92392, 64 Photos, "
    "(760) 555-0144, Mon - 10:00 am - 7:00 pm",
    "rating": 4.2,
    "ratingCount": 102,
}
BRANCH_HIT: dict[str, Any] = {
    "title": "Ozel Jewelers - Palm Desert",
    "link": "https://m.yelp.com/biz/ozel-jewelers-palm-desert",
    "snippet": "OZEL JEWELERS - PALM DESERT, 73-375 El Paseo Dr, Palm Desert, CA 92260",
    "rating": 4.8,
    "ratingCount": 41,
}


def _seed(website: str | None = None) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    seed = seed_tenant("LGD", "admin@lgd.test")
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="f.csv",
                            row_count=1, status="imported")  # fmt: skip
        db.add(batch)
        db.flush()
        customer = Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=2,
                            kind="company", company_name="Ozel Fine Jewelry",
                            company_key="ozel fine jewelry", quality_score=90, status="ready",
                            city="Victorville", region="CA", country="US",
                            website_url=website)  # fmt: skip
        db.add(customer)
        db.flush()
        run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch.id,
                          step="places")  # fmt: skip
        db.add(run)
        db.commit()
        return customer.id, run.id, seed.admin_id


def _listing(hit: dict[str, Any]) -> Listing:
    url = canonical(hit["link"], YELP)
    assert url is not None
    return Listing("Yelp", hit["title"], url, hit["snippet"], hit["rating"], hit["ratingCount"])


def test_only_a_company_listing_counts() -> None:
    assert canonical(YELP_HIT["link"], YELP) == "https://www.yelp.com/biz/ozel-jewelers-victorville"
    assert canonical("https://www.yelp.com/search?find_desc=Jewelry", YELP) is None
    assert canonical("https://www.yelp.com/biz/", YELP) is None
    assert canonical("https://www.manta.com/c/mm1abc/ozel", MANTA) is not None
    assert canonical("https://www.manta.com/mb_35_A3000_000/jewelry", MANTA) is None
    assert canonical("https://www.ozeljewelry.com/biz/x", YELP) is None


def test_their_listing_by_phone_else_by_name_in_their_town() -> None:
    customer = Customer(company_name="Ozel Fine Jewelry", city="Victorville")
    listings = [_listing(BRANCH_HIT), _listing(YELP_HIT)]
    by_phone = match(customer, listings, MatchHints("7605550144", None))
    assert by_phone is not None
    assert by_phone.url.endswith("ozel-jewelers-victorville")
    # No phone on file: the same name in their town, never the branch in another town.
    by_name = match(customer, listings, MatchHints(None, None))
    assert by_name is not None
    assert by_name.url.endswith("ozel-jewelers-victorville")
    elsewhere = Customer(company_name="Ozel Fine Jewelry", city="Barstow")
    assert match(elsewhere, listings, MatchHints(None, None)) is None
    namesake = Customer(company_name="Victor Pawn and Gold", city="Victorville")
    assert match(namesake, listings, MatchHints(None, None)) is None


def _transport(seen: list[str]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        query = request.content.decode()
        seen.append("yelp" if "yelp.com" in query else "manta")
        if "yelp.com" in query:
            return httpx.Response(200, json={"organic": [YELP_HIT, BRANCH_HIT]})
        return httpx.Response(200, json={"organic": []})

    return httpx.MockTransport(handle)


def test_the_step_stores_their_yelp_listing_without_its_phone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    customer_id, run_id, _ = _seed()
    seen: list[str] = []
    settings = get_settings().model_copy(
        update={"search_provider": "serper", "search_api_key": SecretStr("test-key")}
    )
    real_client = httpx.Client

    def client(**kw: Any) -> httpx.Client:
        return real_client(transport=_transport(seen))

    monkeypatch.setattr(listings_mod.httpx, "Client", client)
    with system_session() as db:
        ctx: Any = SimpleNamespace(db=db, customer=db.get(Customer, customer_id),
                                   run=db.get(ResearchRun, run_id), settings=settings)  # fmt: skip
        result = listings_step(ctx)
        db.commit()
        assert seen == ["yelp", "manta"]
        assert result.cost_inr == settings.search_inr_per_query * 2
        listings_step(ctx)  # read in the last 30 days: not paid for again
        assert seen == ["yelp", "manta"]
    with system_session() as db:
        stored = {s.adapter: s for s in db.scalars(select(Source))}
        assert MANTA_ADAPTER not in stored  # nothing found there
        yelp = stored[YELP_ADAPTER]
        assert yelp.url == "https://www.yelp.com/biz/ozel-jewelers-victorville"
        assert "Yelp rating 4.2 stars from 102 reviews" in (yelp.text or "")
        assert "555" not in (yelp.text or "")
        assert b"555" not in (yelp.raw or b"")
        calls = db.scalars(select(ProviderCall)).all()
        assert sorted(c.adapter for c in calls) == [MANTA_ADAPTER, YELP_ADAPTER]
        assert sum((c.cost_inr for c in calls), Decimal(0)) == result.cost_inr
        shown = directory_listings(db, customer_id)
        assert [x["directory"] for x in shown] == ["Yelp"]
        customer = db.get(Customer, customer_id)
        docs = load_docs(SimpleNamespace(db=db, customer=customer))  # pyright: ignore[reportArgumentType]
        assert any(d.label.startswith("Yelp listing") for d in docs)


def test_without_serper_the_step_does_nothing() -> None:
    customer_id, run_id, _ = _seed()
    settings = get_settings().model_copy(update={"search_provider": "brave",
                                                 "search_api_key": SecretStr("k")})  # fmt: skip
    with system_session() as db:
        ctx: Any = SimpleNamespace(db=db, customer=db.get(Customer, customer_id),
                                   run=db.get(ResearchRun, run_id), settings=settings)  # fmt: skip
        assert listings_step(ctx).cost_inr == 0
        assert db.scalars(select(Source)).first() is None


def test_the_report_line_reads_plainly() -> None:
    yelp = {"directory": "Yelp", "title": "Ozel Jewelers - Victorville, CA", "rating": 4.2,
            "rating_count": 102, "url": "https://www.yelp.com/biz/x", "snippet": ""}  # fmt: skip
    assert _listed(yelp).text == "4.2 stars from 102 reviews, listed as Ozel Jewelers."
    manta = {"directory": "Manta", "title": "Ozel Fine Jewelry | Victorville, CA", "rating": None,
             "snippet": "Jewelry store in Victorville, CA, 909-555-0100"}  # fmt: skip
    line = _listed(manta).text
    assert line.startswith("Listed as Ozel Fine Jewelry: Jewelry store in Victorville")
    assert "555" not in line
    assert without_phones("Call (760) 555-0144, open 10am") == "Call, open 10am"


def test_a_website_on_their_contact_screen_is_used_without_asking() -> None:
    customer_id, _, admin_id = _seed(website="https://ozeljewelry.com")
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        assert accept_given_website(db, customer=customer, url="HTTPS://OZELJEWELRY.COM/",
                                    from_image=True, user_id=admin_id, ip=None)  # fmt: skip
        assert customer.website_status == "confirmed"
        assert customer.website_source == "manual"
        assert customer.resolved_website is not None
        assert "ozeljewelry.com" in customer.resolved_website
        assert customer.website_signals == {"given": "screenshot"}
        # A directory page is not their website; a person's earlier decision is kept.
        other = Customer(tenant_id=customer.tenant_id, website_status="unresolved")
        assert not accept_given_website(db, customer=other, url="https://www.yelp.com/biz/x",
                                        from_image=True, user_id=admin_id, ip=None)  # fmt: skip
        decided = Customer(tenant_id=customer.tenant_id, website_status="rejected",
                           website_source="manual")  # fmt: skip
        assert not accept_given_website(db, customer=decided, url="https://ozeljewelry.com",
                                        from_image=True, user_id=admin_id, ip=None)  # fmt: skip
        assert decided.website_status == "rejected"
