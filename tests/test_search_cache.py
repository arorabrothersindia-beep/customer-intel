"""Repeated website searches are answered from the account's cache, free, for 90 days."""

import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app.db.session import system_session
from app.models import SearchCacheEntry
from app.research.search import SearchCall, SearchHit
from app.research.search_cache import CACHE_ADAPTER, CachedSearch, query_key
from tests.factories import seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")


class PaidSearch:
    name = "search:serper"

    def __init__(self, urls: list[str]) -> None:
        self.urls = urls
        self.asked = 0

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        self.asked += 1
        hits = [SearchHit(u, "t") for u in self.urls]
        return hits, SearchCall(self.name, len(hits), Decimal("0.09"), 5, "ok")


def test_the_same_query_is_paid_for_once() -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    paid = PaidSearch(["https://47ddc.com/"])
    search = CachedSearch(paid, tenant_id=seed.tenant_id, max_age_days=90)

    first_hits, first = search.search("47 DDC New York NY jewelry diamonds", country="US")
    again_hits, again = search.search("47  ddc new york ny JEWELRY diamonds", country="us")

    assert paid.asked == 1
    assert [h.url for h in first_hits] == [h.url for h in again_hits] == ["https://47ddc.com/"]
    assert (first.adapter, first.cost_inr) == ("search:serper", Decimal("0.09"))
    assert (again.adapter, again.cost_inr, again.results) == (CACHE_ADAPTER, Decimal(0), 1)


def test_accounts_never_share_answers() -> None:
    one = seed_tenant("LGD", "admin@lgd.test")
    two = seed_tenant("Other", "admin@other.test")
    paid = PaidSearch(["https://47ddc.com/"])
    CachedSearch(paid, tenant_id=one.tenant_id, max_age_days=90).search("q", country=None)
    CachedSearch(paid, tenant_id=two.tenant_id, max_age_days=90).search("q", country=None)
    assert paid.asked == 2


def test_expired_and_empty_answers_are_asked_again() -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    empty = PaidSearch([])
    search = CachedSearch(empty, tenant_id=seed.tenant_id, max_age_days=90)
    search.search("nothing found", country=None)
    search.search("nothing found", country=None)
    assert empty.asked == 2  # an empty answer may be a hiccup

    paid = PaidSearch(["https://a.test/"])
    search = CachedSearch(paid, tenant_id=seed.tenant_id, max_age_days=90)
    search.search("old query", country=None)
    with system_session() as db:
        db.execute(
            update(SearchCacheEntry)
            .where(SearchCacheEntry.query_key == query_key("search:serper", "old query", None))
            .values(created_at=dt.datetime.now(dt.UTC) - dt.timedelta(days=91))
        )
        db.commit()
    search.search("old query", country=None)
    assert paid.asked == 2
    with system_session() as db:
        assert len(db.scalars(select(SearchCacheEntry)).all()) == 1  # replaced, not piled up


def test_a_site_confirmed_earlier_is_not_searched_again() -> None:
    from app.config import get_settings
    from app.models import Customer, ImportBatch, ResearchRun
    from app.research.pipeline import StepContext, website_step

    class NoFetch:
        def fetch(self, url: str, *, accept: tuple[str, ...] = ()) -> object:
            raise AssertionError("a confirmed site must not be fetched or searched again")

    seed = seed_tenant("LGD", "admin@lgd.test")
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id,
                            file_name="f.xlsx", row_count=1, status="imported")  # fmt: skip
        db.add(batch)
        db.flush()
        customer = Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=2,
                            kind="company", company_name="47 DDC", quality_score=80,
                            status="ready", website_status="confirmed", website_source="email",
                            resolved_website="https://47ddc.com")  # fmt: skip
        db.add(customer)
        db.flush()
        run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch.id)
        db.add(run)
        db.flush()
        result = website_step(StepContext(db, run, customer, NoFetch(), get_settings()))  # pyright: ignore[reportArgumentType]
        assert (result.stop_with, result.cost_inr) == (None, Decimal(0))
        assert customer.resolved_website == "https://47ddc.com"
