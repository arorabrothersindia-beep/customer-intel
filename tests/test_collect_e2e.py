"""M4 end to end: collection through real adapters over fake HTTP, with the database."""

import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import ProviderConfig, Settings, get_settings
from app.db.session import system_session, tenant_session
from app.intake.records import CleanRecord
from app.models import (
    Customer,
    ImportBatch,
    ProviderCall,
    ResearchRun,
    SocialAccount,
    SocialPost,
)
from app.pii.crypto import PiiCipher
from app.pii.vault import build_pii_row
from app.research.queue import refresh_social
from app.research.steps import DEFAULT_STEPS
from app.sources.chain import build_chains
from app.worker import drain
from tests.factories import Seed, seed_tenant
from tests.fakes import (
    IG_PROFILE,
    Recorder,
    client,
    ig_post,
    json_response,
    provider_api,
    provider_config_json,
    youtube_api,
    youtube_video,
)

pytestmark = pytest.mark.usefixtures("db_clean")

SECRETS = [
    "owner.secret@acme-jewels.test",
    "+14155552671",
    "4155552671",
    "Owner Secretname",
    "1 Hidden Lane",
]
FB_PAGE = {
    "title": "Acme Jewels SF",
    "categories": ["Jewelry & watches store"],
    "followers": 900,
    "intro": "Rings since 1999",
    "website": "acme-jewels.test",
}
FB_POSTS = [
    {
        "postId": "fb1",
        "url": "https://www.facebook.com/acmejewelssf/posts/fb1",
        "time": "2026-10-05T12:00:00Z",
        "text": "Open late on Friday",
        "likes": 12,
        "comments": 1,
    },
    {"postId": "fb2", "url": None, "time": "2026-10-04T12:00:00Z", "text": "no permalink"},
]


class World:
    """Fake YouTube API, a cheap primary provider (Facebook broken) and a reliable fallback."""

    def __init__(self) -> None:
        self.recorder = Recorder()
        self.ig_items = [
            ig_post("A1", "2026-10-02T09:00:00.000Z", "New #bridal line"),
            ig_post("A2", "2026-09-30T09:00:00.000Z", "Workshop day"),
            ig_post("A3", "2026-09-20T09:00:00.000Z", "Gold studs"),
        ]
        self.videos = [youtube_video("v1", "2026-10-10T10:00:00Z", "Bridal sets")]
        self.primary_facebook_status = 500

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "www.googleapis.com":
            return youtube_api(self.videos)(request)
        if host == "api.apify.com":  # primary
            return provider_api(
                {
                    "cheap~ig-profile": [IG_PROFILE],
                    "cheap~ig-posts": self.ig_items,
                    "cheap~fb-page": lambda body: json_response({}, self.primary_facebook_status),
                    "cheap~fb-posts": lambda body: json_response({}, self.primary_facebook_status),
                }
            )(request)
        if host == "fallback.test":
            return provider_api({"good~fb-page": [FB_PAGE], "good~fb-posts": FB_POSTS})(request)
        return json_response({}, 404)

    def settings(self, *, primary_price: str = "4") -> Settings:
        primary = provider_config_json(
            {
                "instagram_profile": "cheap~ig-profile",
                "instagram_posts": "cheap~ig-posts",
                "facebook_profile": "cheap~fb-page",
                "facebook_posts": "cheap~fb-posts",
            },
            price=primary_price,
        )
        fallback: dict[str, Any] = json.loads(
            provider_config_json(
                {"facebook_profile": "good~fb-page", "facebook_posts": "good~fb-posts"}, price="90"
            )
        )
        fallback["base_url"] = "https://fallback.test"
        return get_settings().model_copy(
            update={
                "youtube_api_key": SecretStr("yt-key"),  # model_copy does not validate
                "provider_primary": ProviderConfig.model_validate_json(primary),
                "provider_fallback": ProviderConfig.model_validate(fallback),
            }
        )

    def run(self, settings: Settings) -> None:
        sources = build_chains(settings, client=client(self.handler, self.recorder))
        drain(  # website, social and collect only; analysis is covered in test_analyze_e2e
            worker_id="w1",
            fetcher=None,  # pyright: ignore[reportArgumentType]
            settings=settings,
            sources=sources,
            steps=[s for s in DEFAULT_STEPS if s[0] != "analyze"],
        )


def _seed(seed: Seed, cipher: PiiCipher) -> uuid.UUID:
    with system_session() as db:
        batch = ImportBatch(
            tenant_id=seed.tenant_id,
            uploaded_by=seed.admin_id,
            file_name="f.csv",
            row_count=1,
            status="imported",
            research_status="running",
        )
        db.add(batch)
        db.flush()
        customer = Customer(
            tenant_id=seed.tenant_id,
            batch_id=batch.id,
            source_row=2,
            kind="company",
            company_name="Acme Jewels",
            company_key="acme jewels",
            city="San Francisco",
            country="US",
            quality_score=90,
            status="ready",
            website_status="confirmed",
            resolved_website="https://acme-jewels.test",
            business_domain="acme-jewels.test",
        )
        db.add(customer)
        db.flush()
        record = CleanRecord(
            row_number=2,
            kind="company",
            contact_name="Owner Secretname",
            phone_e164="+14155552671",
            email="owner.secret@acme-jewels.test",
            address="1 Hidden Lane",
        )
        db.add(
            build_pii_row(
                cipher,
                tenant_id=seed.tenant_id,
                customer_id=customer.id,
                record=record,
                source="test",
            )
        )
        for platform, handle, url in (
            ("instagram", "acmejewels", "https://www.instagram.com/acmejewels/"),
            ("facebook", "acmejewelssf", "https://www.facebook.com/acmejewelssf"),
            ("youtube", "@acmejewels", "https://www.youtube.com/@acmejewels"),
            ("linkedin", "company/acme", "https://www.linkedin.com/company/acme/"),
        ):
            db.add(
                SocialAccount(
                    tenant_id=seed.tenant_id,
                    customer_id=customer.id,
                    platform=platform,
                    handle=handle,
                    url=url,
                    match_score=0.9,
                    status="accepted",
                    discovered_via="placement",
                )
            )
        # The run already did website + social; collection is next.
        db.add(
            ResearchRun(
                tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch.id, step="social"
            )
        )
        db.commit()
        return customer.id


def _accounts(customer_id: uuid.UUID) -> dict[str, SocialAccount]:
    with system_session() as db:
        return {
            a.platform: a
            for a in db.scalars(
                select(SocialAccount).where(SocialAccount.customer_id == customer_id)
            )
        }


def _posts(platform: str) -> dict[str, SocialPost]:
    with system_session() as db:
        return {
            p.platform_post_id: p
            for p in db.scalars(
                select(SocialPost).join(SocialAccount).where(SocialAccount.platform == platform)
            )
        }


def _run_row() -> ResearchRun:
    with system_session() as db:
        return db.scalars(select(ResearchRun)).one()


def test_collects_with_fallback_logs_cost_and_never_sends_contact_data(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = _seed(seed, cipher)
    world = World()

    world.run(world.settings())

    accounts = _accounts(customer_id)
    assert accounts["instagram"].activity == "active"
    assert accounts["instagram"].collected_by == "provider_primary:apify:1"
    assert accounts["instagram"].account_type == "business"
    assert accounts["facebook"].activity == "active"
    assert accounts["facebook"].collected_by == "provider_fallback:apify:1"  # primary failed
    assert accounts["youtube"].activity == "active"
    assert accounts["linkedin"].collected_at is None  # stored link only, never collected

    ig = _posts("instagram")
    assert set(ig) == {"id-A1", "id-A2", "id-A3"}
    first = ig["id-A1"]
    assert first.raw is not None
    assert (
        first.content_hash
        == hashlib.sha256(json.dumps(first.raw, sort_keys=True, default=str).encode()).hexdigest()
    )
    assert first.caption_excerpt == "New #bridal line"
    assert set(_posts("facebook")) == {"fb1"}  # SI-2: the item without a permalink was dropped
    assert set(_posts("youtube")) == {"v1"}

    with system_session() as db:
        calls = db.scalars(select(ProviderCall).order_by(ProviderCall.created_at)).all()
    assert {(c.platform, c.adapter, c.status) for c in calls} >= {
        ("facebook", "provider_primary:apify:1", "error"),
        ("facebook", "provider_fallback:apify:1", "ok"),
        ("youtube", "youtube_api:1", "ok"),
    }
    run = _run_row()
    assert run.cost_inr == sum((c.cost_inr for c in calls), Decimal(0))
    assert run.cost_inr > 0
    assert run.status == "done"

    sent = world.recorder.everything_sent()
    for secret in SECRETS:
        assert secret not in sent, secret
    assert "linkedin" not in sent


def test_cache_then_manual_refresh_marks_disappeared_posts(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = _seed(seed, cipher)
    world = World()
    world.run(world.settings())

    # Within 30 days a rerun (e.g. after a review decision) makes no source calls.
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        run.status, run.step = "queued", "social"
        batch = db.get(ImportBatch, run.batch_id)
        assert batch is not None
        batch.research_status = "running"
        db.commit()
    before = len(world.recorder.requests)
    world.run(world.settings())
    assert len(world.recorder.requests) == before

    # A2 was deleted; A1's caption was edited and its likes moved.
    world.ig_items = [
        ig_post("A1", "2026-10-02T09:00:00.000Z", "EDITED caption", likesCount=99),
        ig_post("A3", "2026-09-20T09:00:00.000Z", "Gold studs"),
    ]
    with tenant_session(seed.tenant_id) as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        assert refresh_social(db, customer=customer, user_id=seed.admin_id, ip=None)
        db.commit()
    world.run(world.settings())

    ig = _posts("instagram")
    assert ig["id-A2"].removed_at is not None
    assert ig["id-A2"].caption_excerpt is None
    assert ig["id-A2"].raw is None
    assert ig["id-A1"].caption_excerpt == "New #bridal line"  # first capture is immutable
    assert ig["id-A1"].metrics["likes"] == 99  # counters refresh
    assert ig["id-A3"].removed_at is None


def test_per_customer_cap_stops_paid_collection(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    _seed(seed, cipher)
    world = World()
    world.primary_facebook_status = 404

    # Rs 1,000 per 1,000 results: a 12-post fetch would cost Rs 12 on top of the profile.
    world.run(
        world.settings(primary_price="1000").model_copy(
            update={"per_customer_cap_inr": Decimal("5")}
        )
    )

    run = _run_row()
    assert run.cost_inr <= Decimal("5")
    assert any("cost cap" in gap for gap in run.gaps["items"])
    assert _posts("instagram") == {}
