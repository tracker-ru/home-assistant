"""Интеграция Tracker.ru: heartbeat, статусы мониторов и вебхуки."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from . import issues
from .const import CONF_KIND, DOMAIN, KIND_HEARTBEAT
from .heartbeat import HeartbeatPinger, async_user_agent
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: dict[str, list[Platform]] = {
    KIND_HEARTBEAT: [Platform.BINARY_SENSOR, Platform.SENSOR],
}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Зарегистрировать сервисы интеграции."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Настроить config entry по его типу."""
    kind = entry.data[CONF_KIND]
    pinger = HeartbeatPinger(hass, entry, await async_user_agent(hass))
    entry.runtime_data = pinger
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS[kind])
    pinger.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Выгрузить config entry."""
    return await hass.config_entries.async_unload_platforms(
        entry, PLATFORMS[entry.data[CONF_KIND]]
    )


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Убрать следы удалённой entry."""
    issues.async_delete_all(hass, entry)
