import base64
import os
from collections.abc import Generator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import OperationalError

TEST_ENCRYPTION_KEY = base64.urlsafe_b64encode(b"e" * 32).decode()
TEST_INDEX_KEY = base64.urlsafe_b64encode(b"i" * 32).decode()
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://customer_intel:customer_intel@127.0.0.1:5433/customer_intel_test",
)

# Tests never touch the dev database, whatever .env says.
os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("PII_ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
os.environ.setdefault("PII_INDEX_KEY", TEST_INDEX_KEY)
# Most tests sign admins in with a password only; test_two_factor turns enforcement on.
# Router tests script the routes as written; test_llm_local covers the local-model switch.
os.environ["LLM_LOCAL_MODEL"] = "off"
# Never a live (possibly paid) search from tests, whatever .env holds: a closed local port
# fails at once. Tests that need search pass their own fake.
os.environ["SEARCH_PROVIDER"] = "searxng"
os.environ["SEARXNG_URL"] = "http://127.0.0.1:9"
os.environ["SEARCH_FALLBACK"] = "none"
os.environ["SOCIAL_SCRAPERS_ENABLED"] = "false"
# Never a live Instagram call from tests, whatever .env holds; adapter tests use a fake client.
os.environ["META_IG_USER_ID"] = "off"

from app.config import get_settings  # noqa: E402
from app.pii.crypto import PiiCipher  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _fresh_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    # Erasures and opt-outs a test makes go to its own log, not the project's data folder (M6).
    monkeypatch.setenv("ERASURE_LOG_PATH", str(tmp_path / "erasures.jsonl"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def cipher() -> PiiCipher:
    return PiiCipher(b"e" * 32, b"i" * 32)


@pytest.fixture(scope="session")
def database() -> Generator[str]:
    """Fresh test database at Alembic head. Skips without Postgres unless REQUIRE_DB=1."""
    from alembic import command
    from alembic.config import Config

    url = make_url(TEST_DATABASE_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    except OperationalError as exc:
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip(f"Postgres not reachable: {exc.orig}")
    finally:
        admin.dispose()

    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["database_url"] = TEST_DATABASE_URL
    config.attributes["configure_logger"] = False
    command.upgrade(config, "head")
    yield TEST_DATABASE_URL

    from app.db.session import get_engine

    get_engine().dispose()


@pytest.fixture
def db_clean(database: str) -> Generator[None]:
    yield
    from app.db.base import Base
    from app.db.session import get_engine

    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with get_engine().begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} CASCADE"))
