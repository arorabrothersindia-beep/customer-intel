"""The dashboard's search (D121): a name, website, social link or picture opens the company's
report page, asking first when it is not sure which company was meant."""

import datetime as dt
import re
import uuid
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.chat import find as finder
from app.chat import screenshot as shots
from app.chat.lookup import Details
from app.config import get_settings
from app.crawl.extract import PageFacts
from app.db.session import system_session, tenant_session
from app.models import (
    AuditLog,
    ChatThread,
    Customer,
    Report,
    ResearchRun,
    RunStatus,
    SocialAccount,
)
from app.pii.crypto import PiiCipher
from app.research import pipeline, social_first
from app.research.pipeline import StepContext, StepResult
from app.research.website import WebsiteResult
from tests.factories import Seed, add_user, seed_tenant
from tests.test_assistant import EMAIL, PHONE
from tests.test_calls import _csrf, briefed, signed_in  # pyright: ignore[reportPrivateUsage]
from tests.test_reports_e2e import seed_customer_with_claims
from tests.test_screenshot import (
    Reader,
    _business,  # pyright: ignore[reportPrivateUsage]
    _out,  # pyright: ignore[reportPrivateUsage]
    _png,  # pyright: ignore[reportPrivateUsage]
    _router,  # pyright: ignore[reportPrivateUsage]
)

pytestmark = pytest.mark.usefixtures("db_clean")


def find(client: TestClient, q: str = "", image: bytes | None = None) -> Any:  # a Response
    data = {"csrf_token": _csrf(client, "/dashboard"), "q": q}
    files = {"image": ("card.png", image, "image/png")} if image is not None else None
    return client.post("/find", data=data, files=files)


def choose(client: TestClient, page: str, choice: str, which: int = 0) -> Any:
    token = re.findall(r'name="token" value="([^"]+)"', page)[which]
    form = {"csrf_token": _csrf(client, "/dashboard"), "token": token, "choice": choice}
    return client.post("/find/choose", data=form)


def report_of(response: Any) -> uuid.UUID:
    assert response.status_code == 303, response.text[:600]
    match = re.fullmatch(r"/customers/([0-9a-f-]{36})/report", response.headers["location"])
    assert match
    return uuid.UUID(match.group(1))


def customers() -> list[Customer]:
    with system_session() as db:
        return list(db.scalars(select(Customer).order_by(Customer.created_at)))


def run_of(customer_id: uuid.UUID) -> ResearchRun:
    with system_session() as db:
        return db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()


def add_account(seed: Seed, customer_id: uuid.UUID, handle: str, status: Any = "accepted") -> None:
    with system_session() as db:
        db.add(SocialAccount(tenant_id=seed.tenant_id, customer_id=customer_id,
                             platform="instagram", handle=handle, status=status, match_score=1.0,
                             url=f"https://www.instagram.com/{handle}/",
                             discovered_via="placement"))  # fmt: skip
        db.commit()


# --- what was typed ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "company", "website", "profile"),
    [
        ("Avi & Co", "Avi & Co", None, None),
        ("Harry Winston, Inc.", "Harry Winston, Inc.", None, None),
        ("aviandco.com", None, "aviandco.com", None),
        ("https://www.aviandco.com/about", None, "https://www.aviandco.com/about", None),
        ("instagram.com/aviandco", None, None, ("instagram", "aviandco")),
        ("https://www.instagram.com/aviandco/?igsh=abc", None, None, ("instagram", "aviandco")),
        ("https://www.youtube.com/@aviandco", None, None, ("youtube", "@aviandco")),
        ("https://www.tiktok.com/@avi.co", None, None, ("tiktok", "@avi.co")),
        ("linkedin.com/company/avi-co", None, None, ("linkedin", "company/avi-co")),
        ("https://www.facebook.com/aviandco", None, None, ("facebook", "aviandco")),
        ("Avi & Co, aviandco.com, instagram.com/aviandco", "Avi & Co", "aviandco.com",
         ("instagram", "aviandco")),
        ("@aviandco", "aviandco", None, None),
    ],
)  # fmt: skip
def test_a_typed_line_is_read_as_a_name_a_website_or_a_profile(
    text: str, company: str | None, website: str | None, profile: tuple[str, str] | None
) -> None:
    q = finder.read_query(text)
    assert (q.details.company, q.details.website) == (company, website)
    found = (q.profile.platform, q.profile.handle) if q.profile else None
    assert found == profile


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("", "Type a company name"),
        ("   ", "Type a company name"),
        ("https://www.instagram.com/p/Cxyz123/", "to a company's profile"),
        ("https://www.linkedin.com/in/some-person", "a person's profile"),
        ("https://www.yelp.com/biz/avi-and-co", "directory or marketplace"),
        ("https://youtu.be/abc123", "to a company's profile"),
    ],
)
def test_what_cannot_be_searched_says_what_to_do_instead(text: str, says: str) -> None:
    with pytest.raises(finder.FindError, match=says):
        finder.read_query(text)


# --- companies on file ------------------------------------------------------------------------


@pytest.mark.parametrize("q", ["Acme Jewels", "ACME JEWELS LLC", "acme-jewels.test",
                               "https://www.acme-jewels.test/rings"])  # fmt: skip
def test_a_name_or_website_goes_straight_to_the_report(cipher: PiiCipher, q: str) -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    customer_id = seed_customer_with_claims(seed, cipher)
    for email in ("a@a.test", "rep@a.test"):
        assert report_of(find(signed_in(email), q)) == customer_id
    assert len(customers()) == 1
    with system_session() as db:
        assert db.scalars(select(ChatThread)).first() is None  # no chat is started
        logs = db.scalars(select(AuditLog).where(AuditLog.action == "company.lookup")).all()
        assert [x.target for x in logs] == [str(customer_id)] * 2
        assert logs[0].details["new"] is False


def test_a_social_link_goes_straight_to_the_company_it_belongs_to(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    add_account(seed, customer_id, "acme.gems")
    admin = signed_in("a@a.test")
    assert report_of(find(admin, "https://www.instagram.com/acme.gems/?igsh=x")) == customer_id
    # Rejected profiles belong to someone else.
    add_account(seed, customer_id, "other.gems", status="rejected")
    assert report_of(find(admin, "instagram.com/other.gems")) != customer_id


def test_a_profile_named_like_a_company_asks_instead_of_guessing(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)  # "Acme Jewels"
    page = find(signed_in("a@a.test"), "instagram.com/acme_jewels")
    assert page.status_code == 200
    assert "Which company?" in page.text
    assert str(customer_id) in page.text
    assert len(customers()) == 1


def test_a_similar_name_asks_and_either_answer_opens_a_report(cipher: PiiCipher) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    admin = signed_in("a@a.test")
    page = find(admin, "Acme")
    assert page.status_code == 200
    assert "Part of the company name" in page.text
    assert len(customers()) == 1  # nothing is added or spent by asking
    assert report_of(choose(admin, page.text, str(customer_id))) == customer_id
    new = report_of(choose(admin, page.text, "new"))
    assert new != customer_id
    assert run_of(new).status == "queued"


def test_the_same_name_with_another_website_is_not_taken_for_the_same_company(
    cipher: PiiCipher,
) -> None:
    seed = seed_tenant("A", "a@a.test")
    seed_customer_with_claims(seed, cipher)
    page = find(signed_in("a@a.test"), "Acme Jewels, acme-of-texas.com")
    assert page.status_code == 200
    assert "Which company?" in page.text


def test_another_workspaces_companies_are_never_found(cipher: PiiCipher) -> None:
    a = seed_tenant("A", "a@a.test")
    b = seed_tenant("B", "b@b.test")
    theirs = seed_customer_with_claims(b, cipher)
    add_account(b, theirs, "acme.gems")
    admin = signed_in("a@a.test")
    for q in ("Acme Jewels", "instagram.com/acme.gems"):
        mine = report_of(find(admin, q))
        assert mine != theirs
        with system_session() as db:
            customer = db.get(Customer, mine)
            assert customer is not None
            assert customer.tenant_id == a.tenant_id
    for path in ("report", "progress"):
        assert admin.get(f"/customers/{theirs}/{path}").status_code == 404
    page = find(admin, "Acme").text
    assert choose(admin, page, str(theirs)).status_code == 400
    form = {"csrf_token": _csrf(admin, "/dashboard"), "action": "confirm"}
    assert admin.post(f"/customers/{theirs}/confirm-website", data=form).status_code == 404
    assert admin.post(f"/customers/{theirs}/start-research", data=form).status_code == 404


# --- companies not on file --------------------------------------------------------------------


def test_a_new_company_is_added_once_researched_and_its_page_opens() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    rep = signed_in("rep@a.test")
    first = report_of(find(rep, "Brand New Gems"))
    assert run_of(first).status == "queued"
    assert report_of(find(rep, "brand new gems")) == first  # found, not added again
    assert len(customers()) == 1
    page = rep.get(f"/customers/{first}/report")
    assert page.status_code == 200
    assert "Waiting to start" in page.text
    assert "The report opens here by itself." in page.text


def test_a_new_company_from_its_website_or_profile() -> None:
    seed = seed_tenant("A", "a@a.test")
    admin = signed_in("a@a.test")
    by_site = report_of(find(admin, "brandnewgems.com"))
    by_profile = report_of(find(admin, "https://www.instagram.com/shiny.gems_nyc/"))
    with tenant_session(seed.tenant_id) as db:
        site, profile = db.get(Customer, by_site), db.get(Customer, by_profile)
        assert site is not None
        assert profile is not None
        assert site.business_domain == "brandnewgems.com"
        assert profile.company_name == "shiny gems nyc"
        assert profile.website_url is None  # a social page is not their website
        account = db.scalars(select(SocialAccount)).one()
        assert (account.handle, account.status) == ("shiny.gems_nyc", "accepted")
        assert account.match_signals["named_from_handle"] is True
    by_page = report_of(find(admin, "https://www.linkedin.com/company/bright-gems/about/"))
    assert next(c for c in customers() if c.id == by_page).company_name == "bright gems"


def test_a_profile_with_only_a_number_needs_a_name() -> None:
    seed_tenant("A", "a@a.test")
    page = find(signed_in("a@a.test"), "https://www.facebook.com/profile.php?id=100012345678")
    assert page.status_code == 400
    assert "I need the company&#39;s name or website" in page.text
    assert customers() == []


def test_a_contact_detail_alone_saves_nothing_and_never_comes_back_on_the_page() -> None:
    seed_tenant("A", "a@a.test")
    page = find(signed_in("a@a.test"), "+1 415 555 0199")
    assert page.status_code == 400
    assert customers() == []


def test_a_bad_link_comes_back_to_the_dashboard_with_what_was_typed() -> None:
    seed_tenant("A", "a@a.test")
    page = find(signed_in("a@a.test"), "https://www.linkedin.com/in/some-person")
    assert page.status_code == 400
    assert "a person&#39;s profile" in page.text
    assert 'value="https://www.linkedin.com/in/some-person"' in page.text
    assert customers() == []


# --- a picture --------------------------------------------------------------------------------


def reads(monkeypatch: pytest.MonkeyPatch, *businesses: dict[str, Any], kind: str = "") -> Reader:
    out = _out(*businesses).model_dump()
    model = Reader({**out, **({"kind": kind} if kind else {})})
    monkeypatch.setattr(shots, "router_for", _router(model))
    return model


def test_a_picture_of_the_name_goes_straight_to_the_report(
    cipher: PiiCipher, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    model = reads(monkeypatch, _business(company_name="Acme Jewels"))
    assert report_of(find(signed_in("a@a.test"), image=_png())) == customer_id
    assert len(model.requests) == 1


def test_a_new_company_in_a_picture_is_researched(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_tenant("A", "a@a.test")
    reads(monkeypatch, _business(company_name="Brand New Gems", website="brandnewgems.com"))
    new = report_of(find(signed_in("a@a.test"), image=_png()))
    assert run_of(new).status == "queued"
    assert customers()[0].business_domain == "brandnewgems.com"


def test_a_profile_picture_adds_that_profile_but_a_badly_read_one_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_tenant("A", "a@a.test")
    admin = signed_in("a@a.test")
    shown = _business(company_name="Brand New Gems", socials=["instagram.com/brandnewgems"])
    reads(monkeypatch, {**shown, "confidence": "low"}, kind="social_profile")
    page = find(admin, image=_png())
    assert page.status_code == 200
    assert "Brand New Gems is not in your companies yet" in page.text
    assert customers() == []  # nothing added or researched on a doubtful reading
    reads(monkeypatch, shown, kind="social_profile")
    report_of(find(admin, image=_png()))
    with system_session() as db:
        assert db.scalars(select(SocialAccount.handle)).all() == ["brandnewgems"]


def test_several_companies_in_one_picture_are_asked_about(
    cipher: PiiCipher, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    reads(monkeypatch, _business(company_name="Acme Jewels", phones=[PHONE], emails=[EMAIL]),
          _business(company_name="Second Gems"))  # fmt: skip
    admin = signed_in("a@a.test")
    page = find(admin, image=_png())
    assert page.status_code == 200
    assert "Also in your image" in page.text
    assert PHONE not in page.text  # carried sealed, never shown
    assert EMAIL not in page.text
    assert report_of(choose(admin, page.text, str(customer_id))) == customer_id
    second = report_of(choose(admin, page.text, "search", which=-1))
    assert second != customer_id
    assert [c.company_name for c in customers()][-1] == "Second Gems"


def test_what_was_typed_decides_over_the_picture(
    cipher: PiiCipher, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = seed_customer_with_claims(seed, cipher)
    reads(monkeypatch, _business(company_name="Misread Name"), _business(company_name="Other"))
    assert report_of(find(signed_in("a@a.test"), "Acme Jewels", _png())) == customer_id


def test_a_file_that_is_not_an_image_comes_back_with_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_tenant("A", "a@a.test")
    model = reads(monkeypatch)
    page = find(signed_in("a@a.test"), image=b"just text")
    assert page.status_code == 400
    assert "couldn&#39;t open that file as an image" in page.text
    assert "Company intelligence" in page.text  # still the dashboard
    assert model.requests == []
    assert customers() == []


def test_a_picture_without_a_company_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_tenant("A", "a@a.test")
    reads(monkeypatch, _business())
    page = find(signed_in("a@a.test"), image=_png())
    assert page.status_code == 400
    assert "couldn&#39;t read a company name" in page.text


# --- "Which company?" is answered only by whoever was asked -----------------------------------


def test_a_search_is_answered_only_by_the_person_who_made_it_and_for_an_hour(
    cipher: PiiCipher, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = seed_tenant("A", "a@a.test")
    other = add_user(seed, "rep@a.test", "rep")
    query = finder.Query(Details(company="Acme", phone=PHONE))
    token = finder.seal(cipher, query, tenant_id=seed.tenant_id, user_id=seed.admin_id)
    back = finder.unseal(cipher, token, tenant_id=seed.tenant_id, user_id=seed.admin_id)
    assert back.details == query.details
    for bad, user in ((token, other), (token[:-8] + "AAAAAAA=", seed.admin_id), ("", other),
                      ("not base64 é", seed.admin_id)):  # fmt: skip
        with pytest.raises(finder.FindError):
            finder.unseal(cipher, bad, tenant_id=seed.tenant_id, user_id=user)
    monkeypatch.setattr(finder, "MAX_AGE", dt.timedelta(seconds=-1))
    with pytest.raises(finder.FindError, match="no longer open"):
        finder.unseal(cipher, token, tenant_id=seed.tenant_id, user_id=seed.admin_id)


def test_searching_needs_a_session_and_a_form_token() -> None:
    seed_tenant("A", "a@a.test")
    admin = signed_in("a@a.test")
    assert admin.post("/find", data={"q": "Acme"}).status_code == 403
    admin.cookies.clear()
    assert admin.post("/find", data={"q": "Acme"}).status_code in (303, 401)


# --- the report page while there is no report -------------------------------------------------


def company(seed: Seed, status: RunStatus | None, step: str | None = None) -> uuid.UUID:
    from tests.test_research_queue import make_batch

    batch_id = make_batch(seed, 1)
    with system_session() as db:
        customer = db.scalars(select(Customer).where(Customer.batch_id == batch_id)).one()
        if status is not None:
            db.add(ResearchRun(tenant_id=seed.tenant_id, customer_id=customer.id,
                               batch_id=batch_id, status=status, step=step))  # fmt: skip
        db.commit()
        return customer.id


@pytest.mark.parametrize(
    ("status", "says", "waits"),
    [
        (None, "Not researched yet", False), ("queued", "Waiting to start", True),
        ("running", "Researching now", True), ("review", "website?", False),
        ("failed", "Research didn&#39;t finish", False),
        ("cancelled", "Research was stopped", False),
        ("partial", "No report could be written", False),
    ],
)  # fmt: skip
def test_every_state_of_a_first_research_has_its_page(
    status: RunStatus | None, says: str, waits: bool
) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = company(seed, status, "crawl")
    admin = signed_in("a@a.test")
    page = admin.get(f"/customers/{customer_id}/report")
    assert page.status_code == 200
    text = page.text.replace("didn't", "didn&#39;t")
    assert says in text
    state = admin.get(f"/customers/{customer_id}/progress").json()
    assert state["waiting"] is waits
    assert state["worker_down"] is waits  # no worker runs in tests: the page says so
    assert f'data-state="{state["state"]}"' in text


def test_the_page_becomes_the_report_when_it_is_written() -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = company(seed, "running", "crawl")
    admin = signed_in("a@a.test")
    state = admin.get(f"/customers/{customer_id}/progress").json()
    assert (state["state"], state["stage"]) == ("running", "Reading their pages")
    with system_session() as db:
        run = db.scalars(select(ResearchRun)).one()
        run.status = "done"
        db.add(Report(tenant_id=seed.tenant_id, run_id=run.id, customer_id=customer_id, version=1,
                      summary_claims=[], pitch={}, dropped={}))  # fmt: skip
        db.commit()
    assert admin.get(f"/customers/{customer_id}/progress").json()["state"] == "ready"
    assert "data-tabs" in admin.get(f"/customers/{customer_id}/report").text
    gone = admin.get(f"/customers/{customer_id}/report?version=9")
    assert gone.status_code == 404  # a version that does not exist is still not found


def test_whoever_searched_answers_the_website_question_but_only_while_it_is_asked() -> None:
    seed = seed_tenant("A", "a@a.test")
    add_user(seed, "rep@a.test", "rep")
    customer_id = company(seed, "review", "website")
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.website_status, customer.resolved_website = "review", "https://co-zero.test"
        db.commit()
    rep = signed_in("rep@a.test")
    url = f"/customers/{customer_id}/confirm-website"
    token = _csrf(rep, f"/customers/{customer_id}/report")
    assert "co-zero.test" in rep.get(f"/customers/{customer_id}/report").text
    bad = rep.post(url, data={"csrf_token": token, "action": "set_url", "url": "not a site"})
    assert bad.status_code == 400
    assert "Enter a valid website address" in bad.text
    assert rep.post(url, data={"csrf_token": token, "action": "confirm"}).status_code == 303
    assert run_of(customer_id).status == "queued"
    # Already answered: a rep cannot change a decision from here.
    rep.post(url, data={"csrf_token": token, "action": "reject"})
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        assert customer.website_status == "confirmed"


def test_stopped_research_starts_again_from_the_page_once() -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = company(seed, "failed", "crawl")
    admin = signed_in("a@a.test")
    form = {"csrf_token": _csrf(admin, f"/customers/{customer_id}/report")}
    for _ in range(2):
        assert admin.post(f"/customers/{customer_id}/start-research", data=form).status_code == 303
    with system_session() as db:
        runs = db.scalars(select(ResearchRun.status).order_by(ResearchRun.created_at)).all()
        assert runs == ["failed", "queued"]


def test_an_opted_out_company_opens_but_is_never_researched() -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = company(seed, None)
    with system_session() as db:
        customer = db.get(Customer, customer_id)
        assert customer is not None
        customer.suppressed = True
        db.commit()
    admin = signed_in("a@a.test")
    assert report_of(find(admin, "Co 0")) == customer_id
    page = admin.get(f"/customers/{customer_id}/report").text
    assert "asked not to be contacted" in page
    assert "/start-research" not in page
    form = {"csrf_token": _csrf(admin, "/dashboard")}
    went = admin.post(f"/customers/{customer_id}/start-research", data=form)
    assert went.headers["location"].endswith("done=research_not_started")
    with system_session() as db:
        assert db.scalars(select(ResearchRun)).first() is None


def test_a_merged_company_has_no_page() -> None:
    seed = seed_tenant("A", "a@a.test")
    [customer_id] = briefed(seed, 1)
    other = company(seed, None)
    with system_session() as db:
        customer = db.get(Customer, other)
        assert customer is not None
        customer.status = "merged"
        db.commit()
    admin = signed_in("a@a.test")
    assert admin.get(f"/customers/{other}/report").status_code == 404
    assert admin.get(f"/customers/{customer_id}/report").status_code == 200


# --- research that starts from a profile ------------------------------------------------------


def _profile_ctx(db: Any, customer_id: uuid.UUID) -> StepContext:
    customer = db.get(Customer, customer_id)
    run = db.scalars(select(ResearchRun).where(ResearchRun.customer_id == customer_id)).one()
    return StepContext(db, run, customer, None, get_settings())  # pyright: ignore[reportArgumentType]


def _collects(**meta: Any) -> Callable[[StepContext], StepResult]:
    def step(ctx: StepContext) -> StepResult:
        for account in ctx.db.scalars(
            select(SocialAccount).where(SocialAccount.customer_id == ctx.customer.id)
        ):
            account.profile_meta = meta
        return StepResult(cost_inr=Decimal("0.50"), gaps=["a gap"])

    return step


@pytest.mark.parametrize(
    ("meta", "name", "website"),
    [
        ({"display_name": "Shiny Gems 💎 | NYC Jeweler", "external_url": "https://shinygems.com"},
         "Shiny Gems", "https://shinygems.com"),
        ({"display_name": "Shiny Gems", "external_url": "https://linktr.ee/shiny"},
         "Shiny Gems", None),
        ({"display_name": "💎💎", "external_url": None}, "shiny gems", None),
        ({}, "shiny gems", None),
    ],
)  # fmt: skip
def test_a_searched_profile_gives_research_its_website_and_name(
    monkeypatch: pytest.MonkeyPatch, meta: dict[str, Any], name: str, website: str | None
) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = report_of(find(signed_in("a@a.test"), "instagram.com/shiny.gems"))
    monkeypatch.setattr("app.research.collect.collect_step", _collects(**meta))
    with tenant_session(seed.tenant_id) as db:
        ctx = _profile_ctx(db, customer_id)
        result = social_first.read_profile_first(ctx)
        assert (result.cost_inr, result.gaps) == (Decimal("0.50"), ["a gap"])
        assert ctx.customer.company_name == name
        assert ctx.customer.website_url == website
        assert ctx.customer.website_status == "unresolved"  # scored like any site, never assumed


def _site(**kw: Any) -> WebsiteResult:
    facts = PageFacts(title=kw.pop("title", None), meta=kw.pop("meta", {}))
    base: dict[str, Any] = {"outcome": "review", "url": "https://aviandco.com", "confidence": 0.6,
                            "source": "supplied", "signals": {"trade": True}}  # fmt: skip
    return WebsiteResult(**{**base, **kw}, facts=facts)


@pytest.mark.parametrize(
    ("site", "name", "outcome"),
    [
        (_site(meta={"og:site_name": "Avi & Co"}), "Avi & Co", "confirmed"),
        (_site(title="Home - Avi & Co | Luxury Watches"), "Avi & Co", "confirmed"),
        (_site(title="Luxury Watches NYC \u2013 Avi & Co."), "Avi & Co.", "confirmed"),
        (_site(title="Home"), "aviandco", "confirmed"),
        (_site(title="Avi & Co", signals={}), "Avi & Co", "review"),  # not clearly the trade
        (_site(title="Avi & Co", signals={"trade": True, "redirected_from": "x.com"}), "Avi & Co",
         "review"),
        (_site(title="Avi & Co", outcome="rejected"), None, "rejected"),  # parked
        (_site(title="Avi & Co", source="search"), None, "review"),
    ],
)  # fmt: skip
def test_a_company_searched_by_website_takes_its_name_from_the_site(
    site: WebsiteResult, name: str | None, outcome: str
) -> None:
    result = replace(site, signals=dict(site.signals))
    customer = Customer(company_name=None)
    social_first.name_from_site(customer, result)
    assert (customer.company_name, result.outcome) == (name, outcome)


def test_a_known_name_is_never_replaced_by_the_sites() -> None:
    customer, result = Customer(company_name="Acme"), _site(title="Someone Else")
    social_first.name_from_site(customer, result)
    assert (customer.company_name, result.outcome) == ("Acme", "review")


def test_other_companies_are_researched_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    seed = seed_tenant("A", "a@a.test")
    customer_id = company(seed, "running", "website")
    add_account(seed, customer_id, "co.zero")  # found by research, not searched for
    monkeypatch.setattr("app.research.collect.collect_step", _collects(display_name="Wrong"))
    with tenant_session(seed.tenant_id) as db:
        ctx = _profile_ctx(db, customer_id)
        assert social_first.read_profile_first(ctx) == StepResult()
        assert ctx.customer.company_name == "Co 0"
    assert pipeline.website_step  # the step that calls it
