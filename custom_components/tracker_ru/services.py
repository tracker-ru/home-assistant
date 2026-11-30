"""Сервисы Tracker.ru."""

from __future__ import annotations

import asyncio
from functools import partial

import voluptuous as vol

from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    service,
)
from homeassistant.util.hass_dict import HassKey

from .api import TrackerApiError, TrackerAuthError, TrackerForbiddenError
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_MESSAGE,
    CONF_KIND,
    DOMAIN,
    KIND_API,
    KIND_HEARTBEAT,
    SERVICE_PAUSE_MONITOR,
    SERVICE_PING,
    SERVICE_RESUME_MONITOR,
)
from .coordinator import TrackerCoordinator
from .entity import MONITOR_HEARTBEAT, parse_monitor_identifier
from .heartbeat import HeartbeatPinger, PingResult

PING_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_MESSAGE): cv.string,
    }
)
MONITOR_SCHEMA = vol.Schema({vol.Required(ATTR_DEVICE_ID): cv.string})
TOGGLE_LOCKS: HassKey[dict[tuple[str, int], asyncio.Lock]] = HassKey(
    f"{DOMAIN}_toggle_locks"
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


def _validation_error(key: str) -> ServiceValidationError:
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)


def _api_error(err: TrackerApiError, *, write: bool) -> HomeAssistantError:
    """Перевести ошибку API в понятную ошибку сервиса."""
    if isinstance(err, TrackerForbiddenError):
        if err.code == "missing_ability":
            key = "missing_urls_write" if write else "missing_ability"
        elif err.code == "requires_pro":
            key = "requires_pro"
        else:
            # 403 без code: политика update (например, расшаренный монитор).
            key = "no_monitor_permission"
        return HomeAssistantError(translation_domain=DOMAIN, translation_key=key)
    if isinstance(err, TrackerAuthError):
        return HomeAssistantError(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        )
    if err.code == "plan_limit_reached":
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="plan_limit",
            translation_placeholders={"message": err.message or ""},
        )
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="api_error",
        translation_placeholders={"error": str(err)},
    )


def _resolve_url_monitor(
    hass: HomeAssistant, device_id: str
) -> tuple[TrackerCoordinator, int]:
    """Найти координатор API-entry и id URL-монитора по устройству."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise _validation_error("not_monitor_device")
    parsed = next(
        (
            parsed
            for domain, identifier in device.identifiers
            if domain == DOMAIN
            and (parsed := parse_monitor_identifier(identifier)) is not None
        ),
        None,
    )
    if parsed is None:
        raise _validation_error("not_monitor_device")
    entry_unique_id, kind, monitor_id = parsed
    if kind == MONITOR_HEARTBEAT:
        raise _validation_error("heartbeat_pause_unsupported")
    entry = next(
        (
            entry
            for entry in hass.config_entries.async_loaded_entries(DOMAIN)
            if entry.unique_id == entry_unique_id and entry.data[CONF_KIND] == KIND_API
        ),
        None,
    )
    if entry is None:
        raise _validation_error("api_entry_not_loaded")
    return entry.runtime_data, monitor_id


def _toggle_lock(
    hass: HomeAssistant, coordinator: TrackerCoordinator, url_id: int
) -> asyncio.Lock:
    """Один lock на монитор entry: toggle неидемпотентен."""
    locks = hass.data.setdefault(TOGGLE_LOCKS, {})
    return locks.setdefault((coordinator.config_entry.entry_id, url_id), asyncio.Lock())


async def _async_set_active(active: bool, call: ServiceCall) -> None:
    """Пауза/возобновление URL-монитора: свежий GET, toggle только при отличии.

    GET и toggle под одним lock: иначе два одновременных вызова увидят одно
    состояние и сделают два toggle — монитор вернётся в исходное.
    """
    coordinator, url_id = _resolve_url_monitor(call.hass, call.data[ATTR_DEVICE_ID])
    async with _toggle_lock(call.hass, coordinator, url_id):
        try:
            url = await coordinator.client.async_get_url(url_id)
        except TrackerApiError as err:
            raise _api_error(err, write=False) from err
        if bool(url.get("active")) == active:
            return
        try:
            await coordinator.client.async_toggle_url(url_id)
        except TrackerApiError as err:
            raise _api_error(err, write=True) from err
    await coordinator.async_request_refresh()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Зарегистрировать сервисы домена."""
    hass.services.async_register(DOMAIN, SERVICE_PING, _async_ping, PING_SCHEMA)
    # Пауза меняет монитор в аккаунте Tracker.ru — только администраторам HA.
    service.async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_PAUSE_MONITOR,
        partial(_async_set_active, False),
        MONITOR_SCHEMA,
    )
    service.async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_RESUME_MONITOR,
        partial(_async_set_active, True),
        MONITOR_SCHEMA,
    )
