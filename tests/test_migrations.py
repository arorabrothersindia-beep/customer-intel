"""Every migration must apply over a database that already holds rows, and roll back."""

from collections.abc import Generator

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, make_url, text

from tests.conftest import ROOT, TEST_DATABASE_URL

MIGRATION_DB = "customer_intel_migtest"


@pytest.fixture
def migration_db(database: str) -> Generator[tuple[Config, Engine]]:
    url = make_url(TEST_DATABASE_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{MIGRATION_DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{MIGRATION_DB}"'))
    target = url.set(database=MIGRATION_DB)
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_url"] = target.render_as_string(hide_password=False)
    config.attributes["configure_logger"] = False
    engine = create_engine(target)
    yield config, engine
    engine.dispose()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{MIGRATION_DB}" WITH (FORCE)'))
    admin.dispose()


SEED_M1 = """
insert into tenants(id, name, monthly_budget_inr)
  values ('00000000-0000-0000-0000-000000000001', 'T', 0);
insert into users(id, tenant_id, email, password_hash, role, active)
  values ('00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000001',
          'm@x.test', 'x', 'admin', true);
insert into import_batches(id, tenant_id, uploaded_by, file_name, row_count, status, rejected_rows)
  values ('00000000-0000-0000-0000-000000000003', '00000000-0000-0000-0000-000000000001',
          '00000000-0000-0000-0000-000000000002', 'f.csv', 1, 'imported', '{}');
insert into customers(id, tenant_id, batch_id, source_row, kind, quality_score, status, suppressed)
  values ('00000000-0000-0000-0000-000000000004', '00000000-0000-0000-0000-000000000001',
          '00000000-0000-0000-0000-000000000003', 2, 'company', 50, 'ready', false);
"""


def test_upgrade_over_existing_rows_and_full_downgrade(migration_db: tuple[Config, Engine]) -> None:
    config, engine = migration_db
    revisions = list(reversed(list(ScriptDirectory.from_config(config).walk_revisions())))
    baseline = revisions[0].revision

    command.upgrade(config, baseline)
    with engine.begin() as conn:
        for statement in filter(str.strip, SEED_M1.split(";")):
            conn.execute(text(statement))

    command.upgrade(config, "head")
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "select b.research_status, c.website_status from import_batches b "
                "join customers c on c.batch_id = b.id"
            )
        ).one()
    assert tuple(row) == ("idle", "unresolved")

    command.downgrade(config, "base")
    with engine.connect() as conn:
        tables = conn.execute(
            text(
                "select count(*) from information_schema.tables "
                "where table_schema = 'public' and table_name <> 'alembic_version'"
            )
        ).scalar_one()
    assert tables == 0
