"""Social media research criteria (D109): what their posts show, interest in lab-grown,
natural and coloured diamonds and custom jewellery, and post images read inline."""

import base64
import datetime as dt
import hashlib
import io
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from app.crawl.fetcher import FetchError, FetchResult
from app.db.session import system_session
from app.llm.router import IMAGE_CHARS, _chars  # pyright: ignore[reportPrivateUsage]
from app.models import Customer, ImportBatch, SocialAccount, SocialPost
from app.reports.generate import PITCH_SYSTEM, build_prompt
from app.research.analyze import inline_image
from app.research.jewelry import jewelry_profile, post_topics
from app.research.profile_types import Evidenced
from app.research.social_signals import social_signals
from tests.factories import seed_tenant

TODAY = dt.date(2026, 11, 25)
NOW = dt.datetime(2026, 11, 25, 12, tzinfo=dt.UTC)


def test_hashtags_name_topics_that_words_miss() -> None:
    assert "lab_grown" in post_topics("Sparkle", ["labgrowndiamonds"])
    assert "simulants" in post_topics("", ["#MoissaniteRing"])
    assert {"coloured", "fancy"} <= post_topics("", ["pinkdiamond"])
    assert "custom" in post_topics("", ["customring"])
    assert "custom" not in post_topics("", ["customerservice"])
    assert "bridal" in post_topics("", ["shesaidyes"])


def test_post_words_follow_the_fact_rules() -> None:
    assert "coloured" in post_topics("Our new yellow diamond pendant")
    assert "lab_grown" not in post_topics("We never use lab-grown stones")
    assert "melee" in post_topics("Tennis bracelet of the week")


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (2400, 1200), (200, 180, 40)).save(out, "PNG")
    return out.getvalue()


class _Fetcher:
    def __init__(self, body: bytes | None, error: bool = False) -> None:
        self.body, self.error = body, error
        self.asked: list[tuple[str, tuple[str, ...]]] = []

    def fetch(self, url: str, *, accept: tuple[str, ...] = ()) -> FetchResult:
        self.asked.append((url, accept))
        if self.error:
            raise FetchError("disallowed by robots.txt", url)
        return FetchResult(url=url, final_url=url, status=200, content_type="image/png",
                           body=self.body or b"", truncated=False)  # fmt: skip


def test_images_are_fetched_by_the_crawler_and_sent_inline_small() -> None:
    fetcher = _Fetcher(_png())
    ctx: Any = SimpleNamespace(fetcher=fetcher)
    source = inline_image(ctx, "https://i.ytimg.com/vi/x/hq.jpg")
    assert source is not None
    assert source["type"] == "base64"
    assert source["media_type"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(source["data"]))) as img:
        assert max(img.size) == 1024  # shrunk before sending
    assert fetcher.asked[0][1][0].startswith("image/")  # asked for an image, robots apply


def test_a_refused_or_broken_image_is_skipped_not_fatal() -> None:
    ctx: Any = SimpleNamespace(fetcher=_Fetcher(None, error=True))
    assert inline_image(ctx, "https://scontent.cdninstagram.com/x.jpg") is None
    ctx = SimpleNamespace(fetcher=_Fetcher(b"<html>not an image</html>"))
    assert inline_image(ctx, "https://cdn.test/x.jpg") is None


def test_an_inline_image_is_estimated_as_an_image_not_its_base64() -> None:
    block = {"type": "image", "source": {"type": "base64", "data": "A" * 400_000}}
    assert _chars(block) == IMAGE_CHARS
    assert _chars({"type": "text", "text": "hello"}) < 40


def _seed_posts(posts: list[tuple[int, str, list[str], int]]) -> uuid.UUID:
    seed = seed_tenant("LGD", "admin@lgd.test")
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="f.csv",
                            row_count=1, status="imported")  # fmt: skip
        db.add(batch)
        db.flush()
        customer = Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=2,
                            kind="company", company_name="Acme Jewels", company_key="acme jewels",
                            quality_score=90, status="ready")  # fmt: skip
        db.add(customer)
        db.flush()
        accounts = {
            status: SocialAccount(
                tenant_id=seed.tenant_id,
                customer_id=customer.id,
                platform="instagram",
                handle=f"acme_{status}",
                url=f"https://www.instagram.com/acme_{status}/",
                match_score=0.9,
                status=status,
                discovered_via="same_as",
                account_type="business",
                collected_at=NOW,
            )
            for status in ("accepted", "rejected")
        }
        db.add_all(accounts.values())
        db.flush()
        extra: tuple[int, str, list[str], int] = (1, "Lab-grown everything #labgrown", [], 999)
        rows = [*posts, extra]  # the last one on a rejected account
        for i, (days, caption, tags, likes) in enumerate(rows):
            account = accounts["rejected" if i == len(rows) - 1 else "accepted"]
            db.add(SocialPost(tenant_id=seed.tenant_id, account_id=account.id,
                              platform_post_id=f"p{i}", permalink=f"https://www.instagram.com/p/{i}/",
                              posted_at=NOW - dt.timedelta(days=days), caption_excerpt=caption,
                              hashtags=tags, metrics={"likes": likes}, media_type="Image",
                              raw={"id": i}, content_hash=hashlib.sha256(b"x").hexdigest(),
                              provider="fake", fetched_at=NOW, last_seen_at=NOW))  # fmt: skip
        db.commit()
        return customer.id


@pytest.mark.usefixtures("db_clean")
def test_what_their_posts_show() -> None:
    customer_id = _seed_posts([
        (3, "Introducing our new collection of lab-grown solitaires", ["labgrowndiamonds"], 120),
        (10, "Custom engagement ring for a happy couple", ["bespoke", "engagementring"], 300),
        (20, "Tennis bracelet in 18k", ["tennisbracelet"], 40),
        (25, "Another lab grown oval", ["labgrown"], 15),
        (200, "Old natural diamond studs", [], 5),
    ])  # fmt: skip
    site = Evidenced(value="Sells lab-grown diamonds.", status="verified",
                     source_url="https://acme.test/", snippet="lab grown diamonds")  # fmt: skip
    jewelry = jewelry_profile([("product", site)])
    with system_session() as db:
        s = social_signals(db, customer_id, None, jewelry, TODAY)

    assert s.platforms == ["Instagram"]
    assert s.posts_read == 5  # the rejected account's post never counts
    assert s.activity == "active"
    assert s.posts_90_days == 4
    mix = [m[:2] for m in s.mix]
    assert mix[:2] == [("Bridal", 2), ("Lab-grown", 2)]  # a tie keeps the topic order
    assert [p.url for p in s.launches] == ["https://www.instagram.com/p/0/"]
    assert s.top_posts[0].engagement == 300
    assert "Custom work" in s.top_posts[0].topics
    levels = {i.key: i.level for i in s.interest}
    assert levels == {"lab_grown": "strong", "natural": "some", "coloured": "none",
                      "custom": "some"}  # fmt: skip
    lab = s.interest[0]
    assert (lab.facts, lab.posts, lab.fact_url) == (1, 2, "https://acme.test/")

    hints = s.hints()
    assert "Posting: active (4 posts in the last 90 days on Instagram" in hints
    assert "lab-grown diamonds strong (1 checked facts, 2 of 5 recent posts)" in hints
    assert 'Recent launch post 2026-11-22: "Introducing our new collection' in hints


@pytest.mark.usefixtures("db_clean")
def test_a_quiet_account_and_no_posts() -> None:
    customer_id = _seed_posts([(400, "Bridal ring", [], 3)])
    with system_session() as db:
        s = social_signals(db, customer_id, None, None, TODAY)
    assert s.activity == "dormant"
    assert s.activity_label == "Quiet"
    assert s.launches == []
    assert all(i.level != "strong" for i in s.interest)


def test_the_pitch_gets_social_signals_as_hints() -> None:
    profile = SimpleNamespace(offering="Lab-grown diamonds", segments="Jewellers",
                              proof_points="", products=[])  # fmt: skip
    claim = SimpleNamespace(status="verified", field="product", text="Sells rings.",
                            stale=False, observed_at=None)  # fmt: skip
    prompt = build_prompt({"C1": claim}, profile, "", "Posting: active.")  # pyright: ignore[reportArgumentType]
    assert prompt.index("<social_signals>") < prompt.index("<customer_facts>")
    assert "<social_signals>" not in build_prompt({"C1": claim}, profile)  # pyright: ignore[reportArgumentType]
    assert "never say counts, percentages or interest levels" in PITCH_SYSTEM


@pytest.mark.usefixtures("db_clean")
def test_lists_answer_live_unless_half_price_mode_is_on() -> None:
    from app.config import get_settings
    from app.models import ResearchRun, Tenant
    from app.research.analyze import batch_key_for

    customer_id = _seed_posts([(3, "Ring", [], 1)])
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        batch = db.get(ImportBatch, customer.batch_id)
        assert batch is not None
        batch.row_count = 40  # a list, not a single lookup
        run = ResearchRun(tenant_id=customer.tenant_id, customer_id=customer.id,
                          batch_id=batch.id, step="collect")  # fmt: skip
        db.add(run)
        db.flush()
        ctx: Any = SimpleNamespace(db=db, customer=customer, run=run, settings=get_settings())
        assert batch_key_for(ctx) is None  # live by default (D110)
        tenant = db.get(Tenant, customer.tenant_id)
        assert tenant is not None
        tenant.settings = {**(tenant.settings or {}), "batch_ai": True}
        db.flush()
        key = batch_key_for(ctx)
        assert key is not None
        assert key.run_id == run.id


def test_best_posts_use_the_platforms_own_players() -> None:
    from app.main import create_app
    from app.research.social_signals import embed_url

    assert embed_url("https://www.instagram.com/p/Cx1A2b3/") == (
        "https://www.instagram.com/p/Cx1A2b3/embed/"
    )
    assert embed_url("https://instagram.com/reel/AbC-9?igshid=1") == (
        "https://www.instagram.com/reel/AbC-9/embed/"
    )
    assert embed_url("https://youtu.be/dQw4w9WgXcQ") == (
        "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ"
    )
    assert embed_url("https://www.facebook.com/acme/posts/1") is None
    from fastapi.testclient import TestClient

    with TestClient(create_app()) as client:
        policy = client.get("/login").headers["content-security-policy"]
    assert "frame-src https://www.instagram.com https://www.youtube-nocookie.com" in policy
    assert "script-src" not in policy  # still only our own scripts (default-src 'self')
