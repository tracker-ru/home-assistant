"""Базовые сущности Tracker.ru."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .heartbeat import HeartbeatPinger

MANUFACTURER = "Tracker.ru"


class HeartbeatEntity(Entity):
    """Сущность heartbeat-entry: одно устройство на entry."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, pinger: HeartbeatPinger, key: str) -> None:
        """Привязать сущность к пингеру."""
        self._pinger = pinger
        entry = pinger.entry
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=MANUFACTURER,
            model="Heartbeat",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Подписаться на результаты пингов."""
        await super().async_added_to_hass()
        self.async_on_remove(self._pinger.async_add_listener(self.async_write_ha_state))
