import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app.auth.passwords import WeakPasswordError
from app.auth.service import AuthContext, UserExistsError, create_user, set_active
from app.models import Role, User
from app.web.deps import Csrf, Db, client_ip, render, require_role

router = APIRouter(prefix="/admin")
Admin = Annotated[AuthContext, Depends(require_role("admin"))]


def _users_page(request: Request, db: Db, ctx: AuthContext, error: str | None) -> Response:
    users = db.scalars(select(User).order_by(User.email)).all()
    response = render(request, "users.html", ctx, users=users, error=error)
    if error:
        response.status_code = 400
    return response


@router.get("/users")
def users_page(request: Request, db: Db, ctx: Admin) -> Response:
    return _users_page(request, db, ctx, None)


@router.post("/users", dependencies=[Csrf])
def add_user(
    request: Request,
    db: Db,
    ctx: Admin,
    email: Annotated[str, Form(max_length=320)],
    role: Annotated[Role, Form()],
    password: Annotated[str, Form(max_length=1024)],
) -> Response:
    try:
        create_user(
            db,
            tenant_id=ctx.tenant_id,
            email=email,
            password=password,
            role=role,
            created_by=ctx.user_id,
            ip=client_ip(request),
        )
    except (UserExistsError, WeakPasswordError) as exc:
        db.rollback()
        return _users_page(request, db, ctx, str(exc))
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/active", dependencies=[Csrf])
def toggle_user(
    request: Request,
    db: Db,
    ctx: Admin,
    user_id: uuid.UUID,
    active: Annotated[bool, Form()],
) -> Response:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    if user.id == ctx.user_id and not active:
        return _users_page(request, db, ctx, "You cannot deactivate your own account.")
    set_active(db, user=user, active=active, changed_by=ctx.user_id, ip=client_ip(request))
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)
