"""Бинарные сенсоры Tracker.ru."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_KIND, KIND_API, KIND_HEARTBEAT
from .entity import (
    MONITOR_URL,
    HeartbeatEntity,
    MonitorEntity,
    async_track_monitors,
    url_availability,
)

ERROR_MAX_LENGTH = 255


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Добавить бинарные сенсоры entry."""
    kind = entry.data[CONF_KIND]
    if kind == KIND_HEARTBEAT:
        async_add_entities([PingOkBinarySensor(entry.runtime_data, "ping_ok")])
    elif kind == KIND_API:
        coordinator = entry.runtime_data

        def build(kind: str, monitor_id: int, _: dict[str, Any]) -> list[Entity]:
            if kind == MONITOR_URL:
                return [
                    UrlAvailabilitySensor(coordinator, kind, monitor_id, "availability")
                ]
            return [
                HeartbeatStatusSensor(coordinator, kind, monitor_id, "heartbeat_status")
            ]

        entry.async_on_unload(
            async_track_monitors(
                coordinator, Platform.BINARY_SENSOR, async_add_entities, build
            )
        )


class PingOkBinarySensor(HeartbeatEntity, BinarySensorEntity):
    """«Пинг доходит»: последний пинг принят Tracker.ru."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def is_on(self) -> bool | None:
        """Принят ли последний пинг (None — пингов ещё не было)."""
        return self._pinger.reachable


class UrlAvailabilitySensor(MonitorEntity, BinarySensorEntity):
    """Доступность URL-монитора; на паузе и до первой проверки — unavailable."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def available(self) -> bool:
        """Только online/offline дают состояние."""
        return super().available and url_availability(self.monitor) in (
            "online",
            "offline",
        )

    @property
    def is_on(self) -> bool:
        """Монитор online."""
        return url_availability(self.monitor) == "online"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Текст ошибки, обрезанный до 255 символов."""
        error = self.monitor.get("error_status") or None
        return {"error": error[:ERROR_MAX_LENGTH] if error else None}


class HeartbeatStatusSensor(MonitorEntity, BinarySensorEntity):
    """Статус heartbeat-монитора: up — on, down — off, new/paused — unavailable."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def available(self) -> bool:
        """Состояние есть только у up/down."""
        return super().available and self.monitor.get("status") in ("up", "down")

    @property
    def is_on(self) -> bool:
        """Пинги приходят вовремя."""
        return self.monitor.get("status") == "up"
