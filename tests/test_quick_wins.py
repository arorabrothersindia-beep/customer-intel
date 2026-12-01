"""D104, the audit's quick wins: one name per thing, a visible focus ring on fields, and
single-key shortcuts that can be turned off."""

import re
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import ImportBatch
from tests.factories import add_user, seed_tenant
from tests.test_calls import briefed, signed_in

pytestmark = pytest.mark.usefixtures("db_clean")
STATIC = Path(__file__).parent.parent / "app" / "static"


def test_fields_show_the_solid_focus_ring() -> None:
    css = (STATIC / "app.css").read_text("utf-8")
    field_focus = re.search(r"input:focus, select:focus, textarea:focus \{([^}]*)\}", css)
    assert field_focus
    assert "outline: none" not in field_focus.group(1)  # the global ring is not switched off
    assert re.search(
        r"select:focus-visible, textarea:focus-visible \{\s*outline: 2px solid var\(--focus\)", css
    )


def test_single_key_shortcuts_can_be_turned_off() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    (customer,) = briefed(seed, 1)
    page = signed_in("rep@a.test").get(f"/customers/{customer}/report").text
    assert "data-keys-toggle" in page
    assert "Turn off keyboard shortcuts" in page
    js = (STATIC / "app.js").read_text("utf-8")
    assert js.count("keysOff() ||") == 1  # Review's single keys check the switch


def test_one_name_per_thing() -> None:
    seed = seed_tenant("A", "a@a.test")
    first, *_ = briefed(seed, 2)
    admin = signed_in("a@a.test")
    customers = admin.get("/customers").text
    assert "View briefing" in customers
    assert "View report" not in customers
    assert "Call brief" not in customers
    assert "Start call" not in customers  # the call screen is gone; the briefing is the place
    with system_session() as db:
        assert db.scalars(select(ImportBatch)).first() is not None
    briefing = admin.get(f"/customers/{first}/report").text
    assert "Add a sales note" in briefing
    assert "call mode" not in admin.get("/dashboard").text
