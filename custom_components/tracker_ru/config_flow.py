"""Config flow интеграции Tracker.ru."""

from __future__ import annotations

import hashlib
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TemplateSelector,
    TextSelector,
)

from .const import (
    CONF_INTERVAL,
    CONF_KIND,
    CONF_MESSAGE,
    CONF_PING_TOKEN,
    CONF_PING_URL,
    DEFAULT_PING_INTERVAL,
    DOMAIN,
    KIND_HEARTBEAT,
    MAX_PING_INTERVAL,
    MIN_PING_INTERVAL,
)
from .heartbeat import (
    PingResult,
    async_send_ping,
    async_user_agent,
    mask_token,
    parse_ping_token,
)

_PING_ERRORS: dict[PingResult, str] = {
    PingResult.NOT_FOUND: "monitor_not_found",
    PingResult.UNAUTHORIZED: "needs_secret",
    PingResult.RATE_LIMITED: "rate_limited",
}


def _interval_selector() -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=MIN_PING_INTERVAL,
            max=MAX_PING_INTERVAL,
            step=1,
            mode=NumberSelectorMode.BOX,
            unit_of_measurement="s",
        )
    )


def _heartbeat_options_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_INTERVAL,
                default=defaults.get(CONF_INTERVAL, DEFAULT_PING_INTERVAL),
            ): _interval_selector(),
            vol.Optional(
                CONF_MESSAGE,
                description={"suggested_value": defaults.get(CONF_MESSAGE)},
            ): TemplateSelector(),
        }
    )


def _normalize_heartbeat_options(user_input: dict[str, Any]) -> dict[str, Any]:
    """Опции heartbeat в хранимом виде; синтаксис шаблона проверил селектор."""
    return {
        CONF_INTERVAL: int(user_input[CONF_INTERVAL]),
        CONF_MESSAGE: (user_input.get(CONF_MESSAGE) or "").strip(),
    }


class TrackerRuConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow Tracker.ru: меню режимов, у каждого режима своя entry."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options flow по типу entry."""
        return HeartbeatOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Выбор режима."""
        return self.async_show_menu(step_id="user", menu_options=[KIND_HEARTBEAT])

    async def async_step_heartbeat(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Heartbeat: Ping URL, интервал, шаблон сообщения и тестовый пинг."""
        errors: dict[str, str] = {}
        if user_input is not None:
            options = _normalize_heartbeat_options(user_input)
            token = parse_ping_token(user_input[CONF_PING_URL])
            if token is None:
                errors[CONF_PING_URL] = "invalid_ping_url"
            else:
                await self.async_set_unique_id(
                    hashlib.sha256(token.encode()).hexdigest()[:16]
                )
                self._abort_if_unique_id_configured()
                result = await async_send_ping(
                    async_get_clientsession(self.hass),
                    token,
                    None,
                    await async_user_agent(self.hass),
                )
                if result is PingResult.OK:
                    return self.async_create_entry(
                        title=f"Heartbeat {mask_token(token)}",
                        data={CONF_KIND: KIND_HEARTBEAT, CONF_PING_TOKEN: token},
                        options=options,
                    )
                errors["base"] = _PING_ERRORS.get(result, "cannot_connect")

        schema = vol.Schema({vol.Required(CONF_PING_URL): TextSelector()}).extend(
            _heartbeat_options_schema(user_input or {}).schema
        )
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(
                schema, {CONF_PING_URL: user_input[CONF_PING_URL]}
            )
        return self.async_show_form(
            step_id="heartbeat", data_schema=schema, errors=errors
        )


class HeartbeatOptionsFlow(OptionsFlowWithReload):
    """Опции heartbeat: интервал и шаблон сообщения."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Форма опций."""
        if user_input is not None:
            return self.async_create_entry(
                data=_normalize_heartbeat_options(user_input)
            )
        return self.async_show_form(
            step_id="init",
            data_schema=_heartbeat_options_schema(dict(self.config_entry.options)),
        )
