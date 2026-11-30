"""Интеграция Tracker.ru: heartbeat, статусы мониторов и вебхуки."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from . import issues
from .api import TrackerApiClient
from .const import (
    CONF_API_TOKEN,
    CONF_KIND,
    DOMAIN,
    KIND_API,
    KIND_HEARTBEAT,
    KIND_WEBHOOK,
    STALE_DEVICE_POLLS,
)
from .coordinator import TrackerCoordinator
from .entity import MONITOR_URL, parse_monitor_identifier
from .heartbeat import HeartbeatPinger, async_user_agent
from .services import async_setup_services
from .webhook import WebhookReceiver, async_delete_cloudhook

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: dict[str, list[Platform]] = {
    KIND_HEARTBEAT: [Platform.BINARY_SENSOR, Platform.SENSOR],
    KIND_API: [Platform.BINARY_SENSOR, Platform.SENSOR],
    KIND_WEBHOOK: [Platform.EVENT, Platform.SENSOR],
}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Зарегистрировать сервисы интеграции."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Настроить config entry по его типу."""
    kind = entry.data[CONF_KIND]
    user_agent = await async_user_agent(hass)
    if kind == KIND_HEARTBEAT:
        pinger = HeartbeatPinger(hass, entry, user_agent)
        entry.runtime_data = pinger
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS[kind])
        pinger.async_start()
        return True

    if kind == KIND_WEBHOOK:
        receiver = WebhookReceiver(hass, entry)
        entry.runtime_data = receiver
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS[kind])
        receiver.async_register()
        return True

    client = TrackerApiClient(
        async_get_clientsession(hass), entry.data[CONF_API_TOKEN], user_agent
    )
    coordinator = TrackerCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS[kind])

    missing: dict[str, int] = {}

    @callback
    def _async_remove_stale_devices() -> None:
        if coordinator.last_update_success:
            async_remove_stale_devices(hass, entry, coordinator, missing)

    _async_remove_stale_devices()
    entry.async_on_unload(coordinator.async_add_listener(_async_remove_stale_devices))
    return True


@callback
def async_remove_stale_devices(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: TrackerCoordinator,
    missing: dict[str, int],
) -> None:
    """Удалить устройства мониторов, пропавших из двух опросов подряд.

    Один пустой ответ (сбой выборки на сервере) не сносит устройство вместе
    с историей и настройками сущностей. `missing` — счётчик пропусков по device.id.
    """
    registry = dr.async_get(hass)
    data = coordinator.data
    absent: set[str] = set()
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        for domain, identifier in device.identifiers:
            if (
                domain != DOMAIN
                or (parsed := parse_monitor_identifier(identifier)) is None
            ):
                continue
            _, kind, monitor_id = parsed
            source = data.urls if kind == MONITOR_URL else data.heartbeats
            if monitor_id in source:
                continue
            absent.add(device.id)
            missing[device.id] = missing.get(device.id, 0) + 1
            if missing[device.id] >= STALE_DEVICE_POLLS:
                # Устройство принадлежит только этой entry (id включает её unique_id).
                # remove_config_entry_id устарел в HA 2026.10 — удаляем устройство.
                registry.async_remove_device(device.id)
    for device_id in set(missing) - absent:
        del missing[device_id]


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Выгрузить config entry."""
    return await hass.config_entries.async_unload_platforms(
        entry, PLATFORMS[entry.data[CONF_KIND]]
    )


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Убрать следы удалённой entry."""
    issues.async_delete_all(hass, entry)
    if entry.data[CONF_KIND] == KIND_WEBHOOK:
        await async_delete_cloudhook(hass, entry)
