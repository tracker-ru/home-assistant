"""Diagnostics Tracker.ru: без токенов, секретов и webhook_id."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_API_TOKEN,
    CONF_CLOUDHOOK,
    CONF_KIND,
    CONF_PING_TOKEN,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    KIND_API,
    KIND_HEARTBEAT,
)

TO_REDACT = {
    CONF_PING_TOKEN,
    CONF_API_TOKEN,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    # HeartbeatResource: после W1 read-токену не приходят, redaction — страховка.
    "token",
    "ping_url",
    # UrlResource: логин basic auth и имена заголовков владельца.
    "basic_auth_user",
    "custom_headers",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Состояние entry для отчёта об ошибке."""
    result: dict[str, Any] = {"entry": async_redact_data(entry.as_dict(), TO_REDACT)}
    kind = entry.data[CONF_KIND]
    if kind == KIND_HEARTBEAT:
        pinger = entry.runtime_data
        result["heartbeat"] = {
            "reachable": pinger.reachable,
            "last_ping": pinger.last_ping,
            "last_result": pinger.last_result,
        }
    elif kind == KIND_API:
        coordinator = entry.runtime_data
        result["api"] = {
            "last_update_success": coordinator.last_update_success,
            "last_exception": repr(coordinator.last_exception),
            "urls": async_redact_data(list(coordinator.data.urls.values()), TO_REDACT),
            "heartbeats": async_redact_data(
                list(coordinator.data.heartbeats.values()), TO_REDACT
            ),
        }
    else:
        result["webhook"] = {
            "cloudhook": entry.data[CONF_CLOUDHOOK],
            "last_received": entry.runtime_data.last_received,
        }
    return result
