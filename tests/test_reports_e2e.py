"""M6 end to end: product profile, report generation rules, report page and exports."""

import csv
import datetime as dt
import io
import json
import re
import uuid
from typing import Any

import pytest
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select

from app.config import get_settings
from app.db.session import system_session
from app.intake.records import CleanRecord
from app.llm.router import Completion, LLMProvider, Router
from app.main import create_app
from app.models import (
    AuditLog,
    Claim,
    Customer,
    Evidence,
    ImportBatch,
    Opportunity,
    Report,
    ResearchRun,
    Source,
)
from app.pii.crypto import PiiCipher
from app.pii.vault import build_pii_row
from app.research.steps import DEFAULT_STEPS
from app.worker import drain
from tests.factories import PASSWORD, ImageFetcher, Seed, add_user, seed_tenant

pytestmark = pytest.mark.usefixtures("db_clean")

NOW = dt.datetime.now(dt.UTC)
SECRETS = ["owner.secret@acme-jewels.test", "+14155552671", "Owner Secretname"]
PRODUCTS = """LGD-SOL | Lab-grown solitaires | IGI-certified round and oval stones 0.5-3 ct | mid
LGD-MEL | Melee packs | Matched lab-grown melee for pave and halo settings | low"""


class PitchModel:
    """Writes a pitch with deliberate mistakes that validation must remove."""

    name = "fake"

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []  # pitch requests
        self.assessed: list[dict[str, Any]] = []  # business potential requests (D112)

    def complete(self, **kw: Any) -> Completion:
        text: str = kw["content"][0]["text"]
        ids = dict(re.findall(r"^(C\d+) \[\w+\] \(\w+\) (.*)$", text, re.M))
        rings = next(cid for cid, t in ids.items() if "engagement rings" in t)
        bridal = next(cid for cid, t in ids.items() if "bridal" in t)
        image = next(cid for cid, t in ids.items() if "solitaire" in t)
        if kw["system"].startswith("You assess one business"):
            self.assessed.append(kw)
            return Completion(json.dumps(assessment_answer(rings, bridal, image)), "end_turn",
                              3000, 800)  # fmt: skip
        self.requests.append(kw)
        data: dict[str, Any] = {
            "summary": {"text": "Acme designs lab-grown engagement rings in San Francisco.",
                        "claims": [rings], "factual": True},
            "opportunities": [
                {"product_ref": "LGD-SOL", "title": "Solitaire supply for bridal line",
                 "rationale": "Their bridal launch needs certified solitaires.",
                 "claims": [rings, bridal]},
                {"product_ref": "lgd-mel", "title": "Melee for halo settings",
                 "rationale": "Images suggest halo designs.", "claims": [image]},
                {"product_ref": "GOLD-BAR", "title": "Gold bars", "rationale": "Invented",
                 "claims": [rings]},
                {"product_ref": "LGD-SOL", "title": "Uncited idea", "rationale": "No facts",
                 "claims": []},
            ],
            "opener": {"text": "Your solitaire photos look great.", "claims": [image],
                       "factual": True},
            "talking_points": [
                {"text": "You design lab-grown engagement rings.", "claims": [rings],
                 "factual": True},
                {"text": "Your bridal collection launched recently.", "claims": [bridal],
                 "factual": True},
                {"text": "You already stock our melee.", "claims": ["C99"], "factual": True},
                {"text": "As a Hindu-owned business you value tradition.", "claims": [rings],
                 "factual": True},
                {"text": "Would samples help your next launch?", "claims": [bridal],
                 "factual": False},
                {"text": "Can we send you our catalogue?", "claims": [], "factual": False},
            ],
            "personal_points": [
                {"text": "Your new bridal collection.", "claims": [bridal], "factual": True},
                {"text": "Your lab-grown engagement rings.", "claims": [rings], "factual": True},
                {"text": "Your solitaire photos.", "claims": [image], "factual": True},
                {"text": "Your bridal and rings focus.", "claims": [rings, bridal],
                 "factual": True},
            ],
            "call_script": [
                {"text": "Hi, I'm calling about your bridal launch.", "claims": [bridal],
                 "factual": True},
                {"text": "Which ring styles sell best for you?", "claims": [rings],
                 "factual": False},
                {"text": "Thanks for your time.", "claims": [], "factual": False},
            ],
            "objections": [
                {"objection": f"Price {i}", "response": "We match quality to budget.",
                 "claims": []} for i in range(4)
            ],
            "likely_needs": [  # D113: one good, one on an unknown fact, one with no question
                {"need": {"text": "They probably need solitaire centre stones for their bridal "
                                  "collection.", "claims": [bridal], "factual": True},
                 "question": {"text": "How do you source centre stones for your bridal "
                                      "collection?", "claims": [bridal], "factual": False}},
                {"need": {"text": "They probably need melee.", "claims": ["C99"],
                          "factual": True},
                 "question": {"text": "Do you use melee?", "claims": [], "factual": False}},
                {"need": {"text": "They probably need lab-grown engagement ring stones.",
                          "claims": [rings], "factual": True},
                 "question": {"text": "", "claims": [], "factual": False}},
            ],
        }  # fmt: skip
        return Completion(json.dumps(data), "end_turn", 4000, 1500)


def assessment_answer(rings: str, bridal: str, image: str) -> dict[str, Any]:
    """A business potential answer with mistakes the checks must catch (D112)."""

    def found(text: str, ids: list[str]) -> dict[str, Any]:
        return {"status": "found", "points": [{"text": text, "claims": ids}]}

    none: dict[str, Any] = {"status": "not_available", "points": []}
    return {
        "prospecting": found("They design lab-grown engagement rings.", [rings]),
        "purchasing": {"status": "limited", "points": [
            {"text": "They buy about $50,000 of stones a year.", "claims": [rings]},  # money
        ]},
        "gaps": found("Their bridal collection needs solitaire centre stones.", [bridal]),
        "demand": found("Their bridal collection launched recently.", [bridal]),
        "suppliers": {"status": "found", "points": [
            {"text": "They buy from a supplier in Antwerp.", "claims": ["C99"]},  # unknown fact
        ]},
        "cross_sell": found("Their solitaire photos suggest halo settings.", [image]),  # inferred
        "repeat": found("Their bridal collection suggests regular orders.", [bridal]),
        "partnership": none,
        "growth": none,
        "potential": "high",
        "potential_reason": {"text": "They design lab-grown engagement rings.",
                             "claims": [rings]},
        "priority": "high",
        "priority_reason": {"text": "Their bridal collection launched recently.",
                            "claims": [bridal]},
        "capacity": "medium",
        "capacity_reason": None,
        "offers": [
            {"product_ref": "lgd-sol", "reason": {"text": "Their bridal collection needs "
                                                          "solitaires.", "claims": [bridal]}},
            {"product_ref": "GOLD-BAR", "reason": {"text": "Invented.", "claims": [rings]}},
        ],
        "immediate": [{"text": "Offer solitaires for their bridal collection.",
                       "claims": [bridal]}],
        "repeat_level": "medium",
        "partnership_level": "unknown",
    }  # fmt: skip


def seed_customer_with_claims(seed: Seed, cipher: PiiCipher) -> uuid.UUID:
    with system_session() as db:
        batch = ImportBatch(tenant_id=seed.tenant_id, uploaded_by=seed.admin_id, file_name="f.csv",
                            row_count=1, status="imported", research_status="running")  # fmt: skip
        db.add(batch)
        db.flush()
        customer = Customer(tenant_id=seed.tenant_id, batch_id=batch.id, source_row=2,
                            kind="company", company_name="=Acme Jewels", company_key="acme jewels",
                            city="San Francisco", country="US", quality_score=90, status="ready",
                            website_status="confirmed",
                            resolved_website="https://acme-jewels.test")  # fmt: skip
        db.add(customer)
        db.flush()
        db.add(build_pii_row(cipher, tenant_id=seed.tenant_id, customer_id=customer.id,
                             record=CleanRecord(2, "company", contact_name="Owner Secretname",
                                                phone_e164="+14155552671",
                                                email="owner.secret@acme-jewels.test"),
                             source="test"))  # fmt: skip
        page = Source(tenant_id=seed.tenant_id, customer_id=customer.id,
                      url="https://acme-jewels.test", final_url="https://acme-jewels.test",
                      fetched_at=NOW, http_status=200, content_type="text/html", content_hash="x",
                      raw=b"", title="Acme Jewels", text="...", adapter="website:1")  # fmt: skip
        run = ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id, batch_id=batch.id,
                          step="analyze", gaps={"items": []})  # fmt: skip
        db.add_all([page, run])
        db.flush()
        for text, status, basis in [
            ("Designs lab-grown diamond engagement rings.", "verified", "text"),
            ("Launched a bridal collection in October.", "verified", "text"),
            ("Shows solitaire rings in its photos.", "inferred", "image"),
            ("Has 500 employees.", "unverified", "text"),
        ]:
            claim = Claim(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer.id,
                          field="product", text=text, status=status, basis=basis)  # fmt: skip
            db.add(claim)
            db.flush()
            db.add(Evidence(tenant_id=seed.tenant_id, claim_id=claim.id, source_type="page",
                            page_id=page.id, quote=text, quote_found=status != "unverified",
                            accessed_at=NOW))  # fmt: skip
        db.commit()
        return customer.id


def _client(email: str) -> TestClient:
    client = TestClient(create_app(), follow_redirects=False)
    assert client.post("/login", data={"email": email, "password": PASSWORD}).status_code == 303
    return client


def _csrf(client: TestClient, path: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


def save_profile_via_ui(client: TestClient, products: str = PRODUCTS) -> int:
    return client.post(
        "/admin/product-profile",
        data={"csrf_token": _csrf(client, "/admin/product-profile"),
              "offering": "Certified lab-grown diamonds for jewellers.",
              "segments": "Independent jewellers in the US, UK and India.",
              "proof_points": "IGI certificates on every stone over 0.3 ct.",
              "products": products},
    ).status_code  # fmt: skip


def run_pipeline(model: LLMProvider) -> None:
    settings = get_settings()
    drain(worker_id="w1", fetcher=ImageFetcher(), settings=settings, llm=Router(model, settings),
          steps=DEFAULT_STEPS)  # fmt: skip


def test_report_keeps_only_backed_content(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    seed_customer_with_claims(seed, cipher)
    admin = _client("admin@lgd.test")
    assert save_profile_via_ui(admin) == 303
    model = PitchModel()

    run_pipeline(model)

    prompt = model.requests[0]["content"][0]["text"]
    assert "Has 500 employees" not in prompt  # unverified never reaches the model
    for secret in SECRETS:
        assert secret not in json.dumps(model.requests[0])
    assert model.requests[0]["model"] == "claude-haiku-5-5"

    with system_session() as db:
        report = db.scalars(select(Report)).one()
        opps = db.scalars(select(Opportunity).order_by(Opportunity.rank)).all()
        run = db.scalars(select(ResearchRun)).one()
    assert report.summary == "Acme designs lab-grown engagement rings in San Francisco."
    assert [(o.product_ref, o.inferred) for o in opps] == [("LGD-SOL", False), ("LGD-MEL", True)]
    pitch = report.pitch or {}
    assert pitch["opener"] is None  # rested only on an image-inferred fact
    assert [p["text"] for p in pitch["talking_points"]] == [
        "You design lab-grown engagement rings.",
        "Your bridal collection launched recently.",
        "Would samples help your next launch?",
    ]
    assert len(pitch["objections"]) == 3
    dropped = json.dumps(report.dropped)
    for reason in ("unknown product code GOLD-BAR", "no customer fact cited",
                   "no verified fact cited", "protected characteristic"):  # fmt: skip
        assert reason in dropped, reason
    assert "Only 3 talking points" in " ".join(run.gaps["items"])


def test_report_page_contact_reveal_and_exports(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    add_user(seed, "rep@lgd.test", "rep")
    admin = _client("admin@lgd.test")
    save_profile_via_ui(admin)
    run_pipeline(PitchModel())

    rep = _client("rep@lgd.test")
    page = rep.get(f"/customers/{customer_id}/report")
    assert page.status_code == 200
    assert "Solitaire supply for bridal line" in page.text
    assert 'href="#c1"' in page.text  # claim footnotes link to evidence
    assert "Owner Secretname" not in page.text
    assert "1 statement not used" in page.text

    revealed = rep.post(
        f"/customers/{customer_id}/contact",
        data={"csrf_token": _csrf(rep, f"/customers/{customer_id}/report")},
    )
    assert "Owner Secretname" in revealed.text
    with system_session() as db:
        views = db.scalars(select(AuditLog).where(AuditLog.action == "pii.viewed")).all()
    assert len(views) == 1

    docx = rep.get(f"/customers/{customer_id}/report.docx")
    assert docx.status_code == 200
    text = "\n".join(p.text for p in Document(io.BytesIO(docx.content)).paragraphs)
    assert "Solitaire supply for bridal line" in text
    assert "Has 500 employees" not in text

    pdf = rep.get(f"/customers/{customer_id}/report.pdf")
    assert pdf.status_code in (200, 503)  # 503 where WeasyPrint's native libraries are absent
    if pdf.status_code == 200:
        assert pdf.content.startswith(b"%PDF")

    with system_session() as db:
        batch_id = db.scalars(select(ImportBatch.id)).one()
    assert rep.get(f"/batches/{batch_id}/export.xlsx").status_code == 403
    sheet = load_workbook(io.BytesIO(admin.get(f"/batches/{batch_id}/export.xlsx").content)).active
    assert sheet is not None
    rows = list(sheet.iter_rows(values_only=True))
    assert rows[0][2] == "company"
    assert rows[1][2] == "'=Acme Jewels"  # formula injection neutralized
    assert rows[1][10] == 2  # verified facts
    assert rows[1][12] == "Solitaire supply for bridal line"
    csv_rows = list(
        csv.reader(io.StringIO(admin.get(f"/batches/{batch_id}/export.csv").text.lstrip("﻿")))
    )
    assert csv_rows[1][2] == "'=Acme Jewels"

    sample = admin.get("/admin/audit-sample.csv?n=10")
    sample_rows = list(csv.reader(io.StringIO(sample.text.lstrip("﻿"))))
    assert len(sample_rows) == 1 + 3  # verified + inferred claims only
    assert {r[2] for r in sample_rows[1:]} == {"verified", "inferred"}
    assert rep.get("/admin/audit-sample.csv").status_code == 403


def test_no_profile_means_no_pitch_and_regenerate_after_saving(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    model = PitchModel()

    run_pipeline(model)

    assert model.requests == []
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        assert db.scalars(select(Report)).one().pitch is None
    assert "No product profile yet" in " ".join(run.gaps["items"])

    admin = _client("admin@lgd.test")
    save_profile_via_ui(admin)
    response = admin.post(
        f"/customers/{customer_id}/regenerate",
        data={"csrf_token": _csrf(admin, f"/customers/{customer_id}/report")},
    )
    assert response.status_code == 303
    run_pipeline(model)

    with system_session() as db:
        versions = sorted(db.scalars(select(Report.version)).all())
    assert versions == [1, 2]
    assert "Solitaire supply" in admin.get(f"/customers/{customer_id}/report").text


def test_product_profile_validation_and_versions() -> None:
    seed_tenant("LGD", "admin@lgd.test")
    admin = _client("admin@lgd.test")

    assert save_profile_via_ui(admin, "only two | parts") == 400
    assert save_profile_via_ui(admin, "A | x | y\nA | x | y") == 400  # bad and duplicate codes
    assert save_profile_via_ui(admin) == 303
    assert (
        save_profile_via_ui(admin, PRODUCTS + "\nLGD-FAN | Fancy colours | Pink and blue stones")
        == 303
    )
    page = admin.get("/admin/product-profile")
    assert "Current version: 2" in page.text
    assert "LGD-FAN | Fancy colours" in page.text


def test_reports_are_tenant_scoped(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    save_profile_via_ui(_client("admin@lgd.test"))
    run_pipeline(PitchModel())
    seed_tenant("Other", "admin@other.test")
    intruder = _client("admin@other.test")

    for path in ("report", "report.docx", "report.pdf"):
        assert intruder.get(f"/customers/{customer_id}/{path}").status_code == 404
    response = intruder.post(
        f"/customers/{customer_id}/contact", data={"csrf_token": _csrf(intruder, "/batches")}
    )
    assert response.status_code == 404
    assert intruder.get("/admin/audit-sample.csv").text.count("\n") == 1  # header only


def test_call_brief_fits_one_screen_and_steps_through_the_list(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    add_user(seed, "rep@lgd.test", "rep")
    admin = _client("admin@lgd.test")
    save_profile_via_ui(admin)
    run_pipeline(PitchModel())

    rep = _client("rep@lgd.test")
    brief = rep.get(f"/customers/{customer_id}/brief")
    assert brief.status_code == 200
    assert "Your new bridal collection." in brief.text  # the personal points lead the brief
    assert "Solitaire supply for bridal line" in brief.text  # best opportunity
    assert 'id="email-text"' in brief.text
    assert "Owner Secretname" not in brief.text
    assert 'rel="next"' not in brief.text  # the only reported customer in its list

    revealed = rep.post(
        f"/customers/{customer_id}/brief",
        data={"csrf_token": _csrf(rep, f"/customers/{customer_id}/brief")},
    )
    assert 'href="tel:+14155552671"' in revealed.text
    assert "Hi Owner," in revealed.text  # the email draft greets the contact
    with system_session() as db:
        view = db.scalars(select(AuditLog).where(AuditLog.action == "pii.viewed")).one()
    assert view.details == {"purpose": "call_prep"}

    # Two more reported customers in the same list: Previous / Next follow the call queue
    # (best fit first; none is scored here, so by name).
    with system_session() as db:
        report = db.scalars(select(Report)).one()
        original = db.get(Customer, customer_id)
        assert original
        later: list[uuid.UUID] = []
        for row in (3, 4):
            other = Customer(tenant_id=seed.tenant_id, batch_id=original.batch_id, source_row=row,
                             kind="company", company_name=f"Other {row}", quality_score=80,
                             status="ready")  # fmt: skip
            db.add(other)
            db.flush()
            db.add(Report(tenant_id=seed.tenant_id, run_id=report.run_id, customer_id=other.id,
                          version=1, pitch=report.pitch))  # fmt: skip
            later.append(other.id)
        db.commit()
    middle = rep.get(f"/customers/{later[0]}/brief").text
    assert f'href="/customers/{customer_id}/brief" rel="prev"' in middle
    assert f'href="/customers/{later[1]}/brief" rel="next"' in middle
    assert "2 / 3" in middle
    report_page = rep.get(f"/customers/{customer_id}/report").text
    assert f'href="/customers/{later[0]}/report" rel="next"' in report_page
    assert f'href="/customers/{customer_id}/brief"' in report_page


def test_call_mode_walks_through_the_call_one_step_at_a_time(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    add_user(seed, "rep@lgd.test", "rep")
    save_profile_via_ui(_client("admin@lgd.test"))
    run_pipeline(PitchModel())
    rep = _client("rep@lgd.test")
    url = f"/customers/{customer_id}/brief"

    points = rep.get(f"{url}?step=2").text
    assert '<input type="checkbox"><span>You design lab-grown engagement rings.</span>' in points
    assert f'href="{url}?step=3"' in points  # Next: ask
    ask = rep.get(f"{url}?step=3").text
    assert '<li data-copy-line="Which ring styles sell best for you?">' in ask
    # All four steps are on the page (D103); only the asked one is shown.
    step_card = ask.split('data-step-panel="3"')[1].split('data-step-panel="4"')[0]
    assert step_card.startswith(">")  # not hidden
    assert 'data-step-panel="1" hidden' in ask
    assert "Hi, I&#39;m calling about your bridal launch." not in step_card  # not a question
    assert "Copy a follow-up email" in rep.get(f"{url}?step=4").text
    assert rep.get(f"{url}?step=5").status_code == 422

    revealed = rep.post(url, data={"csrf_token": _csrf(rep, url), "step": "3"})
    assert 'href="tel:+14155552671"' in revealed.text
    assert '<a href="/customers/' in revealed.text
    current = 'aria-current="step"><span class="step-n">3</span><span class="step-name">Ask</span>'
    assert current in revealed.text  # stays on the step it was on


def test_report_shows_freshness_and_older_versions(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    admin = _client("admin@lgd.test")
    save_profile_via_ui(admin)
    run_pipeline(PitchModel())
    url = f"/customers/{customer_id}/report"

    first = admin.get(url).text
    assert "Version 1, written today" in first
    assert "read " in first  # each page quote says when it was read
    assert "version-menu" not in first  # one version: no picker

    save_profile_via_ui(admin)  # products move to version 2
    stale = admin.get(url).text
    assert "Written with products version 1; you now have version 2." in stale
    assert f'action="/customers/{customer_id}/regenerate"' in stale

    rewrite = admin.post(
        f"/customers/{customer_id}/regenerate", data={"csrf_token": _csrf(admin, url)}
    )
    assert rewrite.status_code == 303
    run_pipeline(PitchModel())

    latest = admin.get(url).text
    assert "Version 2, written today" in latest
    assert "2 versions" in latest
    assert "What changed since version 1" in latest
    assert "Uses products version 2 (was version 1)" in latest
    assert "you now have version" not in latest

    older = admin.get(f"{url}?version=1").text
    assert "viewing version 1 of 2" in older
    assert f"/customers/{customer_id}/report.docx?version=1" in older
    assert admin.get(f"/customers/{customer_id}/report.docx?version=1").status_code == 200
    assert admin.get(f"{url}?version=9", headers={"accept": "text/html"}).status_code == 404


def test_every_pitch_line_cites_a_report_fact_and_the_audit_catches_one_that_does_not(
    cipher: PiiCipher,
) -> None:
    from app.reports.generate import audit_pitch

    seed = seed_tenant("LGD", "admin@lgd.test")
    seed_customer_with_claims(seed, cipher)
    save_profile_via_ui(_client("admin@lgd.test"))
    run_pipeline(PitchModel())

    with system_session() as db:
        report = db.scalars(select(Report)).one()
        statuses = {str(c.id): c.status for c in db.scalars(select(Claim))}
    pitch = dict(report.pitch or {})
    assert [p["text"] for p in pitch["personal_points"]] == [
        "Your new bridal collection.",
        "Your lab-grown engagement rings.",
        # "Your solitaire photos." rests on an image-inferred fact alone: dropped
        "Your bridal and rings focus.",
    ]
    assert [p["text"] for p in pitch["call_script"]] == [
        "Hi, I'm calling about your bridal launch.",
        "Which ring styles sell best for you?",  # a question citing the fact that prompts it
    ]
    assert "Can we send you our catalogue?" not in json.dumps(pitch)  # uncited: dropped
    assert audit_pitch(pitch, statuses) == []  # the pitch audit passes

    tampered = json.loads(json.dumps(pitch))
    tampered["talking_points"].append({"text": "Invented line.", "claims": []})
    tampered["call_script"][0]["claims"] = ["C99"]
    assert audit_pitch(tampered, statuses) == [
        "talking_points 4: no citation",
        "call_script 1: cites a fact that is not in the report",
    ]


def test_an_unchanged_pitch_is_reused_not_paid_again(cipher: PiiCipher) -> None:
    from app.research.queue import regenerate_report

    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    save_profile_via_ui(_client("admin@lgd.test"))
    model = PitchModel()
    run_pipeline(model)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        assert regenerate_report(db, customer=customer, user_id=seed.admin_id, ip=None)
        db.commit()
    run_pipeline(model)

    assert len(model.requests) == 1  # the second report cost nothing
    with system_session() as db:
        first, second = db.scalars(select(Report).order_by(Report.version)).all()
        assert (first.pitch or {})["talking_points"] == (second.pitch or {})["talking_points"]
        assert second.dropped["reused_from_version"] == 1
        opps = db.scalars(select(Opportunity).where(Opportunity.report_id == second.id)).all()
        assert [o.product_ref for o in sorted(opps, key=lambda o: o.rank)] == ["LGD-SOL", "LGD-MEL"]


def test_a_pitch_without_talking_points_is_asked_for_again(cipher: PiiCipher) -> None:
    from app.reports.generate import RETRY_NOTE

    class OpenerOnly(PitchModel):
        def complete(self, **kw: Any) -> Completion:
            done = super().complete(**kw)
            if len(self.requests) == 1:  # the first answer leaves out the talking points
                data = json.loads(done.text)
                data["talking_points"] = []
                return Completion(json.dumps(data), "end_turn", 400, 300)
            return done

    seed = seed_tenant("LGD", "admin@lgd.test")
    seed_customer_with_claims(seed, cipher)
    save_profile_via_ui(_client("admin@lgd.test"))
    model = OpenerOnly()
    run_pipeline(model)

    assert len(model.requests) == 2
    assert RETRY_NOTE.strip() in model.requests[1]["content"][0]["text"]
    with system_session() as db:
        report = db.scalars(select(Report)).one()
    assert len((report.pitch or {})["talking_points"]) >= 2


def test_an_incomplete_pitch_is_never_reused(cipher: PiiCipher) -> None:
    from app.research.queue import regenerate_report

    class Empty(PitchModel):
        def complete(self, **kw: Any) -> Completion:
            data = json.loads(super().complete(**kw).text)
            data["talking_points"] = []
            return Completion(json.dumps(data), "end_turn", 400, 300)

    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    save_profile_via_ui(_client("admin@lgd.test"))
    empty = Empty()
    run_pipeline(empty)  # asks twice, gets nothing usable both times
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        assert regenerate_report(db, customer=customer, user_id=seed.admin_id, ip=None)
        db.commit()
    model = PitchModel()
    run_pipeline(model)
    assert len(model.requests) == 1  # written fresh, not copied from the empty one
