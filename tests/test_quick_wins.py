"""D104, the audit's quick wins: one name per thing, chat lookups are not the latest list, a
visible focus ring on fields, and single-key shortcuts that can be turned off."""

import re
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db.session import system_session
from app.models import ImportBatch
from app.web.call_queue import latest_list_progress
from tests.factories import add_user, seed_tenant
from tests.test_calls import briefed, signed_in
from tests.test_research_queue import make_batch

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


def test_single_key_shortcuts_can_be_turned_off_and_save_needs_an_outcome() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    (customer,) = briefed(seed, 1)
    page = signed_in("rep@a.test").get(f"/customers/{customer}/brief").text
    assert "data-keys-toggle" in page
    assert "Turn off keyboard shortcuts" in page
    js = (STATIC / "app.js").read_text("utf-8")
    assert js.count("keysOff() ||") == 2  # the call screen and Review both check the switch
    assert 'input[name="outcome"]:checked' in js  # S saves only once an outcome is picked


def test_chat_lookups_are_never_the_latest_list() -> None:
    seed = seed_tenant("A", "a@a.test")
    upload = make_batch(seed, 2)
    chat = make_batch(seed, 1)  # newer, as an Ask Culet lookup would be
    with system_session() as db:
        batch = db.get(ImportBatch, chat)
        assert batch is not None
        batch.is_chat = True
        batch.file_name = "Chat lookups"
        db.commit()
        latest = latest_list_progress(db)
        assert latest is not None
        assert latest.batch.id == upload
    lists = signed_in("a@a.test").get("/batches").text
    assert lists.index("Chat lookups") > lists.index(f"/batches/{upload}")  # uploads first
    assert "added from Ask Culet" in lists


def test_one_name_per_thing() -> None:
    seed = seed_tenant("A", "a@a.test")
    first, *_ = briefed(seed, 2)
    admin = signed_in("a@a.test")
    customers = admin.get("/customers").text
    assert "View briefing" in customers
    assert "View report" not in customers
    assert "Call brief" not in customers
    assert ">Start call" in customers or "Start call<" in customers
    with system_session() as db:
        assert db.scalars(select(ImportBatch)).first() is not None
    brief = admin.get(f"/customers/{first}/brief").text
    assert "Call screen" in brief
    assert "call mode" not in admin.get("/dashboard").text
