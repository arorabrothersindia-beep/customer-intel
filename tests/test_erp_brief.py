"""Pipeline step 8: ERP facts in the report, a pitch tailored by segment and order history, and
an ERP-only brief when nothing usable was found online."""

import datetime as dt
import json
import re
import uuid
from typing import Any

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.intake.erp import parse_date
from app.intake.records import CleanRecord
from app.llm.router import Completion
from app.models import Claim, Customer, DataQualityIssue, Evidence, ImportBatch, Report, ResearchRun
from app.pii.crypto import PiiCipher
from app.pii.vault import build_pii_row
from app.reports.erp_facts import (
    Recency,
    add_erp_claims,
    history_of,
    recency,
    spoken_name,
    tailoring,
)
from tests.factories import Seed, seed_tenant
from tests.test_reports_e2e import _client as login  # pyright: ignore[reportPrivateUsage]
from tests.test_reports_e2e import run_pipeline, save_profile_via_ui

pytestmark = pytest.mark.usefixtures("db_clean")

TODAY = dt.date(2026, 10, 29)
ERP_COLUMNS = {"Name": "company_name", "Last Sales": "last_sale"}  # an ERP file


def test_recency() -> None:
    # No date is "never" only when the file said so (a blank Last Sales cell); else unknown (H2).
    assert recency(None, TODAY) == "unknown"
    assert recency(None, TODAY, blank_is_never=True) == "never"
    assert recency(dt.date(2025, 11, 20), TODAY) == "recent"
    assert recency(dt.date(2023, 1, 9), TODAY) == "lapsed"


@pytest.mark.parametrize(
    ("kind", "last_sale", "expect", "avoid"),
    [
        ("wholesaler", None, ["memo", "never ordered"], []),
        ("retailer", dt.date(2023, 1, 9), ["bridal", "over two years"], []),
        ("etailer", dt.date(2026, 6, 1), ["drop-ship", "thank them"], []),
        ("overseas", None, ["duties"], ["build on the relationship"]),
    ],
)
def test_tailoring_by_segment_and_history(
    kind: str, last_sale: dt.date | None, expect: list[str], avoid: list[str]
) -> None:
    customer = Customer(segment_kind=kind, last_sale_on=last_sale)
    history = recency(last_sale, TODAY, blank_is_never=True)  # the file's Last Sales column
    text = tailoring(customer, TODAY, "LGD USA", history)
    assert all(word in text for word in expect), text
    assert not any(word in text for word in avoid), text
    assert text.startswith("The caller is from LGD USA.")


def test_a_new_account_is_introduced_by_the_sellers_own_name() -> None:
    text = tailoring(
        Customer(segment_kind="retailer", last_sale_on=None), TODAY, "LGD USA", "never"
    )
    assert "introduce LGD USA" in text
    assert "Forever" not in text


@pytest.mark.parametrize(
    ("account", "spoken"),
    [
        ("LGD USA LLC", "LGD USA"),
        ("LGD USA, L.L.C.", "LGD USA"),
        ("Acme Gems Pvt. Ltd.", "Acme Gems"),
        ("Brilliant Co.", "Brilliant"),
        ("Diamonds Inc", "Diamonds"),
        ("LLC", "LLC"),  # never reduced to nothing
        ("Demo (synthetic data)", "Demo (synthetic data)"),
    ],
)
def test_spoken_name_drops_the_legal_suffix(account: str, spoken: str) -> None:
    assert spoken_name(account) == spoken


class ErpPitchModel:
    """Cites the record facts it is given, as a model would for an ERP-only brief."""

    name = "fake"

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def complete(self, **kw: Any) -> Completion:
        self.requests.append(kw)
        text: str = kw["content"][0]["text"]
        ids = dict(re.findall(r"^(C\d+) \[verified\] \(erp\) (.*)$", text, re.M))
        segment = next(c for c, t in ids.items() if "segment" in t)
        never = next(c for c, t in ids.items() if "no order" in t or "Last ordered" in t)
        place = next(c for c, t in ids.items() if "based in" in t)
        line = {"claims": [segment], "factual": True}
        data: dict[str, Any] = {
            "summary": {"text": "A wholesaler in Montreal that has not ordered yet.",
                        "claims": [segment, never], "factual": True},
            "opportunities": [{"product_ref": "LGD-SOL", "title": "Memo programme",
                               "rationale": "Wholesalers buy on memo.", "claims": [segment]}],
            "opener": {"text": "Hello [contact], I am calling from LGD USA.", **line},
            "talking_points": [{"text": f"Point {i}", **line} for i in range(5)],
            "personal_points": [{"text": "You are based in Montreal.", "claims": [place],
                                 "factual": True}],
            "call_script": [{"text": "How do you source lab-grown stones today?",
                             "claims": [never], "factual": False}],
            "objections": [],
        }  # fmt: skip
        return Completion(json.dumps(data), "end_turn", 2000, 800)


def _seed_erp_only(seed: Seed, cipher: PiiCipher) -> uuid.UUID:
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="f.xlsx",
                            row_count=1, status="imported", research_status="running",
                            column_map=ERP_COLUMNS)  # fmt: skip
        db.add(batch)
        db.flush()
        customer = Customer(
            tenant_id=seed.tenant_id, batch_id=batch.id, source_row=2, kind="company",
            company_name="9066 - 3808 QUEBEC INC. DBA SIGNATURE 801", company_key="signature 801",
            legal_name="3808 QUEBEC INC", trading_name="SIGNATURE 801", segment="Wholesalers",
            segment_kind="wholesaler", created_on=dt.date(2018, 6, 11), last_sale_on=None,
            city="Montreal", region="QC", country="CA", quality_score=70, status="ready",
            website_status="missing",
        )  # fmt: skip
        db.add(customer)
        db.flush()
        db.add(build_pii_row(cipher, tenant_id=seed.tenant_id, customer_id=customer.id,
                             record=CleanRecord(2, "company", contact_name="Pat Secretcontact"),
                             source="test"))  # fmt: skip
        db.add(ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch.id,
                           step="analyze", gaps={"items": []}))  # fmt: skip
        db.commit()
        return customer.id


def test_erp_only_brief_cites_the_record_and_never_sees_the_contact(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = _seed_erp_only(seed, cipher)
    admin = login("admin@lgd.test")
    assert save_profile_via_ui(admin) == 303
    model = ErpPitchModel()

    run_pipeline(model)

    request = json.dumps(model.requests[0])
    assert "Pat Secretcontact" not in request  # the contact person never reaches the model
    prompt = model.requests[0]["content"][0]["text"]
    assert "<account_guidance>" in prompt
    assert "never ordered" in prompt
    assert "memo" in prompt
    assert "The caller is from LGD." in prompt  # the account's own name ("LGD" in this test)
    assert "Forever" not in prompt + model.requests[0]["system"]
    with system_session() as db:
        report = db.scalars(select(Report)).one()
        run = db.scalars(select(ResearchRun)).one()
        claims = db.scalars(select(Claim).where(Claim.customer_id == customer_id)).all()
        quotes = {e.quote for e in db.scalars(select(Evidence))}
    assert {c.field for c in claims} == {"erp"}
    assert all(c.status == "verified" for c in claims)
    assert "Trades as SIGNATURE 801; the account is registered to 3808 QUEBEC INC." in {
        c.text for c in claims
    }
    assert {"Segment: Wholesalers", "Last Sales: (blank)", "DateIn: 2018-06-11"} <= quotes
    pitch = report.pitch or {}
    assert (pitch["basis"], pitch["recency"]) == ("erp_only", "never")
    assert pitch["opener"]["text"] == "Hello [contact], I am calling from LGD USA."
    assert len(pitch["talking_points"]) == 5
    assert any(g.startswith("ERP-only brief") for g in run.gaps["items"])
    with system_session() as db:
        scored = db.get(Customer, customer_id)
        assert scored is not None
        assert scored.priority_score == 20  # never ordered (10) + wholesaler (10)
        assert scored.priority_parts is not None

    page = admin.get(f"/customers/{customer_id}/report")
    assert "ERP-only brief" in page.text
    assert "Our customer record" in page.text
    assert "Pat Secretcontact" not in page.text


def test_rerunning_the_report_replaces_record_facts(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = _seed_erp_only(seed, cipher)
    save_profile_via_ui(login("admin@lgd.test"))
    run_pipeline(ErpPitchModel())
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        run.status, run.step = "queued", "analyze"
        batch = db.get(ImportBatch, run.batch_id)
        assert batch is not None
        batch.research_status = "running"
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.last_sale_on = dt.date(2026, 9, 1)
        db.commit()

    run_pipeline(ErpPitchModel())

    with system_session() as db:
        texts = [c.text for c in db.scalars(select(Claim).where(Claim.field == "erp"))]
        latest = db.scalars(select(Report).order_by(Report.version.desc())).first()
    assert not any("no order" in t for t in texts)
    assert any(t.startswith("Last ordered from us on 01 September 2026") for t in texts)
    assert latest is not None
    assert (latest.pitch or {})["recency"] == "recent"


def _record_claims(
    seed: Seed, column_map: dict[str, Any], unreadable: bool
) -> tuple[Recency, list[str]]:
    """One customer with no last-sale date, from a file with this column map; (history, claims)."""
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="f.csv",
                            row_count=1, status="imported", column_map=column_map)  # fmt: skip
        db.add(batch)
        db.flush()
        customer = Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=2,
                            kind="company", company_name="Acme Gems", company_key="acme gems",
                            segment="Retailers", quality_score=60, status="ready")  # fmt: skip
        db.add(customer)
        db.flush()
        if unreadable:
            db.add(DataQualityIssue(tenant_id=seed.tenant_id, customer_id=customer.id,
                                    code="INVALID_DATE", field="last_sale", severity="info",
                                    suggestion="A date could not be read"))  # fmt: skip
        run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch.id)
        db.add(run)
        db.flush()
        claims = [c.text for c in add_erp_claims(db, customer, run)]
        return history_of(db, customer, TODAY), claims


@pytest.mark.parametrize(
    ("column_map", "unreadable", "history"),
    [
        ({"Name": "company_name"}, False, "unknown"),  # no Last Sales column in the file
        ({"Name": "company_name", "Last Sales": "last_sale"}, True, "unknown"),  # "1st of May"
        ({"Name": "company_name", "Last Sales": "last_sale"}, False, "never"),  # a blank cell
    ],
)
def test_no_order_is_a_fact_only_when_the_file_says_so(
    column_map: dict[str, Any], unreadable: bool, history: str
) -> None:
    """Audit H2: a list without a Last Sales column, or a date that could not be read, must not
    become a verified "no order from us" claim, a "never ordered" pitch or score."""
    seed = seed_tenant("A", "a@a.test")
    found, claims = _record_claims(seed, column_map, unreadable)
    assert found == history
    assert ("Has no order from us on record." in claims) == (history == "never")
    angle = tailoring(Customer(segment_kind="retailer"), TODAY, "LGD USA", found)
    assert ("never ordered" in angle) == (history == "never")


def test_short_us_and_slashed_dates_are_read() -> None:
    assert parse_date("1/5/23") == dt.date(2023, 1, 5)
    assert parse_date("5-Jan-23") == dt.date(2023, 1, 5)
    assert parse_date("2023/01/05") == dt.date(2023, 1, 5)
