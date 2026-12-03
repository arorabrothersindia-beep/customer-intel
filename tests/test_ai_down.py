"""A failing AI service never takes the place of good research (D123): on 30 November a rejected
key and one press of Fetch Latest Details emptied a good report and replaced its facts."""

import datetime as dt
import uuid
from typing import Any

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session
from app.llm.router import Completion, LLMProvider, ProviderError
from app.models import (
    Claim,
    Customer,
    ImportBatch,
    LLMCall,
    Report,
    ResearchRun,
    SocialAccount,
)
from app.pii.crypto import PiiCipher
from app.reports.generate import KEPT_REPORT
from app.research.analyze import KEPT_FACTS
from app.research.queue import regenerate_report
from app.research.refresh import refresh_due_profiles
from tests.factories import Seed, seed_tenant
from tests.test_analyze_e2e import FakeModel
from tests.test_analyze_e2e import _seed as seed_sources  # pyright: ignore[reportPrivateUsage]
from tests.test_reports_e2e import (
    PitchModel,
    _client,  # pyright: ignore[reportPrivateUsage]
    run_pipeline,
    save_profile_via_ui,
)

pytestmark = pytest.mark.usefixtures("db_clean")


class Both:
    """The AI service working: facts as in the analysis tests, pitches as in the report tests."""

    name = "fake"

    def __init__(self) -> None:
        self.facts, self.pitch = FakeModel(), PitchModel()

    def complete(self, **kw: Any) -> Completion:
        reads = ("You extract facts", "You check whether", "You describe", "You look")
        return (self.facts if kw["system"].startswith(reads) else self.pitch).complete(**kw)


class Refused:
    """The AI service with a key it no longer accepts."""

    name = "anthropic"

    def complete(self, **kw: Any) -> Completion:
        raise ProviderError("fatal", "auth: AuthenticationError", outage=True)


def researched(cipher: PiiCipher) -> tuple[Seed, uuid.UUID]:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_sources(seed, cipher)
    assert save_profile_via_ui(_client("admin@lgd.test")) == 303
    run_pipeline(Both())
    with system_session() as db:
        assert db.scalars(select(Report)).one().pitch
    return seed, customer_id


def facts() -> list[tuple[str, str]]:
    with system_session() as db:
        found = db.scalars(select(Claim).where(Claim.field != "erp"))
        return sorted((c.text, c.status) for c in found)


def again(customer_id: uuid.UUID, step: str, model: LLMProvider, *, new_text: bool = True) -> None:
    """Run the customer's research again from after `step`, with pages that changed."""
    from app.models import Source

    with system_session() as db:
        if new_text:  # changed pages, so nothing earlier can simply be reused
            page = db.scalars(select(Source).where(Source.customer_id == customer_id)).first()
            assert page is not None
            page.text = f"{page.text} Now open on Sundays."
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        run.status, run.step, run.attempts = "queued", step, 0
        run.next_attempt_at = dt.datetime.now(dt.UTC)
        batch = db.get(ImportBatch, run.batch_id)
        assert batch is not None
        batch.research_status = "running"
        db.commit()
    run_pipeline(model)
    with system_session() as db:
        run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
        assert run.status in ("done", "partial")  # it really ran again
        assert run.step == "priority"


def test_a_rejected_key_keeps_the_facts_and_the_brief(cipher: PiiCipher) -> None:
    _, customer_id = researched(cipher)
    before = facts()
    assert any(status == "verified" for _, status in before)
    with system_session() as db:
        old = {c.id for c in db.scalars(select(Claim).where(Claim.field != "erp"))}
    again(customer_id, "social", Refused())
    assert facts() == before
    with system_session() as db:
        assert old <= {c.id for c in db.scalars(select(Claim))}  # the very same facts
    with system_session() as db:
        latest = db.scalars(select(Report).order_by(Report.version.desc())).first()
        assert latest is not None
        assert latest.pitch  # whatever the version, there is still a brief to read
        run = db.scalars(select(ResearchRun)).one()
        assert run.status == "partial"  # it says it could not finish, and can be run again
        assert KEPT_FACTS in str(run.gaps)


def test_regenerating_with_a_rejected_key_keeps_the_brief(cipher: PiiCipher) -> None:
    seed, customer_id = researched(cipher)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.segment = "Wholesalers"  # new guidance: the earlier pitch cannot be reused
        customer.segment_kind = "wholesaler"
        assert regenerate_report(db, customer=customer, user_id=seed.admin_id, ip=None)
        db.commit()
    run_pipeline(Refused())
    with system_session() as db:
        report = db.scalars(select(Report)).one()  # no empty version over it
        assert report.pitch
        assert KEPT_REPORT in str(db.scalars(select(ResearchRun)).one().gaps)


def test_a_working_service_still_replaces_both(cipher: PiiCipher) -> None:
    _, customer_id = researched(cipher)
    with system_session() as db:
        old = {c.id for c in db.scalars(select(Claim).where(Claim.field != "erp"))}
    again(customer_id, "social", Both())
    with system_session() as db:
        assert not old & {c.id for c in db.scalars(select(Claim))}  # read and written afresh
        run = db.scalars(select(ResearchRun)).one()
        assert KEPT_FACTS not in str(run.gaps)
        assert KEPT_REPORT not in str(run.gaps)


def test_a_first_research_without_the_service_is_as_before(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    seed_sources(seed, cipher)
    assert save_profile_via_ui(_client("admin@lgd.test")) == 303
    run_pipeline(Refused())
    with system_session() as db:
        assert not db.scalars(select(Report)).one().pitch  # nothing earlier to keep
        assert KEPT_FACTS not in str(db.scalars(select(ResearchRun)).one().gaps)


def test_the_monthly_refresh_waits_until_the_service_answers(cipher: PiiCipher) -> None:
    seed, customer_id = researched(cipher)
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        run.finished_at = dt.datetime.now(dt.UTC) - dt.timedelta(days=40)
        account = db.scalars(
            select(SocialAccount).where(SocialAccount.customer_id == customer_id)
        ).first()
        assert account is not None
        account.status, account.platform, account.account_type = "accepted", "instagram", "business"
        db.commit()

    def call(status: str) -> None:
        with system_session() as db:
            db.add(LLMCall(tenant_id=seed.tenant_id, task="pitch", provider="anthropic", model="m",
                           prompt_version="v", input_tokens=0, output_tokens=0,
                           cache_read_tokens=0, cache_write_tokens=0, cost_inr=0, latency_ms=1,
                           status=status))  # fmt: skip
            db.commit()

    def queued() -> int:
        with system_session() as db:
            sources: Any = {"instagram": [object()]}
            return refresh_due_profiles(db, get_settings(), sources)

    for _ in range(3):
        call("error")
    assert queued() == 0
    call("ok")
    assert queued() == 1
