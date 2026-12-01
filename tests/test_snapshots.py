"""Research snapshots (D115): one immutable record per pass, changes against the previous
one, and a failed source that keeps the last good values."""

import datetime as dt
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app import audit
from app.db.session import system_session
from app.models import Claim, Customer, ResearchRun, ResearchSnapshot
from app.pii.crypto import PiiCipher
from app.research.priority import priority_step, rank
from app.research.snapshots import backfill, take_snapshot
from tests.factories import seed_tenant
from tests.test_reports_e2e import seed_customer_with_claims

pytestmark = pytest.mark.usefixtures("db_clean")


def test_snapshots_record_each_pass_and_what_changed(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        assert customer is not None
        first = take_snapshot(db, customer, run)
        assert first.changes == []  # nothing to compare with yet
        assert first.data["website"] == "https://acme-jewels.test"

        # Next pass: their site now shows a loose diamond search, and the site was down.
        db.add(Claim(tenant_id=customer.tenant_id, run_id=run.id, customer_id=customer.id,
                     field="sourcing", text="Their website has a loose diamond search.",
                     status="verified", basis="site"))  # fmt: skip
        customer.website_status = "review"  # the site could not be confirmed this time
        db.flush()
        second = take_snapshot(db, customer, run)
        fields = {(c["field"], c["kind"], c["relevance"]) for c in second.changes}
        assert ("sourcing", "added", "high") in fields
        assert second.data["website"] == "https://acme-jewels.test"  # kept, not blanked
        assert "website" in second.stale_fields
        assert not any(c["field"] == "website" for c in second.changes)
        db.commit()
    with system_session() as db:
        snaps = db.scalars(select(ResearchSnapshot).order_by(ResearchSnapshot.created_at)).all()
        assert len(snaps) == 2  # history kept: the first snapshot is untouched
        assert snaps[0].changes == []
        assert snaps[0].stale_fields == []


def test_a_live_pass_is_stored_as_finished_and_ranking_alone_takes_no_snapshot(
    cipher: PiiCipher,
) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        assert customer is not None
        run.status, run.gaps = "running", {}  # as it is while its last step runs
        ctx: Any = SimpleNamespace(db=db, customer=customer, run=run)
        rank(ctx)  # what a website waiting on Review gets
        assert db.scalars(select(ResearchSnapshot)).all() == []
        priority_step(ctx)
        run.gaps = {"items": [{"step": "social", "text": "No profile"}]}
        priority_step(ctx)
        assert sorted(db.scalars(select(ResearchSnapshot.status))) == ["done", "partial"]
        db.rollback()


def test_a_backfilled_pass_keeps_its_own_date_and_who_asked(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    then = dt.datetime.now(dt.UTC) - dt.timedelta(days=25)
    with system_session() as db:
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        run.status, run.finished_at = "partial", then
        # Looking at a contact is not asking for research.
        audit.record(db, tenant_id=seed.tenant_id, user_id=seed.admin_id, action="pii.viewed",
                     target=str(customer_id))  # fmt: skip
        assert backfill(db, None) == 1
        snap = db.scalars(select(ResearchSnapshot)).one()
        assert snap.created_at == then
        assert snap.requested_by is None
        db.rollback()
