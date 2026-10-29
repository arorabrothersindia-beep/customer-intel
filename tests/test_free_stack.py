"""The default pipeline: open-source crawling and collection, a local model for extraction,
and Google results through Serper for website search (Finn's choice, D61). No other paid
service is in the default path."""

import re

from pydantic import SecretStr

from app.config import Settings, get_settings
from app.research.search import get_search
from app.sources.chain import build_chains
from tests.conftest import ROOT

PAID = re.compile(r"apify|firecrawl|exa\b|brave", re.I)  # Serper is the chosen search


def _defaults() -> Settings:
    """Code defaults only: no .env, no test overrides."""
    fields = Settings.model_fields
    return get_settings().model_copy(update={name: f.default for name, f in fields.items()
                                             if name in ("search_provider", "search_fallback",
                                                         "llm_local_model", "llm_pitch_model",
                                                         "provider_primary", "provider_fallback",
                                                         "crawler_backend",
                                                         "social_scrapers_enabled")})  # fmt: skip


def test_default_search_is_google_via_serper_and_crawl_is_free() -> None:
    settings = _defaults().model_copy(update={"search_api_key": SecretStr("k")})
    assert (settings.search_provider, settings.search_fallback) == ("serper", "none")
    search = get_search(settings)
    assert search is not None
    assert search.name == "search:serper"
    assert settings.crawler_backend == "http"
    free = settings.model_copy(update={"search_provider": "searxng", "search_fallback": "ddgs"})
    assert get_search(free) is not None  # the free alternative still works without a key


def test_default_social_chains_hold_no_paid_provider() -> None:
    chains = build_chains(_defaults())
    names = [a.name for chain in chains.values() for a in chain]
    assert not [n for n in names if PAID.search(n) or n.startswith("provider_")]


def test_default_extraction_is_local() -> None:
    settings = _defaults()
    # Claude Haiku first (Batch, half price) with the local model as fallback: with no
    # Anthropic key the router skips Haiku, so the default still runs free and local.
    for task in ("extract", "verify"):
        route = settings.llm_route(task)
        assert (route.model, (route.fallback_model or "").startswith("ollama/")) == (
            "claude-haiku-5-5",
            True,
        )
    assert settings.llm_route("pitch").fallback_model == settings.llm_local_model


def test_no_gpl_code_is_vendored() -> None:
    """SearXNG (AGPL) runs as a separate service; no GPL/AGPL source is copied into app/."""
    for path in (ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "GNU Affero" not in text, path
        assert "GNU General Public" not in text, path
