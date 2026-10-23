from functools import lru_cache
from typing import Literal

from pydantic import PostgresDsn, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. Values come from the environment or a local .env file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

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

    @property
    def secure_cookies(self) -> bool:
        return self.app_env == "prod"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]  # required fields come from env
