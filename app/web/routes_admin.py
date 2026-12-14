import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from app.auth.passwords import WeakPasswordError
from app.auth.service import (
    AuthContext,
    LastAdminError,
    UserExistsError,
    change_role,
    create_user,
    reset_password,
    set_active,
    set_display_name,
)
from app.models import Role, User
from app.reports.profile import ProfileError, format_products, latest_profile, save_profile
from app.web.deps import Csrf, Db, client_ip, render, require_role

router = APIRouter(prefix="/admin")
Admin = Annotated[AuthContext, Depends(require_role("admin"))]


def _users_page(
    request: Request,
    db: Db,
    ctx: AuthContext,
    error: str | None,
    promote: User | None = None,
    fe: tuple[str, str] | None = None,
    add_form: dict[str, str] | None = None,
) -> Response:
    users = db.scalars(select(User).order_by(User.email)).all()
    response = render(
        request, "users.html", ctx, users=users, error=error, promote=promote, fe=fe,
        add_form=add_form,
    )  # fmt: skip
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
    display_name: Annotated[str, Form(max_length=120)] = "",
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
            display_name=display_name,
        )
    except (UserExistsError, WeakPasswordError) as exc:
        db.rollback()
        # The error under its own field; what was typed stays, except the password (D106).
        field = "email" if isinstance(exc, UserExistsError) else "password"
        kept = {"email": email, "display_name": display_name, "role": role}
        return _users_page(request, db, ctx, str(exc), fe=(field, str(exc)), add_form=kept)
    db.commit()
    return RedirectResponse("/admin/users?done=user_added", status_code=303)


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
    return RedirectResponse("/admin/users?done=user_updated", status_code=303)


@router.post("/users/{user_id}/role", dependencies=[Csrf])
def change_user_role(
    request: Request,
    db: Db,
    ctx: Admin,
    user_id: uuid.UUID,
    role: Annotated[Role, Form()],
    confirm: Annotated[str, Form()] = "",
) -> Response:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    if user.id == ctx.user_id:
        return _users_page(request, db, ctx, "Ask another admin to change your own role.")
    if role == "admin" and user.role != "admin" and confirm != "yes":
        # Admin unlocks users, settings, spend and erasure: say so and ask before granting it.
        return _users_page(request, db, ctx, None, promote=user)
    try:
        changed = change_role(
            db, user=user, role=role, changed_by=ctx.user_id, ip=client_ip(request)
        )
    except LastAdminError as exc:
        db.rollback()
        return _users_page(request, db, ctx, str(exc))
    db.commit()
    return RedirectResponse(
        f"/admin/users?done={'role_changed' if changed else 'no_changes'}", status_code=303
    )


@router.post("/users/{user_id}/name", dependencies=[Csrf])
def rename_user(
    request: Request,
    db: Db,
    ctx: Admin,
    user_id: uuid.UUID,
    display_name: Annotated[str, Form(max_length=120)] = "",
) -> Response:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    set_display_name(
        db, user=user, name=display_name, changed_by=ctx.user_id, ip=client_ip(request)
    )
    db.commit()
    return RedirectResponse("/admin/users?done=user_updated", status_code=303)


@router.post("/users/{user_id}/reset-password", dependencies=[Csrf])
def reset_user_password(request: Request, db: Db, ctx: Admin, user_id: uuid.UUID) -> Response:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    if user.id == ctx.user_id:
        return _users_page(request, db, ctx, "Change your own password from your account menu.")
    temporary = reset_password(db, user=user, changed_by=ctx.user_id, ip=client_ip(request))
    db.commit()
    # Rendered, not redirected: the password must never appear in a URL or a later page.
    users = db.scalars(select(User).order_by(User.email)).all()
    return render(
        request, "users.html", ctx, users=users, error=None, reset=(user.email, temporary)
    )


@router.get("/product-profile")
def product_profile_page(request: Request, db: Db, ctx: Admin) -> Response:
    profile = latest_profile(db)
    form = {
        "offering": profile.offering if profile else "",
        "segments": profile.segments if profile else "",
        "proof_points": profile.proof_points if profile else "",
        "products": format_products(profile.products) if profile else "",
    }
    return render(request, "product_profile.html", ctx, profile=profile, form=form, error=None)


@router.post("/product-profile", dependencies=[Csrf])
def save_product_profile(
    request: Request,
    db: Db,
    ctx: Admin,
    # Blank or too long is save_profile's to refuse: the page comes back with what was typed,
    # where a Form limit here would answer with raw JSON.
    offering: Annotated[str, Form()] = "",
    segments: Annotated[str, Form()] = "",
    products: Annotated[str, Form()] = "",
    proof_points: Annotated[str, Form()] = "",
) -> Response:
    try:
        save_profile(
            db,
            tenant_id=ctx.tenant_id,
            offering=offering,
            segments=segments,
            proof_points=proof_points,
            products_text=products,
            user_id=ctx.user_id,
            ip=client_ip(request),
        )
    except ProfileError as exc:
        db.rollback()
        form = {"offering": offering, "segments": segments, "proof_points": proof_points,
                "products": products}  # fmt: skip
        response = render(
            request, "product_profile.html", ctx, profile=latest_profile(db), form=form,
            error=str(exc),
        )  # fmt: skip
        response.status_code = 400
        return response
    db.commit()
    return RedirectResponse("/admin/product-profile?done=products_saved", status_code=303)
