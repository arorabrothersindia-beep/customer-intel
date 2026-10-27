import logging
import sys

import pytest
from pydantic import SecretStr

from app.config import get_settings
from app.worker import make_router


def test_no_key_means_no_model_and_no_sdk_import() -> None:
    assert make_router(get_settings().model_copy(update={"anthropic_api_key": None})) is None


def test_blocked_sdk_is_logged_and_the_worker_carries_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # A None entry makes the import raise ImportError, as a blocked native module does.
    monkeypatch.setitem(sys.modules, "app.llm.anthropic_provider", None)
    settings = get_settings().model_copy(update={"anthropic_api_key": SecretStr("sk-test")})

    with caplog.at_level(logging.ERROR, logger="app.worker"):
        assert make_router(settings) is None
    assert "docker compose up -d worker" in caplog.text
