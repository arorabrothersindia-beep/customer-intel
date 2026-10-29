"""Every data source a platform can use is listed in the admin switches, so a tenant can turn
any of them off."""

from app.admin.settings import PLATFORM_ADAPTERS, TenantSettings, adapter_enabled
from app.config import get_settings


def test_every_configured_source_has_a_switch() -> None:
    settings = get_settings()
    for platform in ("instagram", "facebook", "youtube", "x"):
        order: list[str] = getattr(settings, f"sources_{platform}")
        assert set(order) <= set(PLATFORM_ADAPTERS[platform]), platform


def test_switching_off_a_scraper() -> None:
    switches = TenantSettings(disabled_sources={"x": ["scraper_x"]})
    assert not adapter_enabled(switches, "x", "scraper_x:public:1")
    assert adapter_enabled(switches, "instagram", "scraper_instagram:instaloader:1")
