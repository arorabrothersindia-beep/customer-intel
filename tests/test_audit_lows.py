"""Audit L8 to L11 and M13: bad input that crashed a page, time zones and states, noindex,
the trusted proxy, and no row locks held while a model answers."""

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.db.session import system_session
from app.intake.erp import region_of
from app.intake.parse import IntakeError, read_table
from app.llm.router import Completion
from app.localtime import zone_for
from app.main import create_app
from app.models import Claim, Opportunity, Report
from app.pii.crypto import PiiCipher
from tests.factories import seed_tenant
from tests.test_analyze_e2e import FakeModel
from tests.test_analyze_e2e import _run as run_analysis  # pyright: ignore[reportPrivateUsage]
from tests.test_analyze_e2e import _seed as seed_analysis  # pyright: ignore[reportPrivateUsage]
from tests.test_reports_e2e import (
    PitchModel,
    run_pipeline,
    save_profile_via_ui,
    seed_customer_with_claims,
)
from tests.test_reports_e2e import _client as login  # pyright: ignore[reportPrivateUsage]


def test_a_huge_csv_cell_is_a_clear_error_not_a_crash() -> None:
    data = ("Name,Notes\nAcme," + "x" * 200_000 + "\n").encode()
    with pytest.raises(IntakeError, match="too large"):
        read_table("big.csv", data, max_rows=10)


def test_countries_with_several_time_zones_need_the_region() -> None:
    for country in ("CA", "AU", "MX", "BR", "RU"):
        assert zone_for(country, None) is None, country
    assert zone_for("AU", "WA") == "Australia/Perth"
    assert zone_for("CA", "ON") == "America/Toronto"
    assert zone_for("AE", None) == "Asia/Dubai"
    assert zone_for("SA", None) == "Asia/Riyadh"  # a single-zone country now known


def test_states_are_read_without_a_zip_and_when_spelled_out() -> None:
    assert region_of("12 Main St, Dallas, TX", "US") == "TX"
    assert region_of("12 Main St, Miami FL 33101", "US") == "FL"
    assert region_of("500 Elm Ave, Austin, Texas, 78701", "US") == "TX"
    assert region_of("1 Bay St, Toronto, Ontario", "CA") == "ON"
    assert region_of("48 W 47TH ST, SUITE 1210, NY, 10036", "US") == "NY"  # as before
    assert region_of("TX", "US") is None  # a lone part is the street
    assert region_of("12 Main St, Springfield", "US") is None
    assert region_of("12 Main St, Dallas, TX", "GB") is None


def test_only_caddy_is_trusted_for_client_addresses() -> None:
    """Audit L11: X-Forwarded-For counts only from Caddy's fixed address, not any container."""
    compose = (Path(__file__).parent.parent / "deploy" / "compose.prod.yml").read_text("utf-8")
    trusted = re.search(r'FORWARDED_ALLOW_IPS:\s*"([^"]+)"', compose)
    caddy = re.search(r"ipv4_address:\s*(\S+)", compose)
    assert trusted
    assert caddy
    assert trusted.group(1) == caddy.group(1) != "*"


def test_pages_ask_search_engines_not_to_index_them() -> None:
    client = TestClient(create_app(), follow_redirects=False)
    response = client.get("/login")
    assert response.headers["x-robots-tag"] == "noindex, nofollow"


def _others_writing() -> int:
    """Transactions in this database, other than ours, that have written something: a row
    lock, or an insert holding the customer by its key (audit M13). The cost ledger is the one
    exception by design: each call is written at once in its own short transaction, and with
    calls asked side by side (D110, D125) one call's entry can land while another is asked."""
    with system_session() as db:
        return (
            db.scalar(
                text(
                    "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
                    "WHERE l.locktype = 'transactionid' AND l.pid <> pg_backend_pid() "
                    "AND a.datname = current_database() "
                    "AND a.query NOT ILIKE 'INSERT INTO llm_calls%'"
                )
            )
            or 0
        )


class _Watching:
    """A scripted model that notes, at every question, whether the step has written yet."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.name = inner, inner.name
        self.writing: list[int] = []

    def complete(self, **kw: Any) -> Completion:
        self.writing.append(_others_writing())
        return self.inner.complete(**kw)


@pytest.mark.usefixtures("db_clean")
def test_analysis_writes_nothing_while_the_model_is_answering(cipher: PiiCipher) -> None:
    seed_analysis(seed_tenant("A", "a@a.test"), cipher)
    model = _Watching(FakeModel())
    run_analysis(model)  # pyright: ignore[reportArgumentType]
    assert model.writing == [0, 0, 0, 0]  # extract, verify, images, highlights (D125)
    with system_session() as db:
        assert (db.scalar(select(func.count()).select_from(Claim)) or 0) > 0  # written after


@pytest.mark.usefixtures("db_clean")
def test_the_report_writes_nothing_while_the_pitch_is_written(cipher: PiiCipher) -> None:
    seed = seed_tenant("LGD", "admin@lgd.test")
    seed_customer_with_claims(seed, cipher)
    assert save_profile_via_ui(login("admin@lgd.test")) == 303
    model = _Watching(PitchModel())
    run_pipeline(model)
    assert model.writing == [0, 0]  # the pitch and the business potential (D112)
    with system_session() as db:
        report = db.scalars(select(Report)).one()
        assert report.summary  # the answer still reached the report
        assert db.scalar(select(func.count()).select_from(Opportunity)) == 2
