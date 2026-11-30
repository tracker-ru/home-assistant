"""Smoke-тесты загрузки интеграции."""

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from homeassistant.setup import async_setup_component

from custom_components.tracker_ru.const import DOMAIN


async def test_integration_loads(hass: HomeAssistant) -> None:
    """Интеграция находится загрузчиком и поднимается без ошибок."""
    integration = await async_get_integration(hass, DOMAIN)
    assert integration.name == "Tracker.ru"
    assert integration.config_flow is True
    assert integration.has_branding is True

    assert await async_setup_component(hass, DOMAIN, {})
