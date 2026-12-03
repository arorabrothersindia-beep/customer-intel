"""M3 end to end: social profiles discovered from confirmed websites, scored, reviewed."""

import re
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.crawl.fetcher import TEXT_TYPES, Fetcher, FetchResult
from app.db.session import system_session
from app.intake.records import CleanRecord
from app.main import create_app
from app.models import AuditLog, Customer, ImportBatch, ResearchRun, SocialAccount
from app.pii.crypto import PiiCipher
from app.pii.vault import build_pii_row
from app.worker import drain
from tests.factories import PASSWORD, Seed, add_user, seed_tenant
from tests.sitekit import serve

pytestmark = pytest.mark.usefixtures("db_clean")

PLATFORM_HOSTS = (
    "instagram.com",
    "facebook.com",
    "youtube.com",
    "linkedin.com",
    "x.com",
    "twitter.com",
    "tiktok.com",
)
CONTACT = {"email": "owner.secret@acme-jewels.test", "phone": "+14155552671"}

ACME_HOME = """<html><head><title>Acme Jewels</title>
<script type="application/ld+json">{"@type":"JewelryStore","name":"Acme Jewels",
 "sameAs":["https://www.instagram.com/acmejewels/"]}</script></head>
<body><header><a href="/contact">Contact us</a></header>
<p>Acme Jewels makes rings in San Francisco. As seen on
 <a href="https://www.facebook.com/someblog">Some Blog</a>.</p>
<footer><a href="https://www.facebook.com/AcmeJewelsSF">Facebook</a>
 <a href="https://www.linkedin.com/in/acme-founder/">Founder</a>
 <p>Site designed by <a href="https://www.instagram.com/webcraft_studio/">WebCraft</a></p></footer>
</body></html>"""
ACME_CONTACT = """<html><body><h1>Contact</h1><p>Acme Jewels, San Francisco.</p>
<p>Watch us: <a href="https://www.youtube.com/@acmejewels">YouTube</a></p></body></html>"""
STAR_HOME = """<html><head><title>Star Diamonds London</title></head><body>
<p>Star Diamonds, London diamond merchants.</p>
<footer><div class="social"><a href="https://instagram.com/sd_ldn_official">IG</a></div></footer>
</body></html>"""


class RecordingFetcher:
    """Wraps the real fetcher and records every URL the pipeline asks for."""

    def __init__(self, inner: Fetcher) -> None:
        self.inner = inner
        self.urls: list[str] = []

    def fetch(self, url: str, *, accept: tuple[str, ...] = TEXT_TYPES) -> FetchResult:
        self.urls.append(url)
        return self.inner.fetch(url, accept=accept)


def _seed(seed: Seed, cipher: PiiCipher) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    rows = {
        "acme": ("Acme Jewels LLC", "acme jewels", "San Francisco", "acme-jewels.test"),
        "star": ("Star Diamonds", "star diamonds", "London", "stardiamonds.test"),
        "noweb": ("Lone Jeweller", "lone jeweller", "Mumbai", None),
    }
    ids: dict[str, uuid.UUID] = {}
    with system_session() as db:
        batch = ImportBatch(
            tenant_id=seed.tenant_id,
            uploaded_by=seed.admin_id,
            file_name="f.csv",
            row_count=len(rows),
            status="imported",
        )
        db.add(batch)
        db.flush()
        for i, (key, (name, ckey, city, domain)) in enumerate(rows.items()):
            customer = Customer(
                tenant_id=seed.tenant_id,
                batch_id=batch.id,
                source_row=i + 2,
                kind="company",
                company_name=name,
                company_key=ckey,
                city=city,
                country="US",
                website_url=f"http://{domain}" if domain else None,
                business_domain=domain,
                quality_score=70,
                status="ready",
            )
            db.add(customer)
            db.flush()
            record = CleanRecord(
                row_number=i + 2,
                kind="company",
                contact_name="Owner Secretname",
                phone_e164=CONTACT["phone"],
                email=CONTACT["email"],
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
            ids[key] = customer.id
        db.commit()
        return batch.id, ids


def _client(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _csrf(client: TestClient, path: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


def _accounts(customer_id: uuid.UUID) -> dict[tuple[str, str], SocialAccount]:
    with system_session() as db:
        return {
            (a.platform, a.handle): a
            for a in db.scalars(
                select(SocialAccount).where(SocialAccount.customer_id == customer_id)
            )
        }


def _run(seed: Seed, batch_id: uuid.UUID) -> RecordingFetcher:
    """Research the whole list from the Customers table's bulk bar, then run the worker."""
    lead = _client("admin@lgd.test")
    with system_session() as db:
        ids = [str(i) for i in db.scalars(select(Customer.id).where(Customer.batch_id == batch_id))]
    queued = lead.post(
        "/customers/bulk",
        data={"csrf_token": _csrf(lead, "/customers"), "action": "research", "customer_ids": ids,
              "next": "/customers"},
    )  # fmt: skip
    assert queued.status_code == 303
    with serve() as (site, fetcher):
        site.html("acme-jewels.test", "/", ACME_HOME)
        site.html("acme-jewels.test", "/contact", ACME_CONTACT)
        site.html("stardiamonds.test", "/", STAR_HOME)
        recorder = RecordingFetcher(fetcher)
        drain(worker_id="w1", fetcher=recorder, settings=get_settings())
    return recorder


def test_profiles_discovered_scored_and_never_queried_by_contact_data(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    batch_id, ids = _seed(seed, cipher)

    recorder = _run(seed, batch_id)

    acme = _accounts(ids["acme"])
    status = {key: a.status for key, a in acme.items()}
    assert status[("instagram", "acmejewels")] == "accepted"  # sameAs + matching handle
    assert status[("facebook", "acmejewelssf")] == "accepted"  # footer + matching handle
    assert status[("youtube", "@acmejewels")] == "accepted"  # contact page + matching handle
    assert status[("facebook", "someblog")] == "review"  # body mention, no name match
    assert status[("instagram", "webcraft_studio")] == "rejected"  # designer credit
    assert status[("linkedin", "in/acme-founder")] == "rejected"  # personal account
    assert acme[("linkedin", "in/acme-founder")].account_type == "personal"

    star = _accounts(ids["star"])
    assert star[("instagram", "sd_ldn_official")].status == "review"  # footer, weak name match
    assert _accounts(ids["noweb"]) == {}

    # FR-7: profiles come only from the customer's own site. A platform is contacted only to
    # check that a profile URL found there still resolves (never a search), and no contact
    # detail appears in any outbound request.
    assert recorder.urls
    found = {a.url for accounts in (acme, star) for a in accounts.values()}
    for url in recorder.urls:
        if any(host in url for host in PLATFORM_HOSTS):
            assert url in found, url  # only the exact profile links taken from the site
        for value in (*CONTACT.values(), "Secretname", "Hidden Lane", "4155552671"):
            assert value not in url, url
    assert "http://acme-jewels.test/contact" in recorder.urls


def test_review_accept_reject_and_manual_add(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    batch_id, ids = _seed(seed, cipher)
    _run(seed, batch_id)
    lead = _client("admin@lgd.test")

    page = lead.get("/review/profiles")
    assert page.status_code == 200
    assert "someblog" in page.text
    assert "sd_ldn_official" in page.text
    assert "webcraft_studio" not in page.text  # rejected items are not in the queue

    star_ig = _accounts(ids["star"])[("instagram", "sd_ldn_official")]
    blog = _accounts(ids["acme"])[("facebook", "someblog")]
    token = _csrf(lead, "/review/profiles")
    lead.post(f"/review/profiles/{star_ig.id}", data={"csrf_token": token, "action": "accept"})
    lead.post(f"/review/profiles/{blog.id}", data={"csrf_token": token, "action": "reject"})
    assert _accounts(ids["star"])[("instagram", "sd_ldn_official")].status == "accepted"
    assert _accounts(ids["acme"])[("facebook", "someblog")].status == "rejected"
    # Accepting continues the research after the social step: the profile is collected and
    # the briefing rewritten. A rejected profile was never used, so nothing reruns.
    assert _latest_run(ids["star"]) == ("queued", "social")
    assert _latest_run(ids["acme"])[0] != "queued"

    founder = _accounts(ids["acme"])[("linkedin", "in/acme-founder")]
    refused = lead.post(
        f"/review/profiles/{founder.id}", data={"csrf_token": token, "action": "accept"}
    )
    assert refused.status_code == 400
    assert "Personal accounts" in refused.text

    for bad in ("https://www.instagram.com/p/abc123/", "https://linkedin.com/in/someone"):
        response = lead.post(
            f"/customers/{ids['noweb']}/profiles", data={"csrf_token": token, "url": bad}
        )
        assert response.status_code == 400
    added = lead.post(
        f"/customers/{ids['noweb']}/profiles",
        data={"csrf_token": token, "url": "https://www.facebook.com/LoneJewellerMumbai"},
    )
    assert added.status_code == 303
    manual = _accounts(ids["noweb"])[("facebook", "lonejewellermumbai")]
    assert (manual.status, manual.discovered_via) == ("accepted", "manual")
    assert _latest_run(ids["noweb"]) == ("queued", "social")

    # Rerunning discovery (from after the website step) never overrides a lead's decision.
    with system_session() as db:
        for run in db.scalars(select(ResearchRun).where(ResearchRun.batch_id == batch_id)):
            run.status, run.step, run.attempts, run.finished_at = "queued", "website", 0, None
        batch = db.get(ImportBatch, batch_id)
        assert batch is not None
        batch.research_status = "running"
        db.commit()
    with serve() as (site, fetcher):
        site.html("acme-jewels.test", "/", ACME_HOME)
        site.html("acme-jewels.test", "/contact", ACME_CONTACT)
        site.html("stardiamonds.test", "/", STAR_HOME)
        drain(worker_id="w2", fetcher=fetcher, settings=get_settings())
    assert _accounts(ids["star"])[("instagram", "sd_ldn_official")].status == "accepted"
    assert _accounts(ids["acme"])[("facebook", "someblog")].status == "rejected"
    assert _accounts(ids["noweb"])[("facebook", "lonejewellermumbai")].status == "accepted"

    with system_session() as db:
        actions = set(db.scalars(select(AuditLog.action)))
    assert {"profile.accepted", "profile.rejected", "profile.added"} <= actions


def _latest_run(customer_id: uuid.UUID) -> tuple[str, str | None]:
    with system_session() as db:
        run = db.scalars(
            select(ResearchRun)
            .where(ResearchRun.customer_id == customer_id)
            .order_by(ResearchRun.created_at.desc())
        ).first()
        assert run is not None
        return run.status, run.step


def test_profile_review_is_lead_only_and_tenant_scoped(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    add_user(seed, "rep@lgd.test", "rep")
    batch_id, ids = _seed(seed, cipher)
    _run(seed, batch_id)
    account = _accounts(ids["star"])[("instagram", "sd_ldn_official")]

    rep = _client("rep@lgd.test")
    # A rep reviews only the companies they searched themselves (D131): not this list's.
    assert "sd_ldn_official" not in rep.get("/review/profiles").text
    refused = rep.post(
        f"/review/profiles/{account.id}",
        data={"csrf_token": _csrf(rep, "/review/profiles"), "action": "accept"},
    )
    assert refused.status_code == 404

    seed_tenant("Other", "admin@other.test")
    intruder = _client("admin@other.test")
    assert "sd_ldn_official" not in intruder.get("/review/profiles").text
    token = _csrf(intruder, "/review/profiles")
    response = intruder.post(
        f"/review/profiles/{account.id}", data={"csrf_token": token, "action": "accept"}
    )
    assert response.status_code == 404
    response = intruder.post(
        f"/customers/{ids['star']}/profiles",
        data={"csrf_token": token, "url": "https://instagram.com/evil"},
    )
    assert response.status_code == 404
    assert _accounts(ids["star"])[("instagram", "sd_ldn_official")].status == "review"
