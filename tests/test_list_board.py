"""A list as a board: still to research, waiting for a decision, ready to call (best fit first)."""

import pytest
from fastapi.testclient import TestClient

from app.db.session import system_session
from app.main import create_app
from app.models import Customer, ImportBatch, Report, ResearchRun
from tests.factories import PASSWORD, seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")


def test_the_board_sorts_customers_by_where_their_research_stands() -> None:
    seed = seed_tenant("A", "a@a.test")
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id,
                            file_name="board.xlsx", row_count=4, status="imported")  # fmt: skip
        db.add(batch)
        db.flush()

        def customer(name: str, row: int, **extra: object) -> Customer:
            c = Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=row,
                         kind="company", company_name=name, quality_score=80, status="ready",
                         **extra)  # fmt: skip
            db.add(c)
            db.flush()
            return c

        customer("Waiting Gems", 2)
        unsure = customer("Unsure Jewels", 3, website_status="review", website_confidence=0.5,
                          resolved_website="https://unsure.test")  # fmt: skip
        # "Second Best" has no website but a briefing from the record: ready, not waiting.
        for name, row, score, site in (("Second Best", 4, 40, "missing"),
                                       ("Best Diamonds", 5, 80, "confirmed")):  # fmt: skip
            c = customer(name, row, priority_score=score, website_status=site)
            run = ResearchRun(tenant_id=seed.tenant_id, customer_id=c.id, batch_id=batch.id,
                              status="done")  # fmt: skip
            db.add(run)
            db.flush()
            db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=c.id, version=1,
                          summary_claims=[], pitch={}, dropped={}))  # fmt: skip
        db.add(ResearchRun(tenant_id=seed.tenant_id, customer_id=unsure.id, batch_id=batch.id,
                           status="review", step="website"))  # fmt: skip
        db.commit()
        batch_id = batch.id

    client = TestClient(create_app(), follow_redirects=False)
    client.post("/login", data={"email": seed.admin_email, "password": PASSWORD})
    page = client.get(f"/batches/{batch_id}?view=board").text

    columns = ("Not researched yet", "Needs your decision", "Ready to call")
    names = ("Waiting Gems", "Unsure Jewels", "Best Diamonds", "Second Best")
    positions = [page.index(text) for text in (columns[0], names[0], columns[1], names[1],
                                                columns[2], names[2], names[3])]  # fmt: skip
    assert positions == sorted(positions)
    assert "Is <b>unsure.test</b> their website?" in page
    assert 'id="customer-table"' not in page  # the board replaces the table
    table = client.get(f"/batches/{batch_id}").text
    assert 'id="customer-table"' in table
    assert 'Needs your decision <span class="count">1</span>' in table  # not the record-only one
