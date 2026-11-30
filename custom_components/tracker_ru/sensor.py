"""Сенсоры Tracker.ru."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import math
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, Platform, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import CONF_KIND, KIND_API, KIND_HEARTBEAT, KIND_WEBHOOK
from .coordinator import TrackerCoordinator
from .entity import (
    MONITOR_URL,
    HeartbeatEntity,
    MonitorEntity,
    WebhookEntity,
    async_track_monitors,
)


def _timestamp(value: Any) -> datetime | None:
    return dt_util.parse_datetime(value) if isinstance(value, str) else None


def _number(value: Any) -> float | None:
    # uptime — DECIMAL без cast: API отдаёт строку «99.94».
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if not isinstance(value, float | str):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _http_status(url: dict[str, Any]) -> int | None:
    # -1 — монитор ещё не проверялся.
    status = url.get("http_status")
    if isinstance(status, bool) or not isinstance(status, int) or status == -1:
        return None
    return status


@dataclass(frozen=True, kw_only=True)
class MonitorSensorDescription(SensorEntityDescription):
    """Описание сенсора монитора: как достать значение из ресурса API."""

    value_fn: Callable[[dict[str, Any]], Any]


URL_SENSORS: tuple[MonitorSensorDescription, ...] = (
    MonitorSensorDescription(
        key="http_status",
        translation_key="http_status",
        value_fn=_http_status,
    ),
    MonitorSensorDescription(
        key="response_time",
        translation_key="response_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda url: _number(url.get("last_response_ms")),
    ),
    MonitorSensorDescription(
        key="uptime",
        translation_key="uptime",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda url: _number(url.get("uptime")),
    ),
)

SSL_SENSOR = MonitorSensorDescription(
    key="ssl_expiry",
    translation_key="ssl_expiry",
    device_class=SensorDeviceClass.TIMESTAMP,
    value_fn=lambda url: _timestamp(url.get("ssl_expired_at")),
)

HEARTBEAT_SENSORS: tuple[MonitorSensorDescription, ...] = (
    MonitorSensorDescription(
        key="last_ping_at",
        translation_key="last_ping_at",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda hb: _timestamp(hb.get("last_ping_at")),
    ),
    MonitorSensorDescription(
        key="next_expected_at",
        translation_key="next_expected_at",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda hb: _timestamp(hb.get("next_expected_at")),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Добавить сенсоры entry."""
    kind = entry.data[CONF_KIND]
    if kind == KIND_HEARTBEAT:
        async_add_entities([LastPingSensor(entry.runtime_data, "last_ping")])
    elif kind == KIND_API:
        coordinator: TrackerCoordinator = entry.runtime_data

        def build(kind: str, monitor_id: int, monitor: dict[str, Any]) -> list[Entity]:
            if kind != MONITOR_URL:
                descriptions = HEARTBEAT_SENSORS
            else:
                descriptions = URL_SENSORS
                if str(monitor.get("url", "")).startswith("https://"):
                    descriptions += (SSL_SENSOR,)
            return [
                MonitorSensor(coordinator, kind, monitor_id, description)
                for description in descriptions
            ]

        entry.async_on_unload(
            async_track_monitors(
                coordinator, Platform.SENSOR, async_add_entities, build
            )
        )
    elif kind == KIND_WEBHOOK:
        async_add_entities(
            [WebhookReceivedSensor(entry.runtime_data, "webhook_received")]
        )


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


class WebhookReceivedSensor(WebhookEntity, RestoreSensor):
    """«Вебхук получен»: время последнего события с верной подписью."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _restored: datetime | None = None

    async def async_added_to_hass(self) -> None:
        """Восстановить значение после рестарта."""
        await super().async_added_to_hass()
        if (data := await self.async_get_last_sensor_data()) is not None and (
            isinstance(data.native_value, datetime)
        ):
            self._restored = data.native_value

    @property
    def native_value(self) -> datetime | None:
        """Время последнего принятого события."""
        return self._receiver.last_received or self._restored


class MonitorSensor(MonitorEntity, SensorEntity):
    """Сенсор монитора из API."""

    entity_description: MonitorSensorDescription

    def __init__(
        self,
        coordinator: TrackerCoordinator,
        kind: str,
        monitor_id: int,
        description: MonitorSensorDescription,
    ) -> None:
        """Привязать описание к монитору."""
        super().__init__(coordinator, kind, monitor_id, description.key)
        self.entity_description = description
        if description.key == "http_status" and (
            (self.monitor or {}).get("monitor_type") == "tcp"
        ):
            # У TCP-монитора кода ответа нет — сенсор выключен по умолчанию.
            self._attr_entity_registry_enabled_default = False

    @property
    def native_value(self) -> Any:
        """Значение из ресурса монитора."""
        return self.entity_description.value_fn(self.monitor)
