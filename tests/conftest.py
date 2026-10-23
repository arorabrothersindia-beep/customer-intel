import base64
import os
from collections.abc import Iterator

import pytest

from app.config import get_settings
from app.pii.crypto import PiiCipher

TEST_ENCRYPTION_KEY = base64.urlsafe_b64encode(b"e" * 32).decode()
TEST_INDEX_KEY = base64.urlsafe_b64encode(b"i" * 32).decode()

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("PII_ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
os.environ.setdefault("PII_INDEX_KEY", TEST_INDEX_KEY)


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def cipher() -> PiiCipher:
    return PiiCipher(b"e" * 32, b"i" * 32)
