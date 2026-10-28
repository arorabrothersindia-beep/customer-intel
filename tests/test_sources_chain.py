import datetime as dt
from decimal import Decimal
from typing import Literal

from app.sources.base import (
    Adapter,
    CallRecord,
    ErrorKind,
    Post,
    ProfileMeta,
    ProfileTarget,
    SourceError,
)
from app.sources.chain import collect

TARGET = ProfileTarget("instagram", "acmejewels", "https://www.instagram.com/acmejewels/")
NOW = dt.datetime.now(dt.UTC)


def _post(i: int, days_ago: int = 1, *, permalink: bool = True) -> Post:
    return Post(
        platform_post_id=f"p{i}",
        permalink=f"https://www.instagram.com/p/{i}/" if permalink else None,
        posted_at=NOW - dt.timedelta(days=days_ago),
        caption=f"post {i}",
    )


class Scripted:
    """An adapter whose answers are scripted; records what it was asked."""

    def __init__(
        self,
        name: str,
        *,
        meta: ProfileMeta | ErrorKind | Exception | None = None,
        posts: list[Post] | ErrorKind | None = None,
        price: str = "0",
    ) -> None:
        self.name = name
        self.meta: ProfileMeta | ErrorKind | Exception = (
            meta if meta is not None else ProfileMeta(account_type="business", posts_count=10)
        )
        self.post_answer: list[Post] | ErrorKind = (
            posts if posts is not None else [_post(1), _post(2)]
        )
        self.price = Decimal(price)
        self.calls: list[str] = []

    def estimate_cost(self, operation: Literal["profile", "posts"], results: int) -> Decimal:
        return self.price * results

    def _record(
        self, op: Literal["profile", "posts"], n: int, error: ErrorKind | None = None
    ) -> CallRecord:
        return CallRecord(self.name, op, n, n, self.price * n, 5, "error" if error else "ok", error)

    def profile(self, target: ProfileTarget) -> tuple[ProfileMeta, CallRecord]:
        self.calls.append("profile")
        if isinstance(self.meta, Exception):
            raise self.meta
        if isinstance(self.meta, str):
            raise SourceError(self.meta, "scripted", self._record("profile", 0, self.meta))
        return self.meta, self._record("profile", 1)

    def posts(self, target: ProfileTarget, limit: int) -> tuple[list[Post], CallRecord]:
        self.calls.append("posts")
        if isinstance(self.post_answer, str):
            raise SourceError(
                self.post_answer, "scripted", self._record("posts", 0, self.post_answer)
            )
        return self.post_answer[:limit], self._record("posts", len(self.post_answer))


def _collect(*adapters: Scripted, budget: str = "15", limit: int = 12):
    chain: list[Adapter] = list(adapters)
    return collect(chain, TARGET, limit=limit, budget_inr=Decimal(budget), inactive_after_days=365)


def test_primary_answers_and_fallback_is_untouched() -> None:
    primary, fallback = Scripted("primary"), Scripted("fallback")

    result = _collect(primary, fallback)

    assert result.activity == "active"
    assert [p.platform_post_id for p in result.posts] == ["p1", "p2"]
    assert (primary.calls, fallback.calls) == (["profile", "posts"], [])
    assert result.adapter == "primary"


def test_retryable_failure_falls_back() -> None:
    for kind in ("unavailable", "rate_limited", "quota", "auth"):
        primary, fallback = Scripted("primary", meta=kind), Scripted("fallback")  # pyright: ignore[reportArgumentType]

        result = _collect(primary, fallback)

        assert result.activity == "active", kind
        assert result.adapter == "fallback"
        assert [c.status for c in result.calls] == ["error", "ok", "ok"]


def test_posts_failure_falls_back_for_posts_only() -> None:
    primary, fallback = Scripted("primary", posts="unavailable"), Scripted("fallback")

    result = _collect(primary, fallback)

    assert result.activity == "active"
    assert fallback.calls == ["posts"]


def test_adapter_crash_is_treated_as_unavailable() -> None:
    result = _collect(Scripted("buggy", meta=KeyError("shape changed")), Scripted("fallback"))

    assert result.adapter == "fallback"


def test_definite_answers_do_not_fall_back() -> None:
    for kind, activity in (("not_found", "not_found"), ("private", "private")):
        fallback = Scripted("fallback")

        result = _collect(Scripted("primary", meta=kind), fallback)  # pyright: ignore[reportArgumentType]

        assert result.activity == activity
        assert fallback.calls == []
        assert result.gap is not None


def test_activity_check_stops_before_paying_for_posts() -> None:
    cases = {
        "private": ProfileMeta(is_private=True, account_type="business"),
        "personal": ProfileMeta(account_type="personal", posts_count=50),
        "empty": ProfileMeta(account_type="business", posts_count=0),
        "inactive": ProfileMeta(account_type="business", last_post_at=NOW - dt.timedelta(days=500)),
    }
    for activity, meta in cases.items():
        adapter = Scripted("primary", meta=meta)

        result = _collect(adapter)

        assert result.activity == activity
        assert adapter.calls == ["profile"], activity  # no paid post fetch
        assert result.gap is not None


def test_inactive_detected_from_posts_when_metadata_has_no_date() -> None:
    result = _collect(Scripted("yt", posts=[_post(1, days_ago=400)]))

    assert result.activity == "inactive"
    assert len(result.posts) == 1  # kept; the report can still cite them


def test_incomplete_items_are_dropped() -> None:
    result = _collect(Scripted("p", posts=[_post(1), _post(2, permalink=False)]))

    assert [p.platform_post_id for p in result.posts] == ["p1"]
    assert result.dropped == 1


def test_budget_cap_stops_paid_calls() -> None:
    expensive = Scripted("primary", price="1")  # Rs 1 per result

    result = _collect(expensive, budget="5", limit=12)

    assert expensive.calls == ["profile"]  # 12 posts would cost Rs 12 > remaining Rs 4
    assert result.gap is not None
    assert "cost cap" in result.gap
    assert result.cost_inr == Decimal(1)


def test_no_sources_switched_on_is_a_gap() -> None:
    result = _collect()

    assert result.activity == "no_source"
    assert result.gap == "Instagram: no data source is set up yet, so posts were not collected"


def test_unapproved_official_sources_count_as_not_set_up() -> None:
    from app.config import get_settings
    from app.sources.chain import build_chains

    settings = get_settings().model_copy(
        update={"provider_primary": None, "provider_fallback": None}
    )
    chains = build_chains(settings)
    assert chains["instagram"] == []  # official adapter pending, no provider configured
    assert chains["facebook"] == []


def test_all_sources_failing_is_a_gap_not_an_error() -> None:
    result = _collect(Scripted("a", meta="unavailable"), Scripted("b", meta="quota"))

    assert result.activity == "unavailable"  # recorded as unavailable, retried next run
    assert result.gap == "Instagram: unavailable (all data sources failed); try again later"
    assert len(result.calls) == 2
