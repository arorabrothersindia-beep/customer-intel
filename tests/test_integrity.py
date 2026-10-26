import datetime as dt
import uuid

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.crawl.fetcher import FetchError, FetchResult
from app.db.session import system_session
from app.models import IntegrityCheck, ProviderCall, SocialAccount, SocialPost
from app.ops import alerts
from app.sources.base import Adapter, Post
from app.sources.integrity import (
    audit_second_source,
    compare_posts,
    selected_for_audit,
    spot_check_permalinks,
)
from tests.factories import Seed, add_customer, seed_tenant
from tests.test_sources_chain import Scripted

NOW = dt.datetime.now(dt.UTC).replace(microsecond=0)
CAPTIONS = ["New bridal  collection #bridal", "Workshop tour", "Gold studs"]


def _stored(i: int, caption: str, likes: int = 100) -> SocialPost:
    return SocialPost(
        tenant_id=uuid.uuid4(),
        account_id=uuid.uuid4(),
        platform_post_id=f"p{i}",
        permalink=f"https://www.instagram.com/p/{i}/",
        posted_at=NOW - dt.timedelta(days=i * 10),
        caption_excerpt=caption,
        metrics={"likes": likes},
        content_hash="x",
        provider="primary:1",
        fetched_at=NOW,
        last_seen_at=NOW,
    )


def _fetched(i: int, caption: str, likes: int = 100, shift: dt.timedelta | None = None) -> Post:
    return Post(
        f"p{i}",
        f"https://www.instagram.com/p/{i}/",
        NOW - dt.timedelta(days=i * 10) + (shift or dt.timedelta(0)),
        caption=caption,
        metrics={"likes": likes},
    )


def test_compare_posts_counts_each_kind_of_difference() -> None:
    stored = [_stored(i, c) for i, c in enumerate(CAPTIONS)]

    same = [_fetched(0, "new bridal collection #bridal", likes=110), *[
        _fetched(i, c) for i, c in enumerate(CAPTIONS) if i]]  # fmt: skip
    assert compare_posts(stored, same) == {
        "compared": 3, "text": 0, "dates": 0, "counts": 0, "missing": 0}  # fmt: skip

    different = [
        _fetched(0, "Totally different caption"),
        _fetched(1, CAPTIONS[1], shift=dt.timedelta(days=3)),
        _fetched(2, CAPTIONS[2], likes=900),
    ]
    assert compare_posts(stored, different) == {
        "compared": 3, "text": 1, "dates": 1, "counts": 1, "missing": 0}  # fmt: skip

    # p1 falls inside the second source's date span but is absent there.
    assert (
        compare_posts(stored, [_fetched(0, CAPTIONS[0]), _fetched(2, CAPTIONS[2])])["missing"] == 1
    )


def test_audit_sample_is_about_the_configured_share() -> None:
    picked = sum(selected_for_audit(uuid.uuid4(), 0.05) for _ in range(20_000))
    assert 800 < picked < 1200


def _seed_account(seed: Seed, collected_by: str = "primary:1") -> uuid.UUID:
    customer_id = add_customer(seed, "Acme Jewels")
    with system_session() as db:
        account = SocialAccount(tenant_id=seed.tenant_id, customer_id=customer_id,
                                platform="instagram", handle="acmejewels",
                                url="https://www.instagram.com/acmejewels/", match_score=0.9,
                                status="accepted", discovered_via="same_as",
                                account_type="business", collected_at=NOW,
                                collected_by=collected_by)  # fmt: skip
        db.add(account)
        db.flush()
        for i, caption in enumerate(CAPTIONS):
            post = _stored(i, caption)
            post.tenant_id, post.account_id = seed.tenant_id, account.id
            db.add(post)
        db.commit()
        return account.id


@pytest.fixture
def audit_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INTEGRITY_AUDIT_RATIO", "1")
    get_settings.cache_clear()


def _outcomes() -> list[tuple[str, str | None, str]]:
    with system_session() as db:
        return [
            (c.outcome, c.second_adapter, c.kind)
            for c in db.scalars(select(IntegrityCheck).order_by(IntegrityCheck.checked_at))
        ]


@pytest.mark.usefixtures("db_clean", "audit_everything")
def test_second_source_match_is_logged_and_not_repeated() -> None:
    seed = seed_tenant("A", "a@a.test")
    _seed_account(seed)
    second = Scripted("second:1", posts=[_fetched(i, c) for i, c in enumerate(CAPTIONS)])
    sources: dict[str, list[Adapter]] = {"instagram": [Scripted("primary:1"), second]}

    with system_session() as db:
        summary = audit_second_source(db, get_settings(), sources)
        assert summary.outcomes == {"match": 1}
        assert audit_second_source(db, get_settings(), sources).checked == 0  # done until recollect
        call = db.scalars(select(ProviderCall)).one()
    assert (call.adapter, call.run_id) == ("second:1", None)
    assert second.calls == ["posts"]
    assert _outcomes() == [("match", "second:1", "second_source")]


@pytest.mark.usefixtures("db_clean", "audit_everything")
def test_second_source_mismatch_raises_an_alert() -> None:
    seed = seed_tenant("A", "a@a.test")
    _seed_account(seed)
    tampered = [_fetched(0, "Something else entirely"), *[
        _fetched(i, c) for i, c in enumerate(CAPTIONS) if i]]  # fmt: skip
    sources: dict[str, list[Adapter]] = {
        "instagram": [Scripted("primary:1"), Scripted("second:1", posts=tampered)]
    }

    with system_session() as db:
        assert audit_second_source(db, get_settings(), sources).outcomes == {"mismatch": 1}
        check = db.scalars(select(IntegrityCheck)).one()
        assert check.details["text"] == 1
        assert "Something" not in str(check.details)  # counts only, never content
        opened = alerts.evaluate(db, get_settings(), notify=False)
    assert [a.key for a in opened] == ["integrity:primary:1"]


@pytest.mark.usefixtures("db_clean", "audit_everything")
def test_second_source_skipped_or_errored_is_recorded() -> None:
    seed = seed_tenant("A", "a@a.test")
    _seed_account(seed)
    with system_session() as db:
        only_one: dict[str, list[Adapter]] = {"instagram": [Scripted("primary:1")]}
        assert audit_second_source(db, get_settings(), only_one).outcomes == {"skipped": 1}

    seed_b = seed_tenant("B", "b@b.test")
    _seed_account(seed_b)
    failing: dict[str, list[Adapter]] = {
        "instagram": [Scripted("primary:1"), Scripted("second:1", posts="unavailable")]
    }
    with system_session() as db:
        assert audit_second_source(db, get_settings(), failing).outcomes == {"error": 1}


class ScriptedFetcher:
    def __init__(self, answers: dict[str, int | FetchError]) -> None:
        self.answers = answers

    def fetch(self, url: str, *, accept: tuple[str, ...] = ()) -> FetchResult:
        answer = self.answers[url]
        if isinstance(answer, FetchError):
            raise answer
        return FetchResult(url, url, answer, "text/html", b"", False)


@pytest.mark.usefixtures("db_clean")
def test_permalink_spot_check_marks_gone_posts_removed() -> None:
    seed = seed_tenant("A", "a@a.test")
    account_id = _seed_account(seed)
    url = "https://www.instagram.com/p/{}/".format
    fetcher = ScriptedFetcher(
        {url(0): 200, url(1): 404, url(2): FetchError("disallowed by robots.txt", url(2))}
    )

    with system_session() as db:
        summary = spot_check_permalinks(db, get_settings(), fetcher)
        assert summary.outcomes == {"match": 1, "gone": 1, "inconclusive": 1}
        assert spot_check_permalinks(db, get_settings(), fetcher).checked == 0  # rechecked later
        gone = db.scalars(
            select(SocialPost).where(
                SocialPost.account_id == account_id, SocialPost.removed_at.is_not(None)
            )
        ).one()
        assert (gone.platform_post_id, gone.caption_excerpt, gone.raw) == ("p1", None, None)
        reasons = [c.details for c in db.scalars(select(IntegrityCheck))]
    assert {"reason": "disallowed by robots.txt"} in reasons
