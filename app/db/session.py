import uuid
from collections.abc import Generator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db.tenancy import mark_system, set_tenant


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        str(get_settings().database_url),
        pool_pre_ping=True,
        hide_parameters=True,  # bound values never reach logs, even with SQL echo on
        connect_args={"connect_timeout": 10},
    )


@lru_cache
def _factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextmanager
def tenant_session(tenant_id: uuid.UUID) -> Generator[Session]:
    with _factory()() as session:
        set_tenant(session, tenant_id)
        yield session


@contextmanager
def system_session() -> Generator[Session]:
    """Unscoped session for migrations-adjacent jobs (retention, deletion sweeps, bootstrap)."""
    with _factory()() as session:
        mark_system(session)
        yield session


WEB_LOCK_TIMEOUT_MS = 10_000  # a page waits this long for a row a worker holds, then errors
WEB_STATEMENT_TIMEOUT_MS = 60_000  # no single query on a page runs longer than a minute


def limit_waits_for_web(
    lock_ms: int = WEB_LOCK_TIMEOUT_MS, statement_ms: int = WEB_STATEMENT_TIMEOUT_MS
) -> None:
    """Every connection the web process opens waits for a lock at most `lock_ms` and runs a
    statement at most `statement_ms` (audit M13): an erasure or a feedback click on a claim a
    worker is rewriting gets an error page instead of hanging. Workers keep no limit: their
    steps hold rows across model calls by design."""
    engine = get_engine()
    if event.contains(engine, "connect", _set_web_timeouts):
        return
    _limits.update(lock=lock_ms, statement=statement_ms)
    event.listen(engine, "connect", _set_web_timeouts)


_limits = {"lock": WEB_LOCK_TIMEOUT_MS, "statement": WEB_STATEMENT_TIMEOUT_MS}


def _set_web_timeouts(dbapi_connection: Any, _record: Any) -> None:
    with dbapi_connection.cursor() as cursor:
        cursor.execute(f"SET lock_timeout = {int(_limits['lock'])}")
        cursor.execute(f"SET statement_timeout = {int(_limits['statement'])}")
    dbapi_connection.commit()
