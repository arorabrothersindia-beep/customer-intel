"""Answer a repeated web search from the account's cache instead of paying for it again.

A list re-uploaded, retried or re-researched asks the same "{name} {city} {state} jewelry
diamonds" queries; within `search_cache_days` those come from `search_cache`, logged as a free
call so the ledger still shows them. Entries are per account: what one account researches
is never visible to another.
"""

import datetime as dt
import hashlib
import time
import uuid
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.db.session import system_session
from app.models import SearchCacheEntry
from app.research.search import SearchCall, SearchHit, WebSearch

CACHE_ADAPTER = "search:cache"


def query_key(provider: str, query: str, country: str | None) -> str:
    text = "\x1f".join((provider, " ".join(query.casefold().split()), (country or "").upper()))
    return hashlib.sha256(text.encode()).hexdigest()


class CachedSearch:
    def __init__(self, inner: WebSearch, *, tenant_id: uuid.UUID, max_age_days: int) -> None:
        self._inner = inner
        self._tenant_id = tenant_id
        self._max_age = dt.timedelta(days=max_age_days)
        self.name = inner.name

    def search(self, query: str, *, country: str | None) -> tuple[list[SearchHit], SearchCall]:
        key = query_key(self._inner.name, query, country)
        clock = time.monotonic()
        cached = self._read(key)
        if cached is not None:
            latency = int((time.monotonic() - clock) * 1000)
            return cached, SearchCall(CACHE_ADAPTER, len(cached), Decimal(0), latency, "ok")
        hits, call = self._inner.search(query, country=country)
        if hits:  # an empty answer may be a hiccup: ask again next time
            self._write(key, hits)
        return hits, call

    def _read(self, key: str) -> list[SearchHit] | None:
        newest = dt.datetime.now(dt.UTC) - self._max_age
        with system_session() as db:
            entry = db.scalar(
                select(SearchCacheEntry).where(
                    SearchCacheEntry.tenant_id == self._tenant_id,
                    SearchCacheEntry.query_key == key,
                )
            )
            if entry is None:
                return None
            if entry.created_at < newest:
                db.execute(delete(SearchCacheEntry).where(SearchCacheEntry.id == entry.id))
                db.commit()  # expired: the next answer replaces it
                return None
            rows = entry.hits.get("hits", [])
            return [SearchHit(str(r["url"]), str(r.get("title") or "")) for r in rows]

    def _write(self, key: str, hits: list[SearchHit]) -> None:
        with system_session() as db:
            db.add(
                SearchCacheEntry(
                    tenant_id=self._tenant_id, query_key=key, provider=self._inner.name,
                    hits={"hits": [{"url": h.url, "title": h.title} for h in hits]},
                )
            )  # fmt: skip
            try:
                db.commit()
            except IntegrityError:  # another worker cached the same query first
                db.rollback()
