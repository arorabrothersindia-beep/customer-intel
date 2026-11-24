"""Business potential (D112): only backed findings survive, thin evidence caps the ratings,
money comes only from the tenant's own order values, and the briefing shows it all."""

from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import Report, Tenant
from app.pii.crypto import PiiCipher
from app.reports import assessment as a
from app.research.jewelry import jewelry_profile
from app.research.profile_types import Evidenced
from tests.factories import seed_tenant
from tests.test_reports_e2e import (
    PitchModel,
    _client,  # pyright: ignore[reportPrivateUsage]
    _csrf,  # pyright: ignore[reportPrivateUsage]
    assessment_answer,
    run_pipeline,
    save_profile_via_ui,
    seed_customer_with_claims,
)


def _out() -> a.AssessOut:
    return a.AssessOut.model_validate(assessment_answer("C1", "C2", "C3"))


def _keep(part: str, point: a.Point) -> dict[str, Any] | None:
    """Stands in for the pitch's checks: C1 and C2 are verified facts, C3 is inferred."""
    if not {"C1", "C2"} & set(point.claims):
        return None
    return {"text": point.text, "claims": point.claims}


def test_only_backed_points_survive_and_empty_findings_say_not_available() -> None:
    got = a.checked(_out(), _keep, {"LGD-SOL"}, verified_web_facts=12, erp_only=False)
    findings = {f["key"]: f for f in got["findings"]}
    assert list(findings) == list(a.FINDINGS)
    assert findings["prospecting"]["status"] == "found"
    assert findings["purchasing"]["status"] == "not_available"  # its one line named money
    assert findings["suppliers"]["status"] == "not_available"  # cited an unknown fact
    assert findings["cross_sell"]["status"] == "not_available"  # inferred fact only
    assert findings["growth"]["points"] == []
    assert [o["ref"] for o in got["offers"]] == ["LGD-SOL"]  # GOLD-BAR is not ours
    assert got["capacity"] == "unknown"  # no backed reason
    assert (got["potential"], got["priority"]) == ("high", "high")


def test_thin_evidence_caps_the_ratings() -> None:
    got = a.checked(_out(), _keep, {"LGD-SOL"}, verified_web_facts=2, erp_only=False)
    assert (got["potential"], got["priority"]) == ("medium", "medium")
    assert any("capped at medium" in n for n in got["notes"])
    erp = a.checked(_out(), _keep, set(), verified_web_facts=30, erp_only=True)
    assert erp["potential"] == "medium"


def test_priority_never_outruns_potential() -> None:
    out = _out()
    out.potential = "low"
    got = a.checked(out, _keep, set(), verified_web_facts=12, erp_only=False)
    assert (got["potential"], got["priority"]) == ("low", "low")


def _item(text: str) -> Evidenced:
    return Evidenced(value=text, status="verified", source_url="https://x.test/", snippet=None)


VALUES: dict[str, dict[str, Decimal | None]] = {
    "retailer": {"first_order": Decimal(5000), "yearly": Decimal(40000)},
          "wholesaler": {"first_order": Decimal(20000), "yearly": None}}  # fmt: skip


def test_the_estimate_scales_your_own_values_and_lists_every_assumption() -> None:
    jewelry = jewelry_profile([
        ("business_model", _item("Is a family-run retail jeweller.")),
        ("location", _item("Has three showrooms in New Jersey.")),
        ("positioning", _item("Sells luxury high-end bridal jewellery.")),
    ])  # fmt: skip
    e = a.estimate(VALUES, "USD", jewelry, None)
    assert e.available
    assert e.customer_type == "Retail jeweller"
    # 5,000 x 2 (three stores) x 1.3 (luxury) = 13,000, shown as 70% to 130%.
    assert e.first_order == (Decimal(9100), Decimal(17000))
    assert e.yearly == (Decimal(73000), Decimal(140000))
    assert e.orders_a_year == Decimal("8.0")
    assert any("3 stores" in x for x in e.assumptions)
    assert any("luxury" in x for x in e.assumptions)


def test_no_figure_without_a_basis() -> None:
    unknown = a.estimate(VALUES, "USD", None, None)
    assert not unknown.available
    assert unknown.reason is not None
    assert "not known" in unknown.reason
    online = a.estimate(VALUES, "USD", None, "etailer")  # from your records, no values set
    assert not online.available
    assert "No typical order value is set for a online store" in (online.reason or "")
    wholesaler = a.estimate(VALUES, "USD", None, "wholesaler")
    assert wholesaler.first_order == (Decimal(14000), Decimal(26000))
    assert wholesaler.yearly is None


def test_a_manufacturer_with_a_shop_is_valued_as_a_manufacturer() -> None:
    jewelry = jewelry_profile([
        ("business_model", _item("Manufactures rings in its own workshop.")),
        ("location", _item("Has a retail showroom in Dallas.")),
    ])  # fmt: skip
    assert a.customer_type(jewelry, "retailer") == "manufacturer"


@pytest.mark.usefixtures("db_clean")
def test_the_briefing_shows_business_potential(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    admin = _client("admin@lgd.test")
    assert save_profile_via_ui(admin) == 303
    form = {"csrf_token": _csrf(admin, "/admin/settings"), "monthly_budget_inr": "0",
            "report_days": "365", "post_days": "90", "page_text_days": "30",
            "llm_enabled": "on", "order_currency": "USD", "first_order_retailer": "5,000",
            "yearly_retailer": "40000"}  # fmt: skip
    assert admin.post("/admin/settings", data=form).status_code == 303
    model = PitchModel()
    run_pipeline(model)

    assert len(model.assessed) == 1
    with system_session() as db:
        tenant = db.get(Tenant, seed.tenant_id)
        assert tenant is not None
        assert tenant.settings["order_values"]["retailer"]["first_order"] == "5000"
        report = db.scalars(select(Report)).one()
        stored = (report.pitch or {})["assessment"]
        assert stored["potential"] == "medium"  # few verified facts: capped
        assert all("$" not in p["text"] for f in stored["findings"] for p in f["points"])
    page = admin.get(f"/customers/{customer_id}/report")
    assert page.status_code == 200
    assert "Business potential" in page.text
    assert "Not available" in page.text
    assert "Revenue opportunity" in page.text
