from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, Field, PostgresDsn, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ActorConfig(BaseModel):
    """One provider job, e.g. an Apify actor, with an input template.

    Template strings may use {handle}, {url} and {limit}; nothing else about the customer.
    """

    id: str
    input: dict[str, Any]


class ProviderConfig(BaseModel):
    """A pay-per-result scraping provider, given as JSON in the environment, e.g.
    PROVIDER_PRIMARY='{"kind":"apify","token":"...","inr_per_1000_results":4,
    "actors":{"instagram_profile":{"id":"apify~instagram-profile-scraper",
    "input":{"usernames":["{handle}"]}}}}'
    Actor keys: instagram_profile, instagram_posts, facebook_profile, facebook_posts.
    """

    kind: Literal["apify"] = "apify"
    token: SecretStr
    base_url: str = "https://api.apify.com"
    inr_per_1000_results: Decimal
    actors: dict[str, ActorConfig]


class LLMRoute(BaseModel):
    model: str
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    max_tokens: int = 8000
    fallback_model: str | None = None


class ModelPrice(BaseModel):
    input: Decimal
    output: Decimal
    long_input: Decimal | None = None
    long_output: Decimal | None = None
    long_threshold: int | None = None


class Settings(BaseSettings):
    """All runtime configuration. Values come from the environment or a local .env file."""

    # Empty values ("PROVIDER_PRIMARY=") count as unset, so a blank optional source is off.
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )

    app_env: Literal["dev", "test", "prod"] = "dev"
    # The public host name Caddy serves (production .env only). With it set, APP_ENV must say
    # prod: a lost APP_ENV line would otherwise drop secure cookies and HSTS and open the API
    # docs without a word (audit L5).
    domain: str | None = None
    log_level: str = "INFO"
    # Times on screen are shown in this zone (stored times stay UTC). India by default.
    display_timezone: str = "Asia/Kolkata"
    database_url: PostgresDsn = PostgresDsn(
        "postgresql+psycopg://customer_intel:customer_intel@127.0.0.1:5433/customer_intel"
    )

    # 32-byte keys, urlsafe base64. Kept outside the database; see README for generation.
    pii_encryption_key: SecretStr
    pii_index_key: SecretStr

    max_upload_rows: int = 5000
    max_upload_bytes: int = 10 * 1024 * 1024

    session_idle_minutes: int = 8 * 60
    session_absolute_hours: int = 24
    login_max_failures_per_email: int = 5
    login_max_failures_per_ip: int = 20
    # Across every address: a slow guess spread over many places (audit M2). The per-email
    # limit above counts one address at a time, so a stranger cannot lock someone out.
    login_max_failures_per_account: int = 50
    # Erasures and opt-outs, kept outside the database so a restore can be followed by
    # `python -m app.cli replay-erasures` (audit M6). A volume of its own in production.
    erasure_log_path: str = "data/erasures.jsonl"
    login_window_minutes: int = 15
    # Requests per client IP per minute; writes (POST etc.) also count toward the lower cap.
    rate_limit_requests_per_minute: int = 600
    rate_limit_writes_per_minute: int = 60

    # Observability: a rule fires when, within the window, a provider adapter, model or
    # pipeline step fails at least `alert_min_failures` times (and, for calls, at least
    # `alert_error_ratio` of attempts). Alerts are logged and posted to the webhook if set
    # (Slack-compatible {"text": ...}).
    alert_window_minutes: int = 5
    alert_min_failures: int = 3
    alert_error_ratio: float = 0.5
    alert_webhook_url: SecretStr | None = None
    # Slower rules: a platform's source calls (search, social) failing at least
    # `alert_fetch_error_ratio` of `alert_fetch_min_calls`+ calls over the longer window, which
    # catches a steady partial outage the 5-minute rule misses ("not found" and "private"
    # profiles are answers, not failures); and the oldest customer ready to research waiting
    # `alert_queue_age_minutes` (paused lists don't count). A big list keeps customers waiting
    # while it runs, so set it above the time one list takes. Budget alerts use
    # MONTHLY_BUDGET_WARN_RATIO.
    alert_fetch_window_minutes: int = 60
    alert_fetch_min_calls: int = 20
    alert_fetch_error_ratio: float = 0.3
    alert_queue_age_minutes: int = 120
    worker_heartbeat_seconds: int = 15
    worker_stale_seconds: int = 90

    # Source integrity (PRD SI-4, SI-5), run hourly by the worker.
    integrity_audit_ratio: float = 0.05  # share of collected accounts re-fetched elsewhere
    integrity_accounts_per_pass: int = 20
    integrity_permalinks_per_pass: int = 20
    integrity_window_days: int = 30  # audit accounts collected, and recheck links, this often

    # Crawler (website pages only; social sources come in M4).
    crawler_user_agent: str = "CustomerIntelBot/0.1 (business research; contact via site owner)"
    crawler_max_bytes: int = 2 * 1024 * 1024
    crawler_timeout_seconds: float = 15.0
    crawler_max_redirects: int = 5
    crawler_domain_interval_seconds: float = 1.0  # a new request at most once a second per site
    # Pages of one site loading at once (D144): each takes seconds, so one at a time made a
    # 12-page crawl take close to a minute. Browsers open about six.
    crawler_host_concurrency: int = Field(default=3, ge=1, le=6)

    # Worker / queue
    worker_concurrency: int = 8
    run_lease_seconds: int = 300
    run_max_attempts: int = 3

    website_confirm_threshold: float = 0.8
    # Below this the best candidate is not the customer's site: research carries on with the
    # ERP facts only. Between this and the confirm threshold a person checks it in Review.
    website_review_floor: float = 0.5
    # Added to name searches so the jeweller is found, not a namesake in another trade.
    search_trade_terms: str = "jewelry diamonds"

    # Social sources (M4). Keys are optional: a source without a key is simply switched off,
    # and its platforms become report gaps.
    youtube_api_key: SecretStr | None = None
    # Instagram Business Discovery (Meta Graph API), called as LGD's own Instagram business
    # account: a Page token (does not expire while its user stays a Page admin) and that
    # account's id. Both set: Instagram profiles and recent posts are read officially.
    meta_access_token: SecretStr | None = None
    meta_ig_user_id: str | None = None
    provider_primary: ProviderConfig | None = None  # cheap pay-per-result actor
    provider_fallback: ProviderConfig | None = None  # reliable provider, used on failure
    # Per-platform switches: adapters tried in order; an empty list switches a platform off.
    sources_instagram: list[str] = [
        "instagram_official", "scraper_instagram", "provider_primary", "provider_fallback",
    ]  # fmt: skip
    sources_facebook: list[str] = [
        "facebook_official", "scraper_facebook", "provider_primary", "provider_fallback",
    ]  # fmt: skip
    sources_youtube: list[str] = ["youtube_api"]
    sources_x: list[str] = ["scraper_x"]
    # Logged-out scrapers for Instagram, Facebook and X (DECISIONS D57). Off by default: those
    # sites disallow crawlers. When on: one request per platform every 3-5 s, backoff on 429,
    # and a platform is left alone for SCRAPER_PAUSE_MINUTES after repeated 429s or blocks.
    social_scrapers_enabled: bool = False
    scraper_min_interval_seconds: float = 3.0
    scraper_max_interval_seconds: float = 5.0
    scraper_strikes_to_pause: int = 3
    scraper_pause_minutes: int = 360
    posts_per_profile: int = Field(default=12, ge=1, le=30)
    social_cache_days: int = 30
    # Once a day the worker refreshes customers with accepted profiles whose research is older
    # than social_cache_days: new posts, then analysis and briefing (app/research/refresh.py).
    social_auto_refresh: bool = True
    social_refresh_per_day: int = Field(default=50, ge=1, le=1000)
    inactive_after_days: int = 365
    per_customer_cap_inr: Decimal = Decimal(15)
    source_timeout_seconds: float = 120.0

    # Individuals (people rather than companies) are not researched unless this is on; then only
    # the company-side public data from their own record is used, and each run is audit-logged.
    research_individuals: bool = False

    # Website crawl: same site only, best pages first (about, products, services, contact).
    # Analysis reads the best 10 pages, so 12 covers them with a little slack (30 at most).
    crawl_max_pages: int = Field(default=12, ge=1, le=30)
    crawler_backend: Literal["http", "crawl4ai"] = "http"  # crawl4ai renders JavaScript
    crawl4ai_url: str = "http://127.0.0.1:11235"  # its Docker image, reached over HTTP

    # Website search: finds a customer's website from company name and place when the file
    # has no website, or the business email domain is not confirmed. Google results through
    # Serper by default (Finn, 2026-10-29; Google's own Custom Search API is closed to new
    # users and ends 2027-01-01): needs SEARCH_API_KEY. "searxng" with SEARCH_FALLBACK=ddgs is
    # the free alternative.
    search_provider: Literal["brave", "google", "serper", "exa", "firecrawl", "searxng", "ddgs"] = (
        "serper"
    )
    search_fallback: Literal["none", "ddgs"] = "none"  # "ddgs": DuckDuckGo when the main fails
    searxng_url: str = "http://127.0.0.1:8888"  # the compose "searxng" service
    search_api_key: SecretStr | None = None
    search_google_cx: str | None = None  # Programmable Search Engine id, Google only
    # Serper charges about USD 0.30-1.00 per 1,000 queries: the upper end, at Rs 90 per USD.
    search_inr_per_query: Decimal = Decimal("0.09")
    search_cache_days: int = 90  # the same query for the same account is answered from here
    search_results: int = Field(default=5, ge=1, le=10)

    # LLM router (M5). Without a key the analysis step records a gap instead of failing.
    anthropic_api_key: SecretStr | None = None
    llm_routes: dict[str, LLMRoute] = {
        # Cheap tier for extraction, verification and image reading (PRD cost model);
        # low effort keeps adaptive thinking (billed as output) small (DECISIONS D4).
        "extract": LLMRoute(model="claude-haiku-5-5", effort="low", max_tokens=8000,
                            fallback_model="claude-sonnet-5-5"),
        "verify": LLMRoute(model="claude-haiku-5-5", effort="low", max_tokens=4000,
                           fallback_model="claude-sonnet-5-5"),
        "images": LLMRoute(model="claude-haiku-5-5", effort="low", max_tokens=3000,
                           fallback_model=None),
        # Haiku writes the pitch too (Finn, 2026-10-30): ~20x cheaper than Sonnet. Medium
        # effort: at low effort a pitch came back empty for a customer with 7 verified facts.
        # 20k: at 6k Haiku's thinking used it all once and the local model wrote the pitch;
        # the D101 call plan took answers to 11.7k, and 2 of 116 ran out at 12k. Worst case
        # 20k output is about Rs 0.90. LLM_PITCH_MODEL=claude-sonnet-5-5 brings the stronger
        # tier back.
        "pitch": LLMRoute(model="claude-haiku-5-5", effort="medium", max_tokens=20000,
                          fallback_model=None),
        # Ask Culet answers (D91): same model choice as the pitch, shorter answers.
        "chat": LLMRoute(model="claude-haiku-5-5", effort="low", max_tokens=4000,
                         fallback_model=None),
        # Business potential (D112): written alongside the pitch from the same facts.
        "assess": LLMRoute(model="claude-haiku-5-5", effort="medium", max_tokens=8000,
                           fallback_model=None),
        # What is new and attractive about them (D125): read from the stored posts and pages.
        "highlights": LLMRoute(model="claude-haiku-5-5", effort="low", max_tokens=6000,
                               fallback_model=None),
        # Image search (D111): reads a pasted screenshot. Sonnet when Haiku cannot read it.
        "screenshot": LLMRoute(model="claude-haiku-5-5", effort="low", max_tokens=3000,
                               fallback_model="claude-sonnet-5-5"),
    }  # fmt: skip
    chat_cap_inr: Decimal = Decimal(5)  # most one Ask Culet conversation may spend on answers
    # USD per million tokens (Anthropic price page, 2026-10). Long-context price applies
    # above the threshold; cache writes cost 1.25x input, cache reads 0.1x input.
    llm_prices_usd: dict[str, ModelPrice] = {
        "claude-haiku-5-5": ModelPrice(input=Decimal("0.10"), output=Decimal("0.50"),
                                       long_input=Decimal("0.50"), long_output=Decimal("2.50"),
                                       long_threshold=100_000),
        "claude-sonnet-5-5": ModelPrice(input=Decimal("2"), output=Decimal("10")),
    }  # fmt: skip
    # Local model (Ollama, free) for extraction and checking; the pitch stays on the paid
    # model and falls back to the local one. Empty LLM_LOCAL_MODEL sends every task to the
    # routes above ("off" works too); LLM_PITCH_MODEL=ollama/qwen2.5:3b makes it all local.
    # Message Batches API for list runs: half price, answers usually within the hour. A
    # single-company lookup always runs live. Off: every call is live.
    llm_batch_mode: bool = True
    # Extraction and checking: Claude first with the local model as fallback (default), or the
    # local model first (LLM_PREFER_LOCAL=true, e.g. offline or for private data).
    llm_prefer_local: bool = False
    llm_batch_poll_seconds: int = 60
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_num_ctx: int = 16_384
    ollama_keep_alive: str = "30m"  # keep the model loaded between calls (first load ~100 s)
    ollama_parallel: int = 1  # local generations at once; more only with a bigger GPU
    llm_local_model: str = "ollama/qwen2.5:3b"
    llm_local_vision_model: str = ""  # e.g. ollama/qwen2.5vl:3b; empty: images use the route
    llm_pitch_model: str = ""  # empty: the "pitch" route's model
    inr_per_usd: Decimal = Decimal(90)
    llm_max_input_chars: int = 240_000  # about 60-80K tokens: stays under the 100K price step
    llm_images_per_customer: int = 6
    monthly_budget_warn_ratio: Decimal = Decimal("0.8")

    @property
    def local_model(self) -> str | None:
        model = self.llm_local_model.strip()
        return None if model.casefold() in ("", "off", "none") else model

    def llm_route(self, task: str) -> LLMRoute:
        """The route for a task after the local-model switches above."""
        route = self.llm_routes[task]
        local = self.local_model
        if task in ("extract", "verify") and local:
            if self.llm_prefer_local:  # everything on this machine first
                return route.model_copy(update={"model": local, "fallback_model": None})
            # Claude Haiku first (via Batch for lists); the local model if it can't answer, or
            # if no Anthropic key is set (the router skips a model it has no client for).
            return route.model_copy(update={"fallback_model": local})
        if task == "images" and self.llm_local_vision_model:
            return route.model_copy(
                update={"model": self.llm_local_vision_model, "fallback_model": None}
            )
        if task in ("pitch", "chat"):  # the chat writes pitch lines too
            model = self.llm_pitch_model or route.model
            fallback = local if local and local != model else route.fallback_model
            return route.model_copy(update={"model": model, "fallback_model": fallback})
        return route

    @model_validator(mode="after")
    def _production_says_so(self) -> "Settings":
        if self.domain and self.app_env != "prod":
            raise ValueError(
                f"DOMAIN is set ({self.domain}), so this is a public server, but APP_ENV is "
                f"{self.app_env!r}. Add APP_ENV=prod to the .env: without it cookies are not "
                "Secure, HSTS is off and the API docs are public."
            )
        return self

    @property
    def secure_cookies(self) -> bool:
        return self.app_env == "prod"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]  # required fields come from env
