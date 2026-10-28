"""The structured company profile: evidence on every value, null without evidence."""

import datetime as dt
import json

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import Claim, Customer, Evidence, ResearchRun, Source
from app.pii.crypto import PiiCipher
from app.research.company_profile import build_profile
from tests.factories import seed_tenant
from tests.test_reports_e2e import seed_customer_with_claims

pytestmark = pytest.mark.usefixtures("db_clean")

ADDRESS = {"@type": "PostalAddress", "addressLocality": "San Francisco", "addressRegion": "CA"}
LD = {"@context": "https://schema.org", "@type": "JewelryStore", "name": "Acme Jewels",
      "telephone": "+1 415 555 0100", "address": ADDRESS}  # fmt: skip


def test_every_value_has_evidence_and_empty_fields_are_null(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        run = db.scalars(select(ResearchRun)).one()
        page = db.scalars(select(Source)).one()
        # A service fact whose quote was never found on the page has no evidence: left out.
        weak = Claim(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer.id,
                     field="service", text="Repairs watches.", status="verified",
                     basis="text")  # fmt: skip
        db.add(weak)
        db.flush()
        db.add(Evidence(tenant_id=seed.tenant_id, claim_id=weak.id, source_type="page",
                        page_id=page.id, quote="Repairs watches.", quote_found=False,
                        accessed_at=dt.datetime.now(dt.UTC)))  # fmt: skip
        # The company's own structured data on its site gives its business contact details.
        db.add(Source(tenant_id=seed.tenant_id, customer_id=customer.id,
                      url="https://acme-jewels.test/contact", final_url="https://acme-jewels.test/contact",
                      fetched_at=dt.datetime.now(dt.UTC), http_status=200, content_type="text/html",
                      content_hash="y", title="Contact", text="Contact",
                      raw=f'<script type="application/ld+json">{json.dumps(LD)}</script>'.encode(),
                      adapter="website:1"))  # fmt: skip
        db.commit()

        profile = build_profile(db, customer, run.id)

    assert profile.website == "https://acme-jewels.test"
    assert profile.products is not None
    assert [p.value for p in profile.products] == [
        "Designs lab-grown diamond engagement rings.",  # verified first
        "Launched a bridal collection in October.",
        "Shows solitaire rings in its photos.",
    ]
    assert all(p.source_url and p.snippet for p in profile.products)
    assert "Has 500 employees." not in profile.model_dump_json()  # unverified: never in the profile
    assert profile.services is None  # its only fact had no evidence found
    assert profile.target_customers is None  # nothing found at all
    assert profile.contact is not None
    contact = {c.value for c in profile.contact}
    assert "telephone: +1 415 555 0100" in contact
    assert "address: San Francisco, CA" in contact
    assert all(c.source_url == "https://acme-jewels.test/contact" for c in profile.contact)
    # The jewellery view reads the same checked facts and cites the same quotes.
    assert profile.jewelry is not None
    assert profile.jewelry.diamond_type == "lab_grown"
    assert [b.value for b in profile.jewelry.bridal] == [p.value for p in profile.products]
    assert profile.jewelry.watches == []  # "Repairs watches." had no evidence found
