"""Deleting a company that is not needed (D126): an admin's choice, asked first, complete, and not
an opt-out: the company can be added again."""

import datetime as dt
import uuid

import pytest
from sqlalchemy import func, select, text

from app.admin import erasure_log
from app.db.base import Base
from app.db.session import get_engine, system_session
from app.models import (
    AuditLog,
    Customer,
    DeletionRequest,
    LLMCall,
    ResearchRun,
    RunStatus,
    SuppressionEntry,
)
from app.pii.crypto import PiiCipher
from tests.factories import Seed, add_user, seed_tenant
from tests.test_privacy_e2e import (
    _client,  # pyright: ignore[reportPrivateUsage]
    _csrf,  # pyright: ignore[reportPrivateUsage]
    _enrich,  # pyright: ignore[reportPrivateUsage]
)
from tests.test_reports_e2e import PitchModel, run_pipeline, save_profile_via_ui
from tests.test_reports_e2e import seed_customer_with_claims as seed_report_customer

pytestmark = pytest.mark.usefixtures("db_clean")


def company(cipher: PiiCipher) -> tuple[Seed, uuid.UUID]:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    assert save_profile_via_ui(_client("admin@lgd.test")) == 303
    run_pipeline(PitchModel())
    return seed, customer_id


def press(email: str, customer_id: uuid.UUID, next_page: str = "/customers") -> tuple[int, str]:
    client = _client(email)
    answer = client.post(
        f"/customers/{customer_id}/delete",
        data={"csrf_token": _csrf(client, "/dashboard"), "next": next_page},
        follow_redirects=False,
    )
    return answer.status_code, answer.headers.get("location", "")


def test_the_company_and_everything_on_it_is_gone(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_report_customer(seed, cipher)
    _enrich(seed, customer_id)
    with system_session() as db:
        for research in db.scalars(select(ResearchRun)):
            research.status = "done"
        twin_id = db.scalars(
            select(Customer.id).where(Customer.merged_into_id == customer_id)
        ).one()
        db.commit()
        ledger = db.scalar(select(func.count()).select_from(LLMCall))
    code, where = press("admin@lgd.test", customer_id, f"/dashboard?company={customer_id}")
    assert (code, where) == (303, "/dashboard?done=company_deleted")  # its own page is gone
    with get_engine().connect() as conn:
        for table in Base.metadata.sorted_tables:
            for column in table.columns:
                if any(fk.column.table.name == "customers" for fk in column.foreign_keys):
                    left = conn.execute(
                        text(f'SELECT count(*) FROM "{table.name}" WHERE "{column.name}" = :c'),
                        {"c": customer_id},
                    ).scalar_one()
                    assert left == 0, f"{table.name}.{column.name}"
        log = " ".join(str(r) for r in conn.execute(text("SELECT * FROM audit_log")))
    assert "Acme" not in log
    with system_session() as db:
        assert db.get(Customer, customer_id) is None
        # A copy merged into it goes too: no hidden contact details stay behind.
        assert db.get(Customer, twin_id) is None
        assert db.scalar(select(func.count()).select_from(LLMCall)) == ledger  # the money is kept
        assert db.scalar(select(func.count()).select_from(SuppressionEntry)) == 0  # not an opt-out
        entry = db.scalars(select(AuditLog).where(AuditLog.action == "customer.deleted")).one()
        assert (entry.target, entry.user_id) == (str(customer_id), seed.admin_id)
    # Restoring an older backup does not bring it back.
    assert str(customer_id) in {e["customer_id"] for e in erasure_log.entries()}
    page = _client("admin@lgd.test").get(f"/dashboard?company={customer_id}")
    assert page.status_code == 404
    assert "no longer on file" in page.text


def test_only_a_sales_admin_can_delete_and_is_asked_first(cipher: PiiCipher) -> None:
    seed, customer_id = company(cipher)
    add_user(seed, "rep@lgd.test", "rep")
    assert press("rep@lgd.test", customer_id)[0] == 403
    with system_session() as db:
        assert db.get(Customer, customer_id) is not None
    button = f'action="/customers/{customer_id}/delete" data-confirm="Delete '
    pages = (f"/dashboard?company={customer_id}", f"/customers/{customer_id}/report", "/customers")
    for page in pages:
        shown = _client("admin@lgd.test").get(page).text
        assert button in shown, page
        assert "This can't be undone." in shown
        assert "Yes, delete" in shown
        assert button not in _client("rep@lgd.test").get(page).text, page


def test_another_workspace_cannot_delete_it(cipher: PiiCipher) -> None:
    _, customer_id = company(cipher)
    seed_tenant("Other", "admin@other.test")
    assert press("admin@other.test", customer_id)[0] == 404
    with system_session() as db:
        assert db.get(Customer, customer_id) is not None


@pytest.mark.parametrize("status", ["queued", "running"])
def test_not_while_it_is_being_researched(cipher: PiiCipher, status: RunStatus) -> None:
    _, customer_id = company(cipher)
    with system_session() as db:
        db.scalars(select(ResearchRun)).one().status = status
        db.commit()
    assert press("admin@lgd.test", customer_id) == (303, "/customers?done=delete_busy")
    with system_session() as db:
        assert db.get(Customer, customer_id) is not None
    shown = _client("admin@lgd.test").get("/customers?done=delete_busy").text
    assert "Not deleted: research is running" in shown


def test_an_open_erasure_request_is_completed_on_privacy(cipher: PiiCipher) -> None:
    seed, customer_id = company(cipher)
    with system_session() as db:
        now = dt.datetime.now(dt.UTC)
        db.add(DeletionRequest(tenant_id=seed.tenant_id, customer_id=customer_id,
                               subject_label="row 2", requested_by=seed.admin_id,
                               requested_at=now, due_at=now, reason="Emailed us",
                               suppress=True))  # fmt: skip
        db.commit()
    assert press("admin@lgd.test", customer_id)[1] == "/customers?done=delete_erasure_open"
    with system_session() as db:
        assert db.get(Customer, customer_id) is not None


def test_a_crafted_next_never_leaves_the_site(cipher: PiiCipher) -> None:
    _, customer_id = company(cipher)
    assert press("admin@lgd.test", customer_id, "//evil.test")[1] == (
        "/customers?done=company_deleted"
    )
