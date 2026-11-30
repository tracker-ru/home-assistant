"""Diagnostics Tracker.ru: без токенов, секретов и webhook_id."""

from __future__ import annotations

from typing import Any

from yarl import URL

from homeassistant.components.diagnostics import REDACTED, async_redact_data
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
    # Тексты ошибок и ключевое слово могут цитировать содержимое приватной страницы.
    "error_status",
    "expected_keyword",
}


def _host_only(value: Any) -> str | None:
    """Адрес монитора без логина, пути, query и fragment: `https://host`.

    Диагностику выкладывают в публичные issue, а в URL бывают креды, токены
    в query и приватные пути. У TCP-монитора в `url` голый хост — он и остаётся.
    """
    if not isinstance(value, str):
        return None
    try:
        url = URL(value)
        if url.absolute:
            return str(URL.build(scheme=url.scheme, host=url.host or ""))
        return URL("//" + value).host
    except ValueError:
        return None


def _url_monitor(monitor: dict[str, Any]) -> dict[str, Any]:
    return async_redact_data(monitor, TO_REDACT) | {
        "url": _host_only(monitor.get("url"))
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Состояние entry для отчёта об ошибке."""
    result: dict[str, Any] = {"entry": async_redact_data(entry.as_dict(), TO_REDACT)}
    kind = entry.data[CONF_KIND]
    if kind == KIND_HEARTBEAT:
        # В авто-имени «Heartbeat xxxx…» — начало ping-токена.
        result["entry"]["title"] = REDACTED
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
            "urls": [_url_monitor(url) for url in coordinator.data.urls.values()],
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
