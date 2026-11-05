"""Per-tenant settings edited in the admin console (FR-24 retention, FR-21 caps, F14 switches).

Stored as JSON on tenants.settings; missing keys fall back to these defaults, so adding a
setting never needs a data migration.
"""

import uuid
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import Tenant

# Adapters that can serve each platform: every name in sources_<platform> (app.config) must be
# here, or a tenant could not switch it off (tests/test_tenant_sources.py checks this).
PLATFORM_ADAPTERS: dict[str, tuple[str, ...]] = {
    "instagram": (
        "instagram_official", "scraper_instagram", "provider_primary", "provider_fallback",
    ),
    "facebook": ("facebook_official", "scraper_facebook", "provider_primary", "provider_fallback"),
    "youtube": ("youtube_api", "noauth_youtube"),
    "x": ("scraper_x",),
}  # fmt: skip
PLATFORMS = tuple(PLATFORM_ADAPTERS)
# What each source is, for the settings page (ids like "noauth_youtube" meant nothing there).
ADAPTER_LABELS: dict[str, str] = {
    "instagram_official": "Instagram official API",
    "facebook_official": "Facebook official API",
    "scraper_instagram": "Scraper service",
    "scraper_facebook": "Scraper service",
    "scraper_x": "Scraper service",
    "provider_primary": "Data provider (main)",
    "provider_fallback": "Data provider (backup)",
    "youtube_api": "YouTube Data API",
    "noauth_youtube": "YouTube public pages (no key)",
}


class Retention(BaseModel):
    report_days: int = Field(default=365, ge=30, le=3650)  # PRD: 12 months
    post_days: int = Field(default=90, ge=7, le=730)  # cached posts
    page_text_days: int = Field(default=30, ge=7, le=365)  # raw website text


class TenantSettings(BaseModel):
    retention: Retention = Field(default_factory=Retention)
    per_customer_cap_inr: Decimal | None = Field(default=None, gt=0, le=1000)
    # platform -> adapter names switched OFF for this tenant (empty = all on)
    disabled_sources: dict[str, list[str]] = Field(default_factory=dict[str, list[str]])
    llm_enabled: bool = True


def load(tenant: Tenant) -> TenantSettings:
    return TenantSettings.model_validate(tenant.settings or {})


def store(tenant: Tenant, settings: TenantSettings) -> None:
    tenant.settings = settings.model_dump(mode="json")


def for_tenant(db: Session, tenant_id: uuid.UUID) -> TenantSettings:
    tenant = db.get(Tenant, tenant_id)
    return load(tenant) if tenant is not None else TenantSettings()


def customer_cap(db: Session, tenant_id: uuid.UUID, default: Decimal) -> Decimal:
    """Per-customer hard stop (FR-21): the tenant's override, else the global setting."""
    return for_tenant(db, tenant_id).per_customer_cap_inr or default


def adapter_enabled(settings: TenantSettings, platform: str, adapter_name: str) -> bool:
    """Adapter names look like "provider_primary:apify:1"; switches use the slot name."""
    return adapter_name.split(":", 1)[0] not in settings.disabled_sources.get(platform, [])
