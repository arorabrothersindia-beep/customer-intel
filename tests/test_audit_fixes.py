"""Regression tests for the full-audit fixes (D86): one test per fixed finding, named after it."""

import datetime as dt
import io
import re
import uuid
import zipfile
from collections import Counter
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import func, select, text

from app.admin.retention import ABANDONED_UPLOAD_DAYS, run_retention
from app.auth.service import set_active
from app.calls import log_call, today
from app.config import get_settings
from app.db.session import system_session, tenant_session
from app.intake.erp import parse_date
from app.intake.parse import IntakeError, read_table
from app.intake.repair import repair_customer
from app.main import create_app
from app.models import (
    AuditLog,
    CallLog,
    Claim,
    Customer,
    DuplicateCandidate,
    ImportBatch,
    ProductProfile,
    Report,
    ResearchRun,
    Source,
    User,
)
from app.ops.quality import _gap_kind  # pyright: ignore[reportPrivateUsage]
from app.pii.crypto import PiiCipher
from app.reports.erp_facts import tailoring
from app.reports.generate import Cited, _Validator, build_prompt, uncode  # pyright: ignore[reportPrivateUsage]
from app.research.jewelry import jewelry_profile
from app.research.pipeline import WEBSITE_ADAPTER, StepContext, StepResult, _stored  # pyright: ignore[reportPrivateUsage]
from app.research.profile_types import Evidenced
from app.research.queue import (
    claim_next,
    customer_run_counts,
    process_run,
    regenerate_report,
    requeue_after_review,
    set_research_status,
)
from app.research.website_recheck import recheck_search_websites
from app.web.call_queue import due_follow_ups, load_queue
from tests.factories import add_user, seed_tenant
from tests.test_calls import briefed, post_call, signed_in
from tests.test_reports_e2e import seed_customer_with_claims
from tests.test_research_queue import NoFetch, drain_steps, make_batch, start_batch

pytestmark = pytest.mark.usefixtures("db_clean")
NOW = dt.datetime.now(dt.UTC)


# --- intake --------------------------------------------------------------------------------


def _xlsx(rows: list[list[object]]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_ux1_excel_dates_are_read_as_dates() -> None:
    data = _xlsx(
        [
            ["Name", "DateIn", "Last Sales"],
            ["Acme", dt.datetime(2023, 1, 5), dt.datetime(2022, 5, 5, 11, 51, 59)],
        ]
    )
    table = read_table("list.xlsx", data, max_rows=10)
    _, cells = table.rows[0]
    assert parse_date(cells[1]) == dt.date(2023, 1, 5)
    assert parse_date(cells[2]) == dt.date(2022, 5, 5)
    # Values stored before the fix kept ISO's "T" form; they parse too.
    assert parse_date("2022-05-05T11:51:59") == dt.date(2022, 5, 5)


def _inflated(rows: int) -> bytes:
    """A tiny workbook whose sheet claims to be A1:XFD<rows>."""
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet["A1"] = "Name"
    sheet.cell(row=rows, column=1, value="x")
    buffer = io.BytesIO()
    workbook.save(buffer)
    source = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            body = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                body = re.sub(rb'<dimension ref="[^"]+"', b'<dimension ref="A1:XFD%d"' % rows, body)
            target.writestr(item, body)
    return out.getvalue()


def test_sec1_a_declared_sheet_size_is_ignored() -> None:
    table = read_table("bomb.xlsx", _inflated(3000), max_rows=10)
    assert table.headers == ["Name"]
    assert table.rows == [(3000, ["x"])]
    with pytest.raises(IntakeError, match="too many rows"):
        read_table("bomb.xlsx", _inflated(1_048_576), max_rows=10)


def test_sec1_too_many_filled_rows_stop_early() -> None:
    data = _xlsx([["Name"], *([f"Co {i}"] for i in range(20))])
    with pytest.raises(IntakeError, match="limit is 5"):
        read_table("list.xlsx", data, max_rows=5)


def test_feat8_editing_the_name_reaches_research_and_the_queue(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    with tenant_session(seed.tenant_id) as db:
        customer = db.scalars(select(Customer).where(Customer.batch_id == batch_id)).one()
        customer.trading_name = "Old Name"
        repair_customer(
            db, cipher, customer=customer, user_id=seed.admin_id, ip=None,
            values={"company_name": "Bright Gems Inc DBA Bright Gems", "website": "",
                    "city": "Austin", "country": "US"},
        )  # fmt: skip
        assert customer.trading_name == "Bright Gems"
        assert customer.legal_name == "Bright Gems Inc"


# --- retention -----------------------------------------------------------------------------


def test_feat2_retention_keeps_the_claims_of_a_recent_briefing(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    with system_session() as db:
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        run.created_at = NOW - dt.timedelta(days=400)  # first researched long ago
        run.status = "done"  # refreshed since: its briefing is days old
        db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer_id,
                      version=1, summary_claims=[], pitch={}, dropped={}))  # fmt: skip
        db.commit()

    counts = run_retention()[str(seed.tenant_id)]

    assert counts["reports_deleted"] == 0
    assert counts["claims_deleted"] == 0
    with system_session() as db:
        assert db.scalar(select(func.count()).select_from(Claim)) == 4


def test_sec8_an_abandoned_upload_loses_its_file() -> None:
    seed = seed_tenant("A", "a@a.test")
    with system_session() as db:
        old = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="o.csv",
                          row_count=1, file_enc=b"secret", status="uploaded")  # fmt: skip
        new = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="n.csv",
                          row_count=1, file_enc=b"secret", status="uploaded")  # fmt: skip
        db.add_all([old, new])
        db.flush()
        db.execute(
            text("UPDATE import_batches SET created_at = :t WHERE id = :i"),
            {"t": NOW - dt.timedelta(days=ABANDONED_UPLOAD_DAYS + 1), "i": old.id},
        )
        db.commit()
        old_id, new_id = old.id, new.id

    assert run_retention()[str(seed.tenant_id)]["uploads_cleared"] == 1
    with system_session() as db:
        assert (db.get(ImportBatch, old_id) or ImportBatch()).file_enc is None
        assert (db.get(ImportBatch, new_id) or ImportBatch()).file_enc == b"secret"


def test_robust1_a_page_emptied_by_retention_is_not_a_stored_copy() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    with system_session() as db:
        customer = db.scalars(select(Customer).where(Customer.batch_id == batch_id)).one()
        db.add(Source(tenant_id=seed.tenant_id, customer_id=customer.id, url="https://a.test/",
                      final_url="https://a.test/", fetched_at=NOW, http_status=200,
                      content_type="text/html", content_hash="h", raw=b"", text=None,
                      adapter=WEBSITE_ADAPTER))  # fmt: skip
        db.flush()
        ctx = cast(StepContext, SimpleNamespace(db=db, customer=customer))
        assert _stored(ctx, "https://a.test/") is None
        db.add(Source(tenant_id=seed.tenant_id, customer_id=customer.id, url="https://a.test/",
                      final_url="https://a.test/", fetched_at=NOW, http_status=200,
                      content_type="text/html", content_hash="h2", raw=b"<p>Gems</p>",
                      text="Gems", adapter=WEBSITE_ADAPTER))  # fmt: skip
        db.flush()
        stored = _stored(ctx, "https://a.test/")
        assert stored is not None
        assert stored.raw == b"<p>Gems</p>"


# --- research queue ------------------------------------------------------------------------


def _one_run(batch_id: uuid.UUID) -> ResearchRun:
    with system_session() as db:
        return db.scalars(select(ResearchRun).where(ResearchRun.batch_id == batch_id)).one()


def test_robust2_a_review_requeue_starts_its_attempts_again() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        run.status, run.attempts, run.error = "review", 3, "TypeError during step after start"
        db.commit()
    with tenant_session(seed.tenant_id) as db:
        requeue_after_review(db, customer=db.scalars(select(Customer)).one())
        db.commit()
    run = _one_run(batch_id)
    assert (run.status, run.attempts, run.error) == ("queued", 0, None)


def test_robust2_pausing_is_not_a_failed_attempt() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    settings = get_settings()
    for _ in range(settings.run_max_attempts + 2):
        run_id = claim_next("w1", settings)
        assert run_id is not None  # never "Gave up after repeated failures"
        with tenant_session(seed.tenant_id) as db:
            batch = db.get(ImportBatch, batch_id)
            assert batch is not None
            set_research_status(db, batch=batch, action="pause", user_id=seed.admin_id, ip=None)
            db.commit()
        process_run(run_id, worker_id="w1", fetcher=NoFetch(), settings=settings,
                    steps=[("x", lambda ctx: StepResult())])  # fmt: skip
        with tenant_session(seed.tenant_id) as db:
            batch = db.get(ImportBatch, batch_id)
            assert batch is not None
            set_research_status(db, batch=batch, action="resume", user_id=seed.admin_id, ip=None)
            db.commit()
    assert _one_run(batch_id).attempts == 0


def test_data1_an_error_retried_past_is_cleared() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    calls = Counter[str]()

    def flaky(ctx: StepContext) -> StepResult:
        calls["x"] += 1
        if calls["x"] == 1:
            raise RuntimeError("once")
        return StepResult()

    drain_steps([("x", flaky)])
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        assert run.error is not None
        run.next_attempt_at = NOW  # skip the back-off
        db.commit()
    drain_steps([("x", flaky)])
    run = _one_run(batch_id)
    assert (run.status, run.error) == ("done", None)


def test_robust3_a_rewrite_on_a_cancelled_list_runs() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 1)
    start_batch(seed, batch_id)
    drain_steps([("analyze", lambda ctx: StepResult())])
    with tenant_session(seed.tenant_id) as db:
        batch = db.get(ImportBatch, batch_id)
        assert batch is not None
        batch.research_status = "cancelled"
        assert regenerate_report(
            db, customer=db.scalars(select(Customer)).one(), user_id=seed.admin_id, ip=None
        )
        db.commit()
    calls = Counter[str]()
    drain_steps([("analyze", lambda ctx: StepResult()),
                 ("report", lambda ctx: calls.update(["report"]) or StepResult())])  # fmt: skip
    assert calls["report"] == 1
    assert _one_run(batch_id).status == "done"


def test_feat1_list_progress_counts_customers_not_runs() -> None:
    seed = seed_tenant("A", "a@a.test")
    batch_id = make_batch(seed, 2)
    with system_session() as db:
        for customer in db.scalars(select(Customer)):
            for status in ("done", "done", "failed"):  # researched three times
                db.add(ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id,
                                   batch_id=batch_id, status=status))  # fmt: skip
                db.flush()
        db.commit()
    with tenant_session(seed.tenant_id) as db:
        counts = customer_run_counts(db, batch_id)[batch_id]
    assert sum(counts.values()) == 2


def test_feat9_merging_moves_owner_and_calls_and_stops_research() -> None:
    from app.intake.service import resolve_duplicate

    seed = seed_tenant("A", "a@a.test")
    rep = add_user(seed, "rep@a.test", "rep")
    batch_id = make_batch(seed, 2)
    start_batch(seed, batch_id)
    with tenant_session(seed.tenant_id) as db:
        keep, drop = db.scalars(select(Customer).order_by(Customer.source_row)).all()
        drop.owner_id = rep
        log_call(db, customer=drop, user_id=rep, outcome="call_back", note="", ip=None,
                 follow_up_on=today() + dt.timedelta(days=1))  # fmt: skip
        pair = DuplicateCandidate(tenant_id=seed.tenant_id, batch_id=batch_id,
                                  customer_a_id=keep.id, customer_b_id=drop.id,
                                  reasons="name")  # fmt: skip
        db.add(pair)
        db.flush()
        resolve_duplicate(db, candidate_id=pair.id, action="merge", keep_id=keep.id,
                          user_id=seed.admin_id, ip=None)  # fmt: skip
        db.commit()
        keep_id, drop_id = keep.id, drop.id
    ran = Counter[str]()
    drain_steps([("x", lambda ctx: ran.update([str(ctx.customer.id)]) or StepResult())])
    with system_session() as db:
        assert (db.get(Customer, keep_id) or Customer()).owner_id == rep
        assert db.scalars(select(CallLog.customer_id)).all() == [keep_id]
        dropped_run = db.scalars(
            select(ResearchRun).where(ResearchRun.customer_id == drop_id)
        ).one()
        assert dropped_run.status == "cancelled"
    assert ran == Counter({str(keep_id): 1})


# --- owners, calls and follow-ups ----------------------------------------------------------


def test_feat4_deactivating_a_rep_frees_their_customers() -> None:
    seed = seed_tenant("A", "a@a.test")
    rep = add_user(seed, "rep@a.test", "rep")
    (customer_id,) = briefed(seed, 1)
    with tenant_session(seed.tenant_id) as db:
        (db.get(Customer, customer_id) or Customer()).owner_id = rep
        db.commit()
    with tenant_session(seed.tenant_id) as db:
        user = db.get(User, rep)
        assert user is not None
        set_active(db, user=user, active=False, changed_by=seed.admin_id, ip=None)
        db.commit()
    with system_session() as db:
        assert (db.get(Customer, customer_id) or Customer()).owner_id is None


def test_feat5_undoing_the_claiming_call_gives_the_customer_back() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    (customer_id,) = briefed(seed, 1)
    rep = signed_in("rep@a.test")
    where = post_call(rep, customer_id, outcome="voicemail").headers["location"]
    with system_session() as db:
        assert (db.get(Customer, customer_id) or Customer()).owner_id is not None
    undo = re.search(r"undo=(/calls/[0-9a-f-]{36}/delete)", where)
    assert undo
    page = rep.get("/queue").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert token
    assert rep.post(undo.group(1), data={"csrf_token": token.group(1)}).status_code == 303
    with system_session() as db:
        assert (db.get(Customer, customer_id) or Customer()).owner_id is None
        assert db.scalar(
            select(func.count()).where(AuditLog.action == "customer.assigned")
        ) == 1  # fmt: skip


def test_feat6_follow_ups_due_match_the_queue() -> None:
    seed = seed_tenant("A", "a@a.test")
    rep = add_user(seed, "rep@a.test", "rep")
    other = add_user(seed, "other@a.test", "rep")
    ids = briefed(seed, 3)
    with tenant_session(seed.tenant_id) as db:
        customers = [db.get(Customer, i) for i in ids]
        assert all(customers)
        mine, theirs, merged = cast(list[Customer], customers)
        theirs.owner_id = other
        merged.status = "merged"
        for customer in (mine, theirs, merged):
            db.add(CallLog(tenant_id=seed.tenant_id, customer_id=customer.id, user_id=rep,
                           outcome="call_back", follow_up_on=today()))  # fmt: skip
        db.commit()
    with tenant_session(seed.tenant_id) as db:
        assert len(due_follow_ups(db)) == 2  # merged left out
        assert len(due_follow_ups(db, owner=rep)) == 1  # the other rep's customer left out
        queue = load_queue(db, list_id=None, page=1, for_staff=False, owner=rep)
        assert len(queue.follow_ups) == 1


def test_feat7_hidden_count_is_only_what_show_them_brings_back() -> None:
    seed = seed_tenant("A", "a@a.test")
    ids = briefed(seed, 5)
    with tenant_session(seed.tenant_id) as db:
        list_id = (db.get(Customer, ids[0]) or Customer()).batch_id
        other = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id,
                            file_name="other.csv", row_count=3, status="imported")  # fmt: skip
        db.add(other)
        db.flush()
        for customer_id in ids:
            if customer_id not in ids[:2]:
                (db.get(Customer, customer_id) or Customer()).batch_id = other.id
            db.add(CallLog(tenant_id=seed.tenant_id, customer_id=customer_id,
                           user_id=seed.admin_id, outcome="voicemail"))  # fmt: skip
        db.commit()
    with tenant_session(seed.tenant_id) as db:
        queue = load_queue(db, list_id=list_id, page=1, for_staff=True)
    assert queue.resting == 2


# --- security ------------------------------------------------------------------------------


# --- briefing output -----------------------------------------------------------------------


def _fact(text: str, field: str = "product") -> Any:
    return SimpleNamespace(status="verified", field=field, text=text, stale=False,
                           observed_at=None)  # fmt: skip


def test_out2_out9_out10_out12_spoken_lines_are_cleaned_or_dropped() -> None:
    claims = cast(
        dict[str, Claim],
        {
            "C1": _fact("Sells loose round diamonds."),
            "C2": _fact("Is in our Wholesalers segment.", "erp"),
        },
    )
    check = _Validator(claims, None, {"LGD-001"}, "Certified lab-grown loose diamonds.")

    def line(part: str, text: str, ids: list[str]) -> dict[str, Any] | None:
        return check.cited(part, Cited(text=text, claims=ids, factual=True))

    assert line(
        "talking_points", "Our round diamonds (LGD-001) suit your loose stones.", ["C1"]
    ) == {"text": "Our round diamonds suit your loose stones.", "claims": ["C1"]}
    opener = line("opener", "Hello [contact], this is calling from LGD USA.", ["C2"])
    assert opener is not None
    assert opener["text"] == "Hello [contact], I'm calling from LGD USA."
    assert line("talking_points", "We offer memo and consignment on loose stones.", ["C1"]) is None
    assert line("call_script", "Do you buy loose stones on memo?", ["C1"]) is not None  # asking
    assert line("personal_points", "Your account is registered to Acme Inc.", ["C2"]) is None
    assert uncode("Try our solitaires, LGD-001.", {"LGD-001"}) == "Try our solitaires."


def test_out7_the_model_is_told_today_and_when_facts_were_posted() -> None:
    claim = SimpleNamespace(status="verified", field="activity", stale=False,
                            observed_at=dt.datetime(2026, 10, 16, tzinfo=dt.UTC),
                            text="Announced a collection arriving October 19.")  # fmt: skip
    profile = cast(ProductProfile, SimpleNamespace(offering="o", segments="s", proof_points="p",
                                                   products=[]))  # fmt: skip
    prompt = build_prompt(cast(dict[str, Claim], {"C1": claim}), profile)
    assert "(posted 2026-10-16) Announced" in prompt
    guidance = tailoring(Customer(segment_kind="wholesaler"), dt.date(2026, 11, 6), "LGD USA")
    assert "Today is 06 November 2026." in guidance
    assert "ask how they buy" in guidance  # terms are asked about, never offered (out-2)


def _item(value: str) -> Evidenced:
    return Evidenced(value=value, status="verified", source_url="https://x.test/", snippet=None)


def test_out4_only_current_buying_signals_count() -> None:
    closing = _item("Is going out of business with up to 70% off.")
    hours = _item("Is open Monday to Saturday.")
    opened = _item("Opened a second store in 2026.")
    profile = jewelry_profile([("signal", closing), ("activity", hours), ("signal", opened),
                               ("old_signal", _item("Opened a store in 2019."))])  # fmt: skip
    assert profile.signals == [opened]


def test_out5_speaking_engagements_are_not_bridal() -> None:
    assert jewelry_profile([("service", _item("Offers speaking engagements."))]).bridal == []
    assert jewelry_profile([("product", _item("Sells engagement rings."))]).bridal


def test_out6_claims_the_checker_skipped_are_counted() -> None:
    from decimal import Decimal

    from app.llm.router import Budget, Completion, Router
    from app.research.analyze import _verify  # pyright: ignore[reportPrivateUsage]
    from tests.test_verify_retry import _claim  # pyright: ignore[reportPrivateUsage]

    class OnlyFirst:
        """Answers claim 1 the first time, and nothing when asked again."""

        name = "fake"

        def __init__(self) -> None:
            self.calls = 0

        def complete(self, **kw: Any) -> Completion:
            self.calls += 1
            answer = '{"results": [{"claim": 1, "verdict": "supported", "note": ""}]}'
            return Completion(answer if self.calls == 1 else '{"results": []}', "end_turn", 10, 10)

    claims = [_claim("Sells lab-grown diamonds."), _claim("Sells bridal rings.")]
    skipped = _verify(Router(OnlyFirst(), get_settings()), claims, Budget(Decimal(15), None),
                      lambda call: None)  # fmt: skip
    assert skipped == 1


def test_ux9_gap_labels_have_no_placeholder() -> None:
    assert _gap_kind("Instagram: no posts in the last 90 days") == (
        "Instagram: no posts in the last some days"
    )


# --- website re-check (out-1) --------------------------------------------------------------


def test_out1_a_namesake_confirmed_before_d73_goes_back_to_review() -> None:
    seed = seed_tenant("A", "a@a.test")
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id,
                            file_name="f.csv", row_count=1, status="imported")  # fmt: skip
        db.add(batch)
        db.flush()
        customer = Customer(
            tenant_id=seed.tenant_id, batch_id=batch.id, source_row=2, kind="company",
            company_name="A&D Diamonds Inc", company_key="a and d diamonds", city="New York",
            country="US", quality_score=80, status="ready", website_status="confirmed",
            website_source="search", resolved_website="https://namesake-diamonds.test/",
        )  # fmt: skip
        db.add(customer)
        db.flush()
        page = (
            b"<html><head><title>Namesake Diamonds</title></head><body>"
            b"<h1>Namesake Diamonds</h1><p>Lab diamonds sold online.</p></body></html>"
        )
        db.add(Source(tenant_id=seed.tenant_id, customer_id=customer.id,
                      url="https://namesake-diamonds.test/",
                      final_url="https://namesake-diamonds.test/", fetched_at=NOW,
                      http_status=200, content_type="text/html", content_hash="h", raw=page,
                      text="Namesake Diamonds Lab diamonds sold online.",
                      adapter=WEBSITE_ADAPTER))  # fmt: skip
        db.add(ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id,
                           batch_id=batch.id, status="done"))  # fmt: skip
        db.commit()
        customer_id = customer.id

    with system_session() as db:
        dry = recheck_search_websites(db, get_settings(), apply=False)
        db.rollback()
    assert [r.customer_id for r in dry] == [customer_id]
    with system_session() as db:
        recheck_search_websites(db, get_settings(), apply=True)
        db.commit()
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        assert customer.website_status == "review"
        assert db.scalars(select(ResearchRun.status)).one() == "review"


def test_a_searched_email_or_phone_stays_out_of_views_and_access_logs() -> None:
    """Audit M1: Customers search finds people by email or mobile through the vault's blind
    index (D91). Saving the view, or logging the request line, must not keep them in plain text."""
    import logging

    from app.ops.logs import DropQueryStrings
    from app.web.saved_views import clean_query

    assert clean_query("q=owner%40shop.com&show=ready") == "show=ready"
    assert clean_query("q=%2B1+415+555+2671&sort=fit") == "sort=fit"
    assert clean_query("q=Acme+Jewels&show=ready") == "q=Acme+Jewels&show=ready"

    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", "/customers?q=owner@shop.com", "1.1", 200),
                               None)  # fmt: skip
    assert DropQueryStrings().filter(record)
    assert record.getMessage() == '1.2.3.4:5 - "GET /customers HTTP/1.1" 200'


def test_web_connections_give_up_on_a_held_lock() -> None:
    """Audit M13: the web process waits a bounded time for a lock and a statement; a page that
    meets a row a worker holds gets an error instead of hanging."""
    from app.db.session import WEB_LOCK_TIMEOUT_MS, WEB_STATEMENT_TIMEOUT_MS, get_engine
    from app.main import create_app

    create_app()
    get_engine().dispose()  # new connections get the web limits
    with system_session() as db:
        lock = db.execute(text("SHOW lock_timeout")).scalar()
        statement = db.execute(text("SHOW statement_timeout")).scalar()
    assert lock == f"{WEB_LOCK_TIMEOUT_MS // 1000}s"
    assert statement == f"{WEB_STATEMENT_TIMEOUT_MS // 60_000}min"


def test_retention_clears_old_batch_answers_and_search_cache(cipher: PiiCipher) -> None:
    """Audit M7: a model's batch answer quotes pages and drafts pitches; cached search answers
    name companies. Both now follow the retention periods instead of living forever."""
    from app.models import LLMBatchItem, SearchCacheEntry
    from tests.test_llm_batch import _run_with_items  # pyright: ignore[reportPrivateUsage]

    seed = seed_tenant("A", "a@a.test")
    _run_with_items(seed, cipher, "1", "1")
    now = dt.datetime.now(dt.UTC)
    with system_session() as db:
        old, fresh = db.scalars(select(LLMBatchItem).order_by(LLMBatchItem.request_hash)).all()
        for item, days in ((old, 40), (fresh, 2)):
            item.status, item.charged = "succeeded", True
            item.answer = {"text": "Quoted page text", "input_tokens": 1, "output_tokens": 1}
            item.answered_at = now - dt.timedelta(days=days)
        expired = now - dt.timedelta(days=200)
        db.add(SearchCacheEntry(tenant_id=seed.tenant_id, query_key="a" * 64, provider="serper",
                                hits={"hits": []}, created_at=expired))  # fmt: skip
        db.add(SearchCacheEntry(tenant_id=seed.tenant_id, query_key="b" * 64, provider="serper",
                                hits={"hits": []}))  # fmt: skip
        db.commit()
    counts = run_retention(now)[str(seed.tenant_id)]
    assert counts["batch_answers_cleared"] == 1
    assert counts["search_cache_deleted"] == 1
    with system_session() as db:
        answers = {i.request_hash: i.answer for i in db.scalars(select(LLMBatchItem))}
        left = db.scalars(select(SearchCacheEntry.query_key)).all()
    assert answers["h0"] is None
    assert answers["h1"] is not None  # recent: a retried step may still read it
    assert left == ["b" * 64]


def test_export_headers_links_and_customer_exports_are_safe() -> None:
    """Audit L1, L3: an uploaded header like =HYPERLINK(...) stays text in an export; a `next`
    with a tab (browsers drop it, making "//evil.test") is refused."""
    from openpyxl import load_workbook

    from app.reports.exports import to_xlsx
    from app.web.deps import safe_next

    data = to_xlsx(['=HYPERLINK("https://evil.test","Name")', "City"], [["Acme", "NYC"]], "S")
    sheet = load_workbook(io.BytesIO(data)).active
    assert sheet is not None
    assert str(sheet["A1"].value).startswith("'=")  # text, not a formula
    assert safe_next("/\t/evil.test", "/customers") == "/customers"
    assert safe_next("/customers/1/edit\n", "/customers") == "/customers"
    assert safe_next("/customers?show=ready", "/x") == "/customers?show=ready"


def test_customer_exports_are_audited() -> None:
    """Audit L4: the filtered export (up to 5,000 customers) leaves an audit entry."""
    from tests.factories import PASSWORD, add_customer

    seed = seed_tenant("A", "a@a.test")
    add_customer(seed, "Acme Jewels")
    client = TestClient(create_app(), follow_redirects=False)
    assert (
        client.post("/login", data={"email": "a@a.test", "password": PASSWORD}).status_code == 303
    )
    assert client.get("/customers/export.xlsx").status_code == 200
    with system_session() as db:
        entry = db.scalars(
            select(AuditLog).where(AuditLog.action == "export.customers_filtered")
        ).one()
    assert entry.details == {"rows": 1}
