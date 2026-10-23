"""Query-layer tenant isolation.

Every ORM SELECT touching a TenantScoped entity gets `tenant_id = <session tenant>` added,
and every flushed TenantScoped row must carry the session's tenant. A session with no tenant
fails closed: it cannot read or write tenant data unless the caller opts out explicitly with
`execution_options(all_tenants=True)` (system jobs only) or a session from `system_session`.
"""

import uuid
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from app.db.base import TenantScoped

TENANT_KEY = "tenant_id"
SYSTEM_KEY = "system"


class TenantIsolationError(RuntimeError):
    pass


def set_tenant(session: Session, tenant_id: uuid.UUID) -> None:
    session.info[TENANT_KEY] = tenant_id


def current_tenant(session: Session) -> uuid.UUID | None:
    tenant: uuid.UUID | None = session.info.get(TENANT_KEY)
    return tenant


def mark_system(session: Session) -> None:
    session.info[SYSTEM_KEY] = True


def _touches_tenant_data(state: ORMExecuteState) -> bool:
    return any(issubclass(mapper.class_, TenantScoped) for mapper in state.all_mappers)


@event.listens_for(Session, "do_orm_execute")
def _scope_queries(state: ORMExecuteState) -> None:
    if not (state.is_select or state.is_update or state.is_delete):
        return
    if state.is_column_load or state.is_relationship_load:
        return  # inherits criteria from the parent statement
    if state.execution_options.get("all_tenants") or state.session.info.get(SYSTEM_KEY):
        return
    tenant = current_tenant(state.session)
    if tenant is None:
        if _touches_tenant_data(state):
            raise TenantIsolationError("Query on tenant data without a tenant in the session")
        return
    state.statement = state.statement.options(
        with_loader_criteria(
            TenantScoped,
            lambda cls: cls.tenant_id == tenant,  # pyright: ignore[reportUnknownLambdaType, reportUnknownMemberType]
            include_aliases=True,
        )
    )


@event.listens_for(Session, "before_flush")
def _check_writes(session: Session, _context: Any, _instances: Any) -> None:
    if session.info.get(SYSTEM_KEY):
        return
    tenant = current_tenant(session)
    for obj in [*session.new, *session.dirty, *session.deleted]:
        if not isinstance(obj, TenantScoped):
            continue
        if tenant is None:
            raise TenantIsolationError("Write to tenant data without a tenant in the session")
        # Typed as UUID, but unset on a freshly constructed row.
        row_tenant: Any = getattr(obj, "tenant_id", None)
        if row_tenant is None:
            obj.tenant_id = tenant
        elif row_tenant != tenant:
            raise TenantIsolationError("Write to a row owned by another tenant")
