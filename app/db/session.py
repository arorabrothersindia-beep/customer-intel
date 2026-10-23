import uuid
from collections.abc import Generator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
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
