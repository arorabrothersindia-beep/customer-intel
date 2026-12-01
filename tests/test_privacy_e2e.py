"""M7 end to end: suppression, erasure, retention, access export, settings, feedback."""

import datetime as dt
import hashlib
import json
import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.admin.retention import run_retention
from app.config import get_settings
from app.db.base import Base
from app.db.session import get_engine, system_session, tenant_session
from app.llm.router import Completion, Router
from app.main import create_app
from app.models import (
    AuditLog,
    Claim,
    Customer,
    CustomerPii,
    DataQualityIssue,
    DeletionRequest,
    Feedback,
    ImportBatch,
    LLMCall,
    LoginAttempt,
    ProviderCall,
    Report,
    ResearchRun,
    SocialAccount,
    SocialPost,
    Source,
    SuppressionEntry,
    Tenant,
)
from app.pii.crypto import PiiCipher
from app.research.analyze import analyze_step
from app.research.collect import collect_step
from app.research.pipeline import StepContext
from tests.factories import PASSWORD, Seed, add_user, seed_tenant
from tests.test_reports_e2e import seed_customer_with_claims as seed_report_customer
from tests.test_research_queue import NoFetch
from tests.test_sources_chain import Scripted

pytestmark = pytest.mark.usefixtures("db_clean")
NOW = dt.datetime.now(dt.UTC)
EMAIL = "owner.secret@acme-jewels.test"
REAL_EMAIL = "owner.secret@acmejewels.in"


class NoModel:
    """A model that must never be called (the tenant switched the LLM off)."""

    name = "none"

    def complete(self, **kwargs: object) -> Completion:
        raise AssertionError("the language model is switched off")


def _client(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _csrf(client: TestClient, path: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


def _import(seed: Seed, cipher: PiiCipher, csv_text: str) -> uuid.UUID:
    """A list imported with the suggested columns, as intake does for every new customer."""
    from app.config import get_settings
    from app.intake.mapping import suggest_mapping
    from app.intake.service import create_batch, import_batch, load_table

    rows = get_settings().max_upload_rows
    with tenant_session(seed.tenant_id) as db:
        batch, _ = create_batch(
            db, cipher, tenant_id=seed.tenant_id, user_id=seed.admin_id, file_name="list.csv",
            data=csv_text.encode(), max_rows=rows, ip=None,
        )  # fmt: skip
        db.flush()
        headers = load_table(cipher, batch, max_rows=rows).headers
        import_batch(db, cipher, batch=batch, mapping=suggest_mapping(headers),
                     user_id=seed.admin_id, max_rows=rows, ip=None)  # fmt: skip
        db.commit()
        return batch.id


def _enrich(seed: Seed, customer_id: uuid.UUID) -> None:
    """Add everything a researched customer accumulates, so erasure has to reach it all."""
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        account = SocialAccount(
            tenant_id=seed.tenant_id,
            customer_id=customer_id,
            platform="instagram",
            handle="acmejewels",
            url="https://www.instagram.com/acmejewels/",
            match_score=0.9,
            status="accepted",
            discovered_via="same_as",
        )
        db.add(account)
        db.flush()
        post = SocialPost(
            tenant_id=seed.tenant_id,
            account_id=account.id,
            platform_post_id="p1",
            permalink="https://www.instagram.com/p/1/",
            posted_at=NOW,
            caption_excerpt="Bridal week",
            hashtags=[],
            metrics={},
            raw={"a": 1},
            content_hash=hashlib.sha256(b"x").hexdigest(),
            provider="fake",
            fetched_at=NOW,
            last_seen_at=NOW,
        )
        db.add(post)
        db.flush()
        claim = db.scalars(select(Claim).where(Claim.customer_id == customer_id)).first()
        assert claim is not None
        from app.models import Evidence

        db.add(
            Evidence(
                tenant_id=seed.tenant_id,
                claim_id=claim.id,
                source_type="post",
                post_id=post.id,
                quote="Bridal week",
                quote_found=True,
                accessed_at=NOW,
            )
        )
        db.add(
            DataQualityIssue(
                tenant_id=seed.tenant_id,
                customer_id=customer_id,
                code="MISSING_PHONE",
                field="phone",
                severity="info",
                suggestion="Add a phone",
            )
        )
        twin = Customer(
            tenant_id=seed.tenant_id,
            batch_id=customer.batch_id,
            source_row=3,
            kind="company",
            company_name="Acme twin",
            quality_score=50,
            status="merged",
            merged_into_id=customer_id,
        )
        db.add(twin)
        db.add(
            LLMCall(
                tenant_id=seed.tenant_id,
                run_id=run.id,
                customer_id=customer_id,
                task="extract",
                provider="fake",
                model="m",
                prompt_version="v",
                input_tokens=1,
                output_tokens=1,
                cache_read_tokens=0,
                cache_write_tokens=0,
                cost_inr=Decimal("0.5"),
                latency_ms=1,
                status="ok",
            )
        )
        db.add(
            ProviderCall(
                tenant_id=seed.tenant_id,
                run_id=run.id,
                customer_id=customer_id,
                platform="instagram",
                adapter="x",
                operation="posts",
                results=1,
                units=1,
                cost_inr=Decimal("0.1"),
                latency_ms=1,
                status="ok",
            )
        )
        db.add(
            Feedback(
                tenant_id=seed.tenant_id,
                user_id=seed.admin_id,
                customer_id=customer_id,
                claim_id=claim.id,
                subject_text=claim.text,
                verdict="useful",
            )
        )
        db.add(
            Report(
                tenant_id=seed.tenant_id,
                run_id=run.id,
                customer_id=customer_id,
                version=1,
                summary="s",
                summary_claims=[],
                dropped={},
            )
        )
        db.commit()


def test_opt_out_suppresses_existing_and_future_customers(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    with system_session() as db:  # special-use domains like .test fail email validation
        pii = db.get(CustomerPii, customer_id)
        assert pii is not None
        pii.email_bidx = cipher.blind_index("email", REAL_EMAIL)
        db.commit()
    admin = _client("admin@lgd.test")

    form = {
        "csrf_token": _csrf(admin, "/admin/privacy"),
        "kind": "email",
        "value": f"  {REAL_EMAIL.upper()} ",
        "reason": "Asked by phone",
    }
    preview = admin.post("/admin/suppression", data=form)
    assert "skips <b>1 customer</b> in 1 list" in preview.text
    assert 'name="confirm" value="true"' in preview.text
    with system_session() as db:  # nothing changes until confirmed
        assert db.scalar(select(func.count()).select_from(SuppressionEntry)) == 0
    response = admin.post("/admin/suppression", data=form | {"confirm": "true"})
    assert "1 existing customer(s) suppressed" in response.text
    assert REAL_EMAIL not in admin.get("/admin/privacy").text  # the list shows no values
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        assert customer.suppressed
        entry = db.scalars(select(SuppressionEntry)).one()
    assert REAL_EMAIL not in entry.value_hash

    batch_id = _import(
        seed,
        cipher,
        f"Company,E-mail,Country\nAcme Again,{REAL_EMAIL},US\nOther Co,a@other.in,US\n",
    )
    for kind, value in (("domain", "other.in"), ("company", "Third Gems Pvt Ltd")):
        admin.post(
            "/admin/suppression",
            data={"csrf_token": _csrf(admin, "/admin/privacy"), "kind": kind, "value": value,
                  "confirm": "true"},
        )  # fmt: skip
    _import(seed, cipher, "Company,Country\nThird Gems,IN\n")
    with system_session() as db:
        flags = dict(db.execute(select(Customer.company_name, Customer.suppressed)).all())
    assert flags["Acme Again"] is True  # blocked at import
    assert flags["Other Co"] is True  # domain opt-out reached an existing customer
    assert flags["Third Gems"] is True  # company-name opt-out, suffix-insensitive

    from app.research.queue import start_research

    with tenant_session(seed.tenant_id) as db:
        batch = db.get(ImportBatch, batch_id)
        assert batch is not None
        start_research(db, batch=batch, budget_cap_inr=None, user_id=seed.admin_id, ip=None)
        db.commit()
    with system_session() as db:
        queued = db.scalar(
            select(func.count()).select_from(ResearchRun).where(ResearchRun.batch_id == batch_id)
        )
    assert queued == 0

    # Removing an opt-out needs a reason, is logged, and frees the customers it held back.
    with system_session() as db:
        email_entry = db.scalars(
            select(SuppressionEntry).where(SuppressionEntry.kind == "email")
        ).one()
    no_reason = admin.post(
        f"/admin/suppression/{email_entry.id}/remove",
        data={"csrf_token": _csrf(admin, "/admin/privacy")},
    )
    assert no_reason.status_code == 400
    removed = admin.post(
        f"/admin/suppression/{email_entry.id}/remove",
        data={"csrf_token": _csrf(admin, "/admin/privacy"), "reason": "Added by mistake"},
    )
    assert "2 customers can be researched again" in removed.text
    with system_session() as db:
        flags = dict(db.execute(select(Customer.company_name, Customer.suppressed)).all())
        log = db.scalars(select(AuditLog).where(AuditLog.action == "suppression.removed")).one()
    assert (flags["Acme Again"], flags["Other Co"]) == (False, True)  # domain opt-out stays
    assert (log.details or {})["reason"] == "Added by mistake"


def test_erasure_can_start_from_privacy_search_or_the_customers_table(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    admin = _client("admin@lgd.test")

    found = admin.get("/admin/privacy?q=acme").text
    assert f'action="/customers/{customer_id}/deletion-request"' in found
    assert f"/customers/{customer_id}/access-export.json" in found
    assert "No customer matches" in admin.get("/admin/privacy?q=nobody-here").text

    admin.post(
        f"/customers/{customer_id}/deletion-request",
        data={"csrf_token": _csrf(admin, "/admin/privacy"), "reason": "Erasure request"},
    )
    assert "Erasure requested" in admin.get("/admin/privacy?q=acme").text

    rows = admin.get("/customers").text
    assert 'value="erase"' in rows  # row menu offers erasure to admins
    add_user(seed, "rep3@lgd.test", "rep")
    assert 'value="erase"' not in _client("rep3@lgd.test").get("/customers").text


def test_erasure_removes_everything_and_keeps_only_anonymous_records(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    _enrich(seed, customer_id)
    admin = _client("admin@lgd.test")
    report_page = f"/customers/{customer_id}/report"
    assert (
        admin.post(
            f"/customers/{customer_id}/deletion-request",
            data={
                "csrf_token": _csrf(admin, report_page),
                "reason": "Emailed us",
                "suppress": "true",
            },
        ).status_code
        == 303
    )
    with system_session() as db:
        request = db.scalars(select(DeletionRequest)).one()
    assert (request.due_at - request.requested_at).days == 30

    token = _csrf(admin, "/admin/privacy")
    refused = admin.post(f"/admin/deletions/{request.id}/erase", data={"csrf_token": token})
    assert refused.status_code == 400  # confirmation box not ticked
    done = admin.post(
        f"/admin/deletions/{request.id}/erase", data={"csrf_token": token, "confirm": "on"}
    )
    assert "Erased:" in done.text

    # Nothing in any table still points at the customer, except the anonymous ledgers.
    with get_engine().connect() as conn:
        for table in Base.metadata.sorted_tables:
            for column in table.columns:
                if any(fk.column.table.name == "customers" for fk in column.foreign_keys):
                    hits = conn.execute(
                        text(f'SELECT count(*) FROM "{table.name}" WHERE "{column.name}" = :c'),
                        {"c": customer_id},
                    ).scalar_one()
                    assert hits == 0, f"{table.name}.{column.name}"
        assert conn.execute(text("SELECT count(*) FROM customer_pii")).scalar_one() == 0
        assert conn.execute(text("SELECT count(*) FROM social_posts")).scalar_one() == 0
        assert conn.execute(text("SELECT count(*) FROM sources")).scalar_one() == 0
        audit_dump = " ".join(str(r) for r in conn.execute(text("SELECT * FROM audit_log")))
        dr_dump = " ".join(str(r) for r in conn.execute(text("SELECT * FROM deletion_requests")))
    with system_session() as db:
        assert db.scalar(select(func.count()).select_from(LLMCall)) == 1  # cost kept, unlinked
        assert db.scalar(select(func.count()).select_from(ProviderCall)) == 1
        twin = db.scalars(select(Customer)).one()
        assert twin.merged_into_id is None
        request = db.scalars(select(DeletionRequest)).one()
    assert request.status == "completed"
    assert request.summary["customers"] == 1
    assert request.summary["claims"] >= 3
    for secret in (EMAIL, "Owner Secretname", "+14155552671", "Acme Jewels"):
        assert secret not in audit_dump
        assert secret not in dr_dump

    _import(seed, cipher, f"Company,E-mail\nAcme Jewels,{EMAIL}\n")  # re-imported by mistake
    with system_session() as db:
        returned = db.scalars(select(Customer).where(Customer.company_name == "Acme Jewels")).one()
    assert returned.suppressed  # the opt-out taken at erasure blocks it


def test_retention_strips_old_data_and_flags_overdue_requests(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    _enrich(seed, customer_id)
    old = NOW - dt.timedelta(days=400)
    with system_session() as db:
        tenant = db.get(Tenant, seed.tenant_id)
        assert tenant is not None
        tenant.settings = {"retention": {"post_days": 60}}
        db.add(
            SocialPost(
                tenant_id=seed.tenant_id,
                account_id=db.scalars(select(SocialAccount.id)).one(),
                platform_post_id="old",
                permalink="https://www.instagram.com/p/old/",
                posted_at=old,
                caption_excerpt="Old post",
                hashtags=[],
                metrics={},
                raw={"x": 1},
                content_hash="h",
                provider="fake",
                fetched_at=NOW - dt.timedelta(days=61),
                last_seen_at=old,
            )
        )
        page = db.scalars(select(Source)).one()
        page.fetched_at = NOW - dt.timedelta(days=31)
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        run.created_at = old
        run.status = "done"  # a finished run; one still being worked on keeps its claims
        db.execute(text("UPDATE reports SET created_at = :t"), {"t": old})
        db.add(
            LoginAttempt(
                email="x@y.test",
                ip="1.1.1.1",
                succeeded=False,
                attempted_at=NOW - dt.timedelta(days=2),
            )
        )
        db.add(
            DeletionRequest(
                tenant_id=seed.tenant_id,
                customer_id=customer_id,
                subject_label="row 2",
                due_at=NOW - dt.timedelta(days=1),
                requested_at=NOW - dt.timedelta(days=31),
                reason="r",
                suppress=False,
            )
        )
        db.commit()

    counts = run_retention()[str(seed.tenant_id)]

    assert counts == {
        "posts_stripped": 1,
        "pages_stripped": 1,
        "reports_deleted": 1,
        "claims_deleted": 4,
        "uploads_cleared": 0,
        "chats_deleted": 0,
        "chat_details_cleared": 0,
        "batch_answers_cleared": 0,  # audit M7
        "search_cache_deleted": 0,  # audit M7
        "deletions_overdue": 1,
    }
    with system_session() as db:
        posts = {p.platform_post_id: p for p in db.scalars(select(SocialPost))}
        assert posts["old"].caption_excerpt is None
        assert posts["old"].raw is None
        assert posts["old"].permalink  # link and date kept
        assert posts["p1"].caption_excerpt == "Bridal week"  # recent post untouched
        page = db.scalars(select(Source)).one()
        assert page.text is None
        assert page.raw == b""
        assert db.scalar(select(func.count()).select_from(LoginAttempt)) == 0
    admin = _client("admin@lgd.test")
    assert "Overdue" in admin.get("/admin/privacy").text


def test_access_export_is_complete_logged_and_admin_only(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    _enrich(seed, customer_id)
    add_user(seed, "rep@lgd.test", "rep")
    admin = _client("admin@lgd.test")

    response = admin.get(f"/customers/{customer_id}/access-export.json")

    assert response.status_code == 200
    data = json.loads(response.content)
    assert data["contact"]["email"] == EMAIL
    assert data["social_accounts"][0]["posts"][0]["caption_excerpt"] == "Bridal week"
    assert {c["status"] for c in data["claims"]} >= {"verified", "unverified"}
    assert data["feedback"][0]["verdict"] == "useful"
    with system_session() as db:
        actions = list(db.scalars(select(AuditLog.action)))
    assert "pii.viewed" in actions
    assert "export.access" in actions
    assert (
        _client("rep@lgd.test").get(f"/customers/{customer_id}/access-export.json").status_code
        == 403
    )
    seed_tenant("Other", "admin@other.test")
    assert (
        _client("admin@other.test").get(f"/customers/{customer_id}/access-export.json").status_code
        == 404
    )


def test_settings_switch_sources_llm_and_caps(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    _enrich(seed, customer_id)
    admin = _client("admin@lgd.test")
    form = {
        "csrf_token": _csrf(admin, "/admin/settings"),
        "monthly_budget_inr": "2500",
        "per_customer_cap_inr": "9",
        "report_days": "365",
        "post_days": "90",
        "page_text_days": "30",
        "src_instagram_provider_fallback": "on",
        "src_youtube_youtube_api": "on",
        "batch_ai": "on",
    }

    assert admin.post("/admin/settings", data={**form, "post_days": "abc"}).status_code == 400
    assert admin.post("/admin/settings", data=form).status_code == 303

    with system_session() as db:
        tenant = db.get(Tenant, seed.tenant_id)
        assert tenant is not None
        assert tenant.monthly_budget_inr == Decimal("2500")
        assert tenant.settings["per_customer_cap_inr"] == "9"
        assert tenant.settings["llm_enabled"] is False
        assert tenant.settings["batch_ai"] is True  # half-price mode chosen (D110)
        assert "provider_primary" in tenant.settings["disabled_sources"]["instagram"]
        customer = db.get(Customer, customer_id)
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        primary, fallback = (
            Scripted("provider_primary:apify:1"),
            Scripted("provider_fallback:apify:1"),
        )
        assert customer is not None
        ctx = StepContext(
            db,
            run,
            customer,
            NoFetch(),
            get_settings(),
            {"instagram": [primary, fallback]},
            Router(NoModel(), get_settings()),
        )
        collect_step(ctx)
        analyzed = analyze_step(ctx)
    assert primary.calls == []  # switched off for this tenant
    assert fallback.calls == ["profile", "posts"]
    assert analyzed.gaps == ["Analysis skipped: the language model is switched off"]
    with system_session() as db:
        changed = db.scalars(select(AuditLog).where(AuditLog.action == "settings.changed")).one()
    assert changed.details["after"]["llm_enabled"] is False


def test_rep_feedback_on_claims_and_profiles(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    _enrich(seed, customer_id)
    add_user(seed, "rep@lgd.test", "rep")
    with system_session() as db:
        claim = db.scalars(select(Claim).where(Claim.status == "verified")).first()
        account = db.scalars(select(SocialAccount)).one()
        assert claim is not None
    rep = _client("rep@lgd.test")
    token = _csrf(rep, "/customers")

    ok = rep.post(
        "/feedback",
        data={
            "csrf_token": token,
            "claim_id": str(claim.id),
            "verdict": "outdated",
            "note": "Moved to Mumbai",
        },
    )
    assert ok.status_code == 303
    assert (
        rep.post(
            "/feedback",
            data={"csrf_token": token, "account_id": str(account.id), "verdict": "wrong_profile"},
        ).status_code
        == 303
    )
    assert rep.post("/feedback", data={"csrf_token": token, "verdict": "useful"}).status_code == 400
    assert (
        rep.post(
            "/feedback",
            data={"csrf_token": token, "claim_id": str(claim.id), "verdict": "wrong_profile"},
        ).status_code
        == 404
    )
    page = _client("admin@lgd.test").get("/admin/feedback").text
    assert "Moved to Mumbai" in page
    assert "wrong profile" in page
    assert rep.get("/admin/feedback").status_code == 403

    seed_tenant("Other", "admin@other.test")
    intruder = _client("admin@other.test")
    response = intruder.post(
        "/feedback",
        data={
            "csrf_token": _csrf(intruder, "/customers"),
            "claim_id": str(claim.id),
            "verdict": "wrong",
        },
    )
    assert response.status_code == 404


def test_a_wrong_profile_flag_can_be_undone_by_its_author_or_an_admin(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    _enrich(seed, customer_id)
    add_user(seed, "rep@lgd.test", "rep")
    add_user(seed, "rep2@lgd.test", "rep")
    with system_session() as db:
        account = db.scalars(select(SocialAccount)).one()
    rep = _client("rep@lgd.test")
    token = _csrf(rep, "/customers")
    report = f"/customers/{customer_id}/report"

    page = rep.get(report).text
    assert 'data-confirm="Flag ' in page  # asked first, so a stray click does nothing
    rep.post(
        "/feedback",
        data={"csrf_token": token, "account_id": str(account.id), "verdict": "wrong_profile"},
    )
    page = rep.get(report).text
    assert "Flagged as wrong" in page
    undo = re.search(r'action="/feedback/([0-9a-f-]+)/undo"', page)
    assert undo
    with system_session() as db:
        still = db.get(SocialAccount, account.id)
        assert still is not None
        assert still.status == "accepted"  # a flag changes nothing

    other = _client("rep2@lgd.test")
    denied = other.post(
        f"/feedback/{undo.group(1)}/undo", data={"csrf_token": _csrf(other, "/customers")}
    )
    assert denied.status_code == 403
    done = rep.post(f"/feedback/{undo.group(1)}/undo", data={"csrf_token": token, "next": report})
    assert done.headers["location"] == f"{report}?done=feedback_removed"
    assert "Flagged as wrong" not in rep.get(report).text
    with system_session() as db:
        assert db.scalars(select(AuditLog).where(AuditLog.action == "feedback.removed")).one()

    rep.post(
        "/feedback",
        data={"csrf_token": token, "account_id": str(account.id), "verdict": "wrong_profile"},
    )
    admin = _client("admin@lgd.test")
    page = admin.get("/admin/feedback").text
    flag = re.search(r'action="/feedback/([0-9a-f-]+)/undo"', page)
    assert flag  # admins remove any flag from Rep feedback
    removed = admin.post(
        f"/feedback/{flag.group(1)}/undo",
        data={"csrf_token": _csrf(admin, "/customers"), "next": "/admin/feedback"},
    )
    assert removed.headers["location"] == "/admin/feedback?done=feedback_removed"
    assert flag.group(1) not in admin.get("/admin/feedback").text


def test_an_erasure_survives_a_restore_through_the_erasure_log(cipher: PiiCipher) -> None:
    """Audit M6: a restore puts back the database of the snapshot night, and with it customers
    erased since. The erasure log, outside the database, is replayed after the restore."""
    from app.admin import erasure_log
    from app.admin.deletion import erase, request_deletion
    from app.models import Customer, CustomerPii, SuppressionEntry

    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        request = request_deletion(db, customer=customer, reason="Emailed us", suppress=True,
                                   user_id=seed.admin_id, ip=None)  # fmt: skip
        erase(db, cipher, request=request, user_id=seed.admin_id, ip=None)
        db.commit()
        opt_outs = sorted((e.kind, e.value_hash) for e in db.scalars(select(SuppressionEntry)))
    (line,) = erasure_log.entries()
    assert line["customer_id"] == str(customer_id)
    logged = [(str(kind), str(value_hash)) for kind, value_hash in line["suppress"]]
    assert sorted(logged) == opt_outs  # ids and hashes only
    assert "@" not in json.dumps(line)  # no contact detail in the log

    # The restore: an older snapshot has the customer (same id, contact vault and all) and
    # not the opt-outs. Rebuilt here as a restore would: the rows come back under their ids.
    restored = seed_report_customer(seed, cipher)
    with system_session() as db:
        db.execute(text("DELETE FROM suppression_list"))
        db.commit()
    erasure_log.record(tenant_id=seed.tenant_id, customer_id=restored)  # the erased id, as logged
    customer_id = restored

    with system_session() as db:
        counts = erasure_log.replay(db, cipher)
        db.commit()
        assert counts == {"opt_outs": len(opt_outs), "erased": 1}
        assert db.get(Customer, customer_id) is None
        assert db.get(CustomerPii, customer_id) is None
        again = sorted((e.kind, e.value_hash) for e in db.scalars(select(SuppressionEntry)))
    assert again == opt_outs
    with system_session() as db:  # replaying twice changes nothing
        assert erasure_log.replay(db, cipher)["erased"] == 0
