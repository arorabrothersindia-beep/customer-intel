"""Review for sales reps (D131): the websites and social pages of the companies they searched for
themselves, and nothing else; a sales admin reviews every company."""

import datetime as dt
import re
import uuid

import pytest
from sqlalchemy import select

from app import audit
from app.db.session import system_session
from app.models import Customer, SocialAccount
from tests.factories import Seed, add_customer, add_user, seed_tenant
from tests.test_spec_reshape import signed_in

pytestmark = pytest.mark.usefixtures("db_clean")


def unsure(seed: Seed, name: str) -> uuid.UUID:
    """A company whose website and Instagram page wait for a person."""
    customer_id = add_customer(seed, name)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.website_status, customer.resolved_website = "review", f"https://{name}.test"
        customer.website_confidence = 0.6
        db.add(SocialAccount(tenant_id=seed.tenant_id, customer_id=customer_id,
                             platform="instagram", handle=name, url=f"https://instagram.com/{name}",
                             match_score=0.5, status="review", discovered_via="body",
                             account_type="business",
                             collected_at=dt.datetime.now(dt.UTC)))  # fmt: skip
        db.commit()
    return customer_id


def searched(seed: Seed, user_email: str, customer_id: uuid.UUID, action: str) -> None:
    from app.models import User

    with system_session() as db:
        user = db.scalars(select(User).where(User.email == user_email)).one()
        audit.record(db, tenant_id=seed.tenant_id, user_id=user.id, action=action,
                     target=str(customer_id), ip=None)  # fmt: skip
        db.commit()


@pytest.fixture
def world() -> tuple[Seed, dict[str, uuid.UUID]]:
    seed = seed_tenant("LGD", "admin@lgd.test")
    add_user(seed, "rep@lgd.test", "rep")
    add_user(seed, "other@lgd.test", "rep")
    ids = {n: unsure(seed, n) for n in ("alphaco", "betaco", "gammaco", "deltaco")}
    searched(seed, "rep@lgd.test", ids["alphaco"], "company.lookup")
    searched(seed, "rep@lgd.test", ids["betaco"], "customer.added")
    searched(seed, "other@lgd.test", ids["gammaco"], "company.lookup")
    searched(seed, "rep@lgd.test", ids["gammaco"], "research.fetch_latest")  # not a search
    return seed, ids


def test_a_rep_sees_only_the_companies_they_searched(
    world: tuple[Seed, dict[str, uuid.UUID]],
) -> None:
    rep = signed_in("rep@lgd.test")
    for page in ("/review/websites", "/review/profiles"):
        text = rep.get(page).text
        for name in ("alphaco", "betaco"):
            assert name in text, page
        for name in ("gammaco", "deltaco"):
            assert name not in text, page
    shell = rep.get("/dashboard").text
    assert 'href="/review/websites"' in shell  # in the sidebar for every role
    assert re.search(r'class="navcount"[^>]*>4<', shell)  # 2 websites and 2 pages, theirs only
    admin = signed_in("admin@lgd.test").get("/review/websites").text
    assert all(n in admin for n in ("alphaco", "betaco", "gammaco", "deltaco"))


def test_a_rep_can_decide_their_own_and_not_another_reps(
    world: tuple[Seed, dict[str, uuid.UUID]],
) -> None:
    _, ids = world
    rep = signed_in("rep@lgd.test")
    token = re.search(r'name="csrf_token" value="([^"]+)"', rep.get("/review/websites").text)
    assert token is not None
    form = {"csrf_token": token.group(1), "action": "confirm"}
    assert rep.post(f"/review/websites/{ids['alphaco']}", data=form).status_code == 303
    assert rep.post(f"/review/websites/{ids['gammaco']}", data=form).status_code == 404
    with system_session() as db:
        statuses = {c.company_name: c.website_status for c in db.scalars(select(Customer))}
        pages = {a.handle: a.id for a in db.scalars(select(SocialAccount))}
    assert statuses["alphaco"] == "confirmed"
    assert statuses["gammaco"] == "review"
    profile = {"csrf_token": token.group(1), "action": "reject"}
    assert rep.post(f"/review/profiles/{pages['betaco']}", data=profile).status_code == 303
    assert rep.post(f"/review/profiles/{pages['deltaco']}", data=profile).status_code == 404


def test_the_bell_lists_only_their_own(world: tuple[Seed, dict[str, uuid.UUID]]) -> None:
    text = signed_in("rep@lgd.test").get("/notifications").text
    assert "alphaco" in text
    assert "gammaco" not in text
    assert "2 social profiles to check" in text
