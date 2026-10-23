from functools import lru_cache
from typing import Literal

from pydantic import PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. Values come from the environment or a local .env file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    database_url: PostgresDsn = PostgresDsn(
        "postgresql+psycopg://customer_intel:customer_intel@localhost:5432/customer_intel"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
