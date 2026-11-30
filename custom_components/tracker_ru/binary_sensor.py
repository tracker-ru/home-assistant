"""Бинарные сенсоры Tracker.ru."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_KIND, KIND_HEARTBEAT
from .entity import HeartbeatEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Добавить бинарные сенсоры entry."""
    if entry.data[CONF_KIND] == KIND_HEARTBEAT:
        async_add_entities([PingOkBinarySensor(entry.runtime_data, "ping_ok")])


class PingOkBinarySensor(HeartbeatEntity, BinarySensorEntity):
    """«Пинг доходит»: последний пинг принят Tracker.ru."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def is_on(self) -> bool | None:
        """Принят ли последний пинг (None — пингов ещё не было)."""
        return self._pinger.reachable
