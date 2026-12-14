"""The dashboard's search (D121, D123): a name, website, social profile link or picture shows that
company's details under the search; the questions its research asks; and its report page while
the first research runs."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app.admin import settings as tenant_settings
from app.auth.service import AuthContext
from app.chat import find as finder
from app.chat import screenshot as shots
from app.chat.lookup import Details, Match
from app.chat.thread import start_if_needed
from app.config import get_settings
from app.models import Customer
from app.pii.crypto import PiiCipher
from app.research.queue import requeue_after_profile
from app.research.review import ReviewError, resolve_website_review
from app.social.review import decide_many
from app.web import company as company_page
from app.web.deps import Auth, Cipher, Csrf, Db, client_ip, render, with_done
from app.web.routes_customers import render_dashboard

router = APIRouter()


Back = Annotated[Literal["dashboard", "report"], Form()]


def _shown(customer: Customer, back: str = "dashboard") -> Response:
    """The company on the dashboard, or on its report page when the question was asked there."""
    if back == "report":
        return RedirectResponse(f"/customers/{customer.id}/report", status_code=303)
    return RedirectResponse(f"/dashboard?company={customer.id}#company", status_code=303)


def _ask(
    request: Request, ctx: AuthContext, cipher: PiiCipher, query: finder.Query,
    found: finder.Found, others: list[finder.Query],
) -> Response:  # fmt: skip
    """Which company? The matches, the other companies in the picture, or none of these."""

    def sealed(q: finder.Query) -> str:
        return finder.seal(cipher, q, tenant_id=ctx.tenant_id, user_id=ctx.user_id)

    return render(
        request, "find_choose.html", ctx, asked=finder.label(query), token=sealed(query),
        matches=found.matches, can_add=found.can_add, from_image=query.from_image,
        others=[(finder.label(q), sealed(q)) for q in others],
    )  # fmt: skip


def _search(
    request: Request, db: Db, ctx: AuthContext, cipher: PiiCipher, query: finder.Query,
    others: list[finder.Query] | None = None,
) -> Response:  # fmt: skip
    found = finder.find(db, cipher, query)
    ip = client_ip(request)
    if others:  # several companies in one picture: the person says which
        if found.customer is not None:
            sure = Match(found.customer, 100, ["In your companies"])
            found = finder.Found(matches=(sure,))
        db.commit()
        return _ask(request, ctx, cipher, query, found, others)
    if found.customer is not None:
        customer = finder.open_existing(db, query, found.customer, user_id=ctx.user_id, ip=ip)
    elif found.matches or not query.sure:
        db.commit()
        return _ask(request, ctx, cipher, query, found, [])
    else:
        customer = finder.add_new(
            db, cipher, query, tenant_id=ctx.tenant_id, user_id=ctx.user_id, ip=ip
        )
    db.commit()
    return _shown(customer)


def _read_image(
    db: Db, ctx: AuthContext, data: bytes, typed: finder.Query | None
) -> tuple[finder.Query, list[finder.Query]]:
    """What the picture shows: the company it is mostly about, and any others in it. Read in
    memory and dropped, never stored (D111)."""
    if not tenant_settings.for_tenant(db, ctx.tenant_id).llm_enabled:
        raise shots.ScreenshotError(
            "Reading images needs the language model, which is switched off in Settings."
        )
    settings = get_settings()
    reading = shots.read(
        db, shots.router_for(settings), settings, tenant_id=ctx.tenant_id,
        image=shots.prepare(data), typed=typed.details if typed else Details(),
    )  # fmt: skip
    others = [
        finder.Query(
            Details(company=b["company"], website=b["website"], country=b["country"]),
            from_image=True,
        )
        for b in reading.also
    ]
    return finder.from_reading(reading, typed), others


@router.post("/find", dependencies=[Csrf])
def find_company(
    request: Request,
    db: Db,
    ctx: Auth,
    cipher: Cipher,
    q: Annotated[str, Form(max_length=500)] = "",
    image: Annotated[UploadFile | None, File()] = None,
) -> Response:
    others: list[finder.Query] = []
    try:
        if image is not None and (image.filename or image.size):
            typed = finder.read_query(q) if q.strip() else None
            data = image.file.read(shots.MAX_BYTES + 1)
            query, others = _read_image(db, ctx, data, typed)
            others = [] if typed else others  # what was typed says which company
        else:
            query = finder.read_query(q)
        return _search(request, db, ctx, cipher, query, others)
    except (finder.FindError, shots.ScreenshotError) as exc:
        db.rollback()
        return render_dashboard(request, db, ctx, error=str(exc), q=q, status=400)


@router.get("/find")
def find_reopened() -> Response:
    """A search that shows a message leaves the browser on /find: a refresh, a bookmark or a
    sign-in that returns there opens the dashboard, where the search is."""
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/find/choose", dependencies=[Csrf])
def choose_company(
    request: Request,
    db: Db,
    ctx: Auth,
    cipher: Cipher,
    token: Annotated[str, Form(max_length=8000)],
    choice: Annotated[str, Form(max_length=40)],
) -> Response:
    """The answer to "Which company?": one on file, "new", or "search" for another company in
    the same picture."""
    ip = client_ip(request)
    try:
        query = finder.unseal(cipher, token, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
        if choice == "search":
            return _search(request, db, ctx, cipher, query)
        if choice == "new":
            customer = finder.add_new(
                db, cipher, query, tenant_id=ctx.tenant_id, user_id=ctx.user_id, ip=ip
            )
        else:
            customer = finder.open_existing(
                db, query, _choice(db, choice), user_id=ctx.user_id, ip=ip
            )
    except finder.FindError as exc:
        db.rollback()
        return render_dashboard(request, db, ctx, error=str(exc), status=400)
    db.commit()
    return _shown(customer)


def _choice(db: Db, choice: str) -> Customer:
    try:
        customer = db.get(Customer, uuid.UUID(choice))
    except ValueError:
        customer = None
    if customer is None or customer.status == "merged":
        raise finder.FindError("That company is no longer on file. Search again.")
    return customer


# --- what a company's research asks, on the dashboard and on its report page ---------------------


def _customer(db: Db, customer_id: uuid.UUID) -> Customer:
    customer = company_page.find_customer(db, customer_id)
    if customer is None:
        raise HTTPException(status_code=404)
    return customer


@router.get("/customers/{customer_id}/progress")
def progress_json(db: Db, ctx: Auth, customer_id: uuid.UUID) -> JSONResponse:
    return JSONResponse(
        company_page.research_state(db, _customer(db, customer_id)),
        headers={"Cache-Control": "no-store"},
    )


def progress_page(
    request: Request, db: Db, ctx: AuthContext, customer: Customer, error: str | None = None
) -> Response:
    """Who they are and how their research is going; the page becomes the report by itself."""
    response = render(
        request, "report_progress.html", ctx, c=customer, error=error,
        p=company_page.research_state(db, customer), known_as=company_page.company_name(customer),
    )  # fmt: skip
    if error:
        response.status_code = 400
    return response


@router.post("/customers/{customer_id}/confirm-website", dependencies=[Csrf])
def confirm_website(
    request: Request,
    db: Db,
    ctx: Auth,
    customer_id: uuid.UUID,
    action: Annotated[Literal["confirm", "reject", "set_url"], Form()],
    url: Annotated[str, Form(max_length=2048)] = "",
    back: Back = "report",
) -> Response:
    """The website question of a first research, answered on the page by whoever is looking at
    it, as in Ask Culet (D91). Only while it is being asked: later it is Review's, for
    sales admins."""
    customer = _customer(db, customer_id)
    if finder.progress(db, customer)["state"] != "review":
        return _shown(customer, back)  # answered meanwhile
    try:
        resolve_website_review(
            db, customer=customer, action=action, url=url or None, user_id=ctx.user_id,
            ip=client_ip(request),
        )  # fmt: skip
    except ReviewError as exc:
        db.rollback()
        customer = _customer(db, customer_id)
        if back == "report":
            return progress_page(request, db, ctx, customer, error=str(exc))
        return render_dashboard(
            request, db, ctx, customer=customer, company_error=str(exc), status=400
        )
    db.commit()
    return _shown(customer, back)


@router.post("/customers/{customer_id}/start-research", dependencies=[Csrf])
def start_research(
    request: Request, db: Db, ctx: Auth, customer_id: uuid.UUID, back: Back = "report"
) -> Response:
    """Research a company that has no report: never researched, or its research stopped."""
    customer = _customer(db, customer_id)
    if not start_if_needed(db, customer, user_id=ctx.user_id, ip=client_ip(request)):
        db.rollback()
        page = f"/customers/{customer_id}/report"
        if back == "dashboard":
            page = f"/dashboard?company={customer_id}"
        return RedirectResponse(with_done(page, "research_not_started"), status_code=303)
    db.commit()
    return _shown(customer, back)


async def _choices(request: Request) -> dict[str, str]:
    """The page's accept or remove for each profile: fields named profile_<id>."""
    form = await request.form()
    return {
        key.removeprefix("profile_"): value
        for key, value in form.items()
        if key.startswith("profile_") and isinstance(value, str)
    }


@router.post("/customers/{customer_id}/decide-profiles", dependencies=[Csrf])
def decide_profiles(
    request: Request,
    db: Db,
    ctx: Auth,
    customer_id: uuid.UUID,
    choices: Annotated[dict[str, str], Depends(_choices)],
    back: Back = "dashboard",
) -> Response:
    """Which social pages are this company's (D123): any role, and only pages still undecided.
    An accepted page is read and the details written again; one set of choices, one pass."""
    customer = _customer(db, customer_id)
    changed = decide_many(
        db, customer=customer, choices=choices, user_id=ctx.user_id, ip=client_ip(request)
    )
    if changed:
        requeue_after_profile(db, customer=customer, user_id=ctx.user_id, ip=client_ip(request))
    db.commit()
    page = f"/customers/{customer_id}/report#social"
    if back == "dashboard":
        page = f"/dashboard?company={customer_id}#company"
    return RedirectResponse(with_done(page, "profiles_decided"), status_code=303)
