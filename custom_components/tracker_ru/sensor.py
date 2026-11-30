"""Сенсоры Tracker.ru."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import RestoreSensor, SensorDeviceClass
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
    """Добавить сенсоры entry."""
    if entry.data[CONF_KIND] == KIND_HEARTBEAT:
        async_add_entities([LastPingSensor(entry.runtime_data, "last_ping")])


class LastPingSensor(HeartbeatEntity, RestoreSensor):
    """«Последний пинг»: время последнего принятого пинга, переживает рестарт."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _restored: datetime | None = None

    async def async_added_to_hass(self) -> None:
        """Восстановить значение до первого пинга после рестарта."""
        await super().async_added_to_hass()
        if (data := await self.async_get_last_sensor_data()) is not None and (
            isinstance(data.native_value, datetime)
        ):
            self._restored = data.native_value

    @property
    def native_value(self) -> datetime | None:
        """Время последнего принятого пинга."""
        return self._pinger.last_ping or self._restored
