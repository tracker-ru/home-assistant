"""Сервисы Tracker.ru."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, service

from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_MESSAGE,
    CONF_KIND,
    DOMAIN,
    KIND_HEARTBEAT,
    SERVICE_PING,
)
from .heartbeat import HeartbeatPinger, PingResult

PING_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_MESSAGE): cv.string,
    }
)


async def _async_ping(call: ServiceCall) -> None:
    entry = service.async_get_config_entry(
        call.hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY_ID]
    )
    if entry.data[CONF_KIND] != KIND_HEARTBEAT:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="not_heartbeat_entry"
        )
    pinger: HeartbeatPinger = entry.runtime_data
    result = await pinger.async_ping_now(call.data.get(ATTR_MESSAGE))
    if result is not PingResult.OK:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key=f"ping_{result}"
        )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Зарегистрировать сервисы домена."""
    hass.services.async_register(DOMAIN, SERVICE_PING, _async_ping, PING_SCHEMA)
