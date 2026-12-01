"""Ask Culet pages (D91): chat about a company and its pitch. A chat starts from the company's
report; searching for one is on the dashboard (D121).

Every signed-in role may use it; the monthly budget and the caps limit what it spends. Each
conversation is private to the person who started it. Forms post normally and redirect, so
the page works without JavaScript; assistant.js posts the same forms in the background and
polls /updates for new messages.
"""

import re
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import select

from app.admin import settings as tenant_settings
from app.chat import screenshot as shots
from app.chat import thread as chat
from app.chat.lookup import Details, read_details, read_email
from app.chat.thread import PHONE_DIGITS
from app.config import get_settings
from app.models import ChatMessage, ChatThread, Customer
from app.ops.health import live_workers
from app.web.deps import Auth, Cipher, Csrf, Db, client_ip, render, templates
from app.web.routes_customers import render_dashboard

router = APIRouter(prefix="/assistant")
RECENT = 12


def _thread(db: Db, ctx: Any, thread_id: uuid.UUID) -> ChatThread:
    thread = db.get(ChatThread, thread_id)
    if thread is None or thread.user_id != ctx.user_id:
        raise HTTPException(status_code=404)  # private to whoever started it
    return thread


def _recent(db: Db, ctx: Any) -> list[ChatThread]:
    return list(
        db.scalars(
            select(ChatThread)
            .where(ChatThread.user_id == ctx.user_id)
            .order_by(ChatThread.updated_at.desc())
            .limit(RECENT)
        )
    )


def _page(request: Request, db: Db, ctx: Any, thread: ChatThread | None, *,
          error: str | None = None, status: int = 200) -> Response:  # fmt: skip
    if thread is None:
        raise HTTPException(status_code=404)
    live = chat.sync(db, thread)
    db.commit()
    response = render(
        request, "assistant.html", ctx, thread=thread, recent=_recent(db, ctx),
        messages=chat.messages(db, thread), live=live, error=error,
        worker_down=live.waiting and not _worker_up(db),
    )  # fmt: skip
    response.status_code = status
    return response


def _wants_json(request: Request) -> bool:
    return request.headers.get("x-requested-with") == "fetch"


def _done(request: Request, db: Db, ctx: Any, thread: ChatThread, after: str = "") -> Response:
    """After a post: JSON updates for the script, a redirect for a plain form."""
    db.commit()
    if _wants_json(request):
        return _updates(request, db, ctx, thread, after, redraw=True)
    return RedirectResponse(f"/assistant/{thread.id}#end", status_code=303)


def _failed(request: Request, db: Db, ctx: Any, thread: ChatThread, message: str) -> Response:
    db.rollback()
    if _wants_json(request):
        return JSONResponse({"error": message}, status_code=400)
    return _page(request, db, ctx, db.get(ChatThread, thread.id), error=message, status=400)


def _updates(
    request: Request, db: Db, ctx: Any, thread: ChatThread, after: str, *, redraw: bool = False
) -> Response:
    """New messages since `after`. With `redraw` (after a post, which may have changed the
    state) the cards whose buttons depend on the state come again too."""
    try:
        anchor = uuid.UUID(after) if after else None
    except ValueError:
        anchor = None
    live = chat.sync(db, thread)
    db.commit()
    new = chat.messages(db, thread, anchor)
    waiting = live.waiting or any(m.status in ("pending", "working") for m in new)
    part = templates.env.get_template("_chat_message.html")
    return JSONResponse(
        {
            "messages": [
                {"id": str(m.id), "html": part.render(m=m, thread=thread, auth=ctx)} for m in new
            ],
            "state": thread.state,
            "stage": live.stage,
            "waiting": waiting,
            # Nothing moves without the research worker: say so instead of waiting forever.
            "worker_down": waiting and not _worker_up(db),
            # Cards already shown that must be drawn again: answers written since, and cards
            # whose buttons depend on the state (matches, progress, the website question)
            # when the state changed since the page last asked.
            "refresh": [
                {"id": str(m.id), "html": part.render(m=m, thread=thread, auth=ctx)}
                for m in _settled_since(db, thread, request)
                + _stateful(db, thread, request, {m.id for m in new}, force=redraw)
            ],
        }
    )


STATEFUL = ("matches", "progress", "website_confirm", "error")


def _stateful(
    db: Db, thread: ChatThread, request: Request, skip: set[uuid.UUID], *, force: bool = False
) -> list[ChatMessage]:
    if not force and request.query_params.get("state", thread.state) == thread.state:
        return []
    return [
        m
        for m in db.scalars(
            select(ChatMessage).where(
                ChatMessage.thread_id == thread.id, ChatMessage.kind.in_(STATEFUL)
            )
        )
        if m.id not in skip
    ]


def _settled_since(db: Db, thread: ChatThread, request: Request) -> list[ChatMessage]:
    """Answers the page still shows as pending that the worker has now written."""
    ids = [i for i in request.query_params.get("pending", "").split(",") if i]
    wanted: list[uuid.UUID] = []
    for i in ids[:10]:
        try:
            wanted.append(uuid.UUID(i))
        except ValueError:
            continue
    if not wanted:
        return []
    return list(
        db.scalars(
            select(ChatMessage).where(
                ChatMessage.thread_id == thread.id,
                ChatMessage.id.in_(wanted),
                ChatMessage.status.in_(("done", "failed")),
            )
        )
    )


def _worker_up(db: Db) -> bool:
    return bool(live_workers(db, get_settings()))


@router.post("/{thread_id}/feedback", dependencies=[Csrf])
def feedback(
    request: Request, db: Db, ctx: Auth, thread_id: uuid.UUID,
    message: Annotated[str, Form(max_length=40)], verdict: Annotated[str, Form(max_length=10)],
) -> Response:  # fmt: skip
    thread = _thread(db, ctx, thread_id)
    try:
        rated = chat.rate(db, thread, uuid.UUID(message), verdict)
    except (chat.ChatError, ValueError) as exc:
        return _failed(request, db, ctx, thread, str(exc) or "That answer is no longer here.")
    db.commit()
    if _wants_json(request):
        part = templates.env.get_template("_chat_message.html")
        return JSONResponse({"messages": [], "refresh": [
            {"id": str(rated.id), "html": part.render(m=rated, thread=thread, auth=ctx)}
        ], "state": thread.state, "waiting": False})  # fmt: skip
    return RedirectResponse(f"/assistant/{thread.id}#m-{rated.id}", status_code=303)


@router.get("")
def assistant_page(ctx: Auth) -> Response:
    """Searching for a company moved to the dashboard (D121); old links land there."""
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/lookup", dependencies=[Csrf])
def lookup(
    request: Request,
    db: Db,
    ctx: Auth,
    cipher: Cipher,
    company: Annotated[str, Form(max_length=300)] = "",
    phone: Annotated[str, Form(max_length=40)] = "",
    website: Annotated[str, Form(max_length=2048)] = "",
    email: Annotated[str, Form(max_length=320)] = "",
    country: Annotated[str, Form(max_length=60)] = "",
    address: Annotated[str, Form(max_length=500)] = "",
    image: Annotated[UploadFile | None, File()] = None,
) -> Response:
    details = Details(
        company=company.strip() or None, phone=phone.strip() or None,
        website=website.strip() or None, email=email.strip() or None,
        country=country.strip() or None, address=address.strip() or None,
    )  # fmt: skip
    # The dashboard's search comes back with the name or website if something is wrong, never
    # with a contact detail.
    keep = company.strip() or website.strip()
    if read_email(keep)[0] or len(re.sub(r"\D", "", keep)) >= PHONE_DIGITS:
        keep = ""
    problems = read_details(details)
    if problems.items:
        return render_dashboard(
            request, db, ctx, error=" ".join(problems.items), q=keep, status=400
        )
    screenshot: dict[str, Any] | None = None
    if image is not None and (image.filename or image.size):
        # Image search (D111): read in memory, never stored; typed details take precedence.
        data = image.file.read(shots.MAX_BYTES + 1)
        try:
            if not tenant_settings.for_tenant(db, ctx.tenant_id).llm_enabled:
                raise shots.ScreenshotError("Reading screenshots needs the language model, which "
                                            "is switched off in Settings.")  # fmt: skip
            settings = get_settings()
            reading = shots.read(db, shots.router_for(settings), settings,
                                 tenant_id=ctx.tenant_id, image=shots.prepare(data),
                                 typed=details)  # fmt: skip
        except shots.ScreenshotError as exc:
            return render_dashboard(request, db, ctx, error=str(exc), q=keep, status=400)
        finally:
            del data
        details = reading.details
        screenshot = shots.card(reading)
    try:
        thread = chat.start(db, cipher, tenant_id=ctx.tenant_id, user_id=ctx.user_id,
                            details=details, ip=client_ip(request),
                            screenshot=screenshot)  # fmt: skip
    except chat.ChatError as exc:
        db.rollback()
        return render_dashboard(request, db, ctx, error=str(exc), q=keep, status=400)
    db.commit()
    return RedirectResponse(f"/assistant/{thread.id}#end", status_code=303)


@router.post("/customer/{customer_id}", dependencies=[Csrf])
def about_customer(request: Request, db: Db, ctx: Auth, customer_id: uuid.UUID) -> Response:
    """ "Ask about this customer" from a briefing: a chat that starts with them chosen."""
    customer = db.get(Customer, customer_id)
    if customer is None or customer.status == "merged":
        raise HTTPException(status_code=404)
    thread = ChatThread(
        id=uuid.uuid4(), tenant_id=ctx.tenant_id, user_id=ctx.user_id,
        title=(customer.company_name or "Customer")[:200], state="matching",
    )  # fmt: skip
    db.add(thread)
    db.flush()
    chat.pick_existing(db, thread, customer, user_id=ctx.user_id, ip=client_ip(request))
    db.commit()
    return RedirectResponse(f"/assistant/{thread.id}#end", status_code=303)


@router.get("/{thread_id}")
def thread_page(request: Request, db: Db, ctx: Auth, thread_id: uuid.UUID) -> Response:
    return _page(request, db, ctx, _thread(db, ctx, thread_id))


@router.get("/{thread_id}/updates")
def updates(
    request: Request, db: Db, ctx: Auth, thread_id: uuid.UUID,
    after: Annotated[str, Query(max_length=40)] = "",
) -> Response:  # fmt: skip
    return _updates(request, db, ctx, _thread(db, ctx, thread_id), after)


@router.post("/{thread_id}/pick", dependencies=[Csrf])
def pick(
    request: Request, db: Db, ctx: Auth, cipher: Cipher, thread_id: uuid.UUID,
    choice: Annotated[str, Form(max_length=40)], after: Annotated[str, Form(max_length=40)] = "",
) -> Response:  # fmt: skip
    thread = _thread(db, ctx, thread_id)
    try:
        chat.pick(db, cipher, thread, choice, user_id=ctx.user_id, ip=client_ip(request))
    except chat.ChatError as exc:
        return _failed(request, db, ctx, thread, str(exc))
    return _done(request, db, ctx, thread, after)


@router.post("/{thread_id}/website", dependencies=[Csrf])
def website(
    request: Request, db: Db, ctx: Auth, thread_id: uuid.UUID,
    action: Annotated[str, Form(max_length=10)], url: Annotated[str, Form(max_length=2048)] = "",
    after: Annotated[str, Form(max_length=40)] = "",
) -> Response:  # fmt: skip
    thread = _thread(db, ctx, thread_id)
    try:
        chat.answer_website(db, thread, action=action, url=url or None, user_id=ctx.user_id,
                            ip=client_ip(request))  # fmt: skip
    except chat.ChatError as exc:
        return _failed(request, db, ctx, thread, str(exc))
    return _done(request, db, ctx, thread, after)


@router.post("/{thread_id}/retry", dependencies=[Csrf])
def retry(
    request: Request, db: Db, ctx: Auth, thread_id: uuid.UUID,
    after: Annotated[str, Form(max_length=40)] = "",
) -> Response:  # fmt: skip
    thread = _thread(db, ctx, thread_id)
    try:
        chat.retry(db, thread, user_id=ctx.user_id, ip=client_ip(request))
    except chat.ChatError as exc:
        return _failed(request, db, ctx, thread, str(exc))
    return _done(request, db, ctx, thread, after)


@router.post("/{thread_id}/ask", dependencies=[Csrf])
def ask(
    request: Request, db: Db, ctx: Auth, thread_id: uuid.UUID,
    question: Annotated[str, Form(max_length=2000)],
    after: Annotated[str, Form(max_length=40)] = "",
) -> Response:  # fmt: skip
    thread = _thread(db, ctx, thread_id)
    try:
        chat.ask(db, thread, question)
    except chat.ChatError as exc:
        return _failed(request, db, ctx, thread, str(exc))
    return _done(request, db, ctx, thread, after)
