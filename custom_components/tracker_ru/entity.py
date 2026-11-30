"""Базовые сущности Tracker.ru."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import re
from typing import Any, Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import API_BASE_URL, DOMAIN
from .coordinator import TrackerCoordinator
from .heartbeat import HeartbeatPinger
from .webhook import WebhookReceiver

MANUFACTURER: Final = "Tracker.ru"
MONITOR_URL: Final = "url"
MONITOR_HEARTBEAT: Final = "heartbeat"

_IDENTIFIER_RE = re.compile(r"(.+)_(url|heartbeat)_(\d+)")


def monitor_identifier(entry: ConfigEntry, kind: str, monitor_id: int) -> str:
    """Идентификатор устройства монитора в рамках API-entry."""
    return f"{entry.unique_id}_{kind}_{monitor_id}"


def parse_monitor_identifier(identifier: str) -> tuple[str, str, int] | None:
    """unique_id API-entry, тип и id монитора из идентификатора устройства."""
    if match := _IDENTIFIER_RE.fullmatch(identifier):
        return match.group(1), match.group(2), int(match.group(3))
    return None


def url_availability(url: dict[str, Any]) -> str:
    """Доступность URL-монитора ровно как в SPA (`monitorStatus.ts`)."""
    if not url.get("active"):
        return "paused"
    status = url.get("http_status")
    if status is None or status == -1:
        return "pending"
    if url.get("error_status"):
        return "offline"
    if url.get("monitor_type") == "tcp":
        return "online"
    return "online" if 200 <= status < 300 else "offline"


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


class WebhookEntity(Entity):
    """Сущность вебхук-entry: одно устройство на entry."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, receiver: WebhookReceiver, key: str) -> None:
        """Привязать сущность к приёмнику."""
        self._receiver = receiver
        entry = receiver.entry
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=MANUFACTURER,
            model="Webhook",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Подписаться на принятые события."""
        await super().async_added_to_hass()
        self.async_on_remove(self._receiver.async_add_listener(self._async_event))

    @callback
    def _async_event(self, payload: dict[str, Any]) -> None:
        self.async_write_ha_state()


class MonitorEntity(CoordinatorEntity[TrackerCoordinator]):
    """Сущность монитора из API: устройство на монитор."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: TrackerCoordinator, kind: str, monitor_id: int, key: str
    ) -> None:
        """Привязать сущность к монитору."""
        super().__init__(coordinator)
        self._kind = kind
        self._monitor_id = monitor_id
        entry = coordinator.config_entry
        identifier = monitor_identifier(entry, kind, monitor_id)
        self._attr_translation_key = key
        self._attr_unique_id = f"{identifier}_{key}"
        monitor = self.monitor or {}
        if kind == MONITOR_URL:
            name = monitor.get("display_name") or monitor.get("url")
            model = str(monitor.get("monitor_type") or "http").upper()
            path = "urls"
        else:
            name = monitor.get("name")
            model = "Heartbeat"
            path = "heartbeats"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, identifier)},
            name=name,
            manufacturer=MANUFACTURER,
            model=model,
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=f"{API_BASE_URL}/my/{path}/{monitor_id}",
        )

    @property
    def monitor(self) -> dict[str, Any] | None:
        """Текущий ресурс монитора из данных координатора."""
        data = self.coordinator.data
        source = data.urls if self._kind == MONITOR_URL else data.heartbeats
        return source.get(self._monitor_id)

    @property
    def available(self) -> bool:
        """Монитор есть в последних данных."""
        return super().available and self.monitor is not None


@callback
def async_track_monitors(
    coordinator: TrackerCoordinator,
    platform: Platform,
    async_add_entities: Callable[[Iterable[Entity]], None],
    build: Callable[[str, int, dict[str, Any]], list[Entity]],
) -> Callable[[], None]:
    """Добавлять сущности новых мониторов без reload entry."""
    # Монитор → unique_id одной из его сущностей этой платформы.
    known: dict[tuple[str, int], str] = {}
    registry = er.async_get(coordinator.hass)

    @callback
    def _async_add_new() -> None:
        data = coordinator.data
        current = {(MONITOR_URL, i) for i in data.urls} | {
            (MONITOR_HEARTBEAT, i) for i in data.heartbeats
        }
        # Забываем монитор, когда его сущности ушли из реестра вместе с устройством
        # (пропал из двух опросов): вернётся — сущности добавятся заново.
        for key, unique_id in list(known.items()):
            if registry.async_get_entity_id(platform, DOMAIN, unique_id) is None:
                del known[key]
        new: list[Entity] = []
        for kind, monitor_id in sorted(current - known.keys()):
            source = data.urls if kind == MONITOR_URL else data.heartbeats
            entities = build(kind, monitor_id, source[monitor_id])
            new.extend(entities)
            known[(kind, monitor_id)] = str(entities[0].unique_id)
        if new:
            async_add_entities(new)

    _async_add_new()
    return coordinator.async_add_listener(_async_add_new)
