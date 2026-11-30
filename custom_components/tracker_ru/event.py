"""Event-сущность вебхуков Tracker.ru."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import WEBHOOK_EVENT_TYPES
from .entity import WebhookEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Добавить event-сущность вебхук-entry."""
    async_add_entities([TrackerEventEntity(entry.runtime_data, "events")])


class TrackerEventEntity(WebhookEntity, EventEntity):
    """«События»: url.down/recovery, ssl.*, apdex.*, test; атрибуты — payload."""

    _attr_event_types = list(WEBHOOK_EVENT_TYPES)

    @callback
    def _async_event(self, payload: dict[str, Any]) -> None:
        self._trigger_event(
            payload["event"], {k: v for k, v in payload.items() if k != "event"}
        )
        self.async_write_ha_state()
