from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, Field, PostgresDsn, SecretStr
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


class Settings(BaseSettings):
    """All runtime configuration. Values come from the environment or a local .env file."""

    # Empty values ("PROVIDER_PRIMARY=") count as unset, so a blank optional source is off.
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )

    app_env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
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
    login_window_minutes: int = 15

    # Crawler (website pages only; social sources come in M4).
    crawler_user_agent: str = "CustomerIntelBot/0.1 (business research; contact via site owner)"
    crawler_max_bytes: int = 2 * 1024 * 1024
    crawler_timeout_seconds: float = 15.0
    crawler_max_redirects: int = 5
    crawler_domain_interval_seconds: float = 2.0

    # Worker / queue
    worker_concurrency: int = 5
    run_lease_seconds: int = 300
    run_max_attempts: int = 3

    website_confirm_threshold: float = 0.8

    # Social sources (M4). Keys are optional: a source without a key is simply switched off,
    # and its platforms become report gaps.
    youtube_api_key: SecretStr | None = None
    provider_primary: ProviderConfig | None = None  # cheap pay-per-result actor
    provider_fallback: ProviderConfig | None = None  # reliable provider, used on failure
    # Per-platform switches: adapters tried in order; an empty list switches a platform off.
    sources_instagram: list[str] = ["instagram_official", "provider_primary", "provider_fallback"]
    sources_facebook: list[str] = ["facebook_official", "provider_primary", "provider_fallback"]
    sources_youtube: list[str] = ["youtube_api"]
    posts_per_profile: int = Field(default=12, ge=1, le=30)
    social_cache_days: int = 30
    inactive_after_days: int = 365
    per_customer_cap_inr: Decimal = Decimal(15)
    source_timeout_seconds: float = 120.0

    @property
    def secure_cookies(self) -> bool:
        return self.app_env == "prod"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]  # required fields come from env
