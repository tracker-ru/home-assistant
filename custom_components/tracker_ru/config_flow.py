"""Config flow интеграции Tracker.ru."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import re
from typing import Any

import voluptuous as vol

from homeassistant.components import webhook
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TemplateSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    TrackerApiClient,
    TrackerApiError,
    TrackerAuthError,
    TrackerForbiddenError,
    TrackerRateLimitError,
    parse_token_id,
)
from .const import (
    CONF_API_TOKEN,
    CONF_CLOUDHOOK,
    CONF_INTERVAL,
    CONF_KIND,
    CONF_MESSAGE,
    CONF_PING_TOKEN,
    CONF_PING_URL,
    CONF_SCAN_INTERVAL,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    DEFAULT_PING_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    KIND_API,
    KIND_HEARTBEAT,
    KIND_WEBHOOK,
    MAX_PING_INTERVAL,
    MAX_SCAN_INTERVAL,
    MIN_PING_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .heartbeat import (
    PingResult,
    async_send_ping,
    async_user_agent,
    mask_token,
    parse_ping_token,
)
from .webhook import (
    CloudNotConnectedError,
    NoExternalHttpsError,
    async_delete_cloudhook_id,
    async_webhook_url,
)

_PING_ERRORS: dict[PingResult, str] = {
    PingResult.NOT_FOUND: "monitor_not_found",
    PingResult.UNAUTHORIZED: "needs_secret",
    PingResult.RATE_LIMITED: "rate_limited",
}


_WEBHOOK_SECRET_RE = re.compile(r"[0-9a-f]{64}")
_SECRET_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_WEBHOOK_SECRET): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    }
)

_TOKEN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_TOKEN): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    }
)


def _interval_selector(minimum: int, maximum: int) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=1,
            mode=NumberSelectorMode.BOX,
            unit_of_measurement="s",
        )
    )


def _api_options_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): _interval_selector(MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL)
        }
    )


async def _async_check_api_token(
    hass: HomeAssistant, token: str
) -> tuple[str | None, dict[str, str]]:
    """Проверить PAT пробой; вернуть token_id и ошибки формы."""
    token_id = parse_token_id(token)
    if token_id is None:
        return None, {CONF_API_TOKEN: "invalid_token"}
    client = TrackerApiClient(
        async_get_clientsession(hass), token.strip(), await async_user_agent(hass)
    )
    try:
        await client.async_probe()
    except TrackerAuthError:
        error = "invalid_auth"
    except TrackerForbiddenError as err:
        error = (
            err.code if err.code in ("requires_pro", "missing_ability") else "forbidden"
        )
    except TrackerRateLimitError:
        error = "rate_limited"
    except TrackerApiError:
        error = "cannot_connect"
    else:
        return token_id, {}
    return token_id, {"base": error}


def _heartbeat_options_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_INTERVAL,
                default=defaults.get(CONF_INTERVAL, DEFAULT_PING_INTERVAL),
            ): _interval_selector(MIN_PING_INTERVAL, MAX_PING_INTERVAL),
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


def _parse_secret(value: str) -> str | None:
    """Секрет вебхука Tracker.ru — 64 hex-символа."""
    secret = value.strip().lower()
    return secret if _WEBHOOK_SECRET_RE.fullmatch(secret) else None


class TrackerRuConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow Tracker.ru: меню режимов, у каждого режима своя entry."""

    VERSION = 1

    def __init__(self) -> None:
        """Состояние шага вебхука между показами формы."""
        self._webhook: tuple[str, str, bool] | None = None
        self._webhook_created = False

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Опции есть у heartbeat и API; у вебхука — только reconfigure."""
        return config_entry.data[CONF_KIND] != KIND_WEBHOOK

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options flow по типу entry."""
        if config_entry.data[CONF_KIND] == KIND_API:
            return ApiOptionsFlow()
        return HeartbeatOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Выбор режима."""
        return self.async_show_menu(
            step_id="user", menu_options=[KIND_HEARTBEAT, KIND_API, KIND_WEBHOOK]
        )

    async def async_step_webhook(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Вебхук: показать адрес и принять секрет из кабинета."""
        if self._webhook is None:
            webhook_id = webhook.async_generate_id()
            try:
                url, cloudhook = await async_webhook_url(self.hass, webhook_id)
            except NoExternalHttpsError:
                return self.async_abort(reason="no_external_https")
            except CloudNotConnectedError:
                return self.async_abort(reason="cloud_not_connected")
            self._webhook = (webhook_id, url, cloudhook)
        webhook_id, url, cloudhook = self._webhook

        errors: dict[str, str] = {}
        if user_input is not None:
            secret = _parse_secret(user_input[CONF_WEBHOOK_SECRET])
            if secret is None:
                errors[CONF_WEBHOOK_SECRET] = "invalid_secret"
            else:
                self._webhook_created = True
                return self.async_create_entry(
                    title="Tracker.ru Webhook",
                    data={
                        CONF_KIND: KIND_WEBHOOK,
                        CONF_WEBHOOK_ID: webhook_id,
                        CONF_WEBHOOK_SECRET: secret,
                        CONF_CLOUDHOOK: cloudhook,
                    },
                )
        return self.async_show_form(
            step_id="webhook",
            data_schema=_SECRET_SCHEMA,
            errors=errors,
            description_placeholders={"webhook_url": url},
        )

    @callback
    def async_remove(self) -> None:
        """Брошенный на шаге вебхука flow не оставляет cloudhook в Nabu Casa."""
        if self._webhook is None or self._webhook_created or not self._webhook[2]:
            return
        self.hass.async_create_background_task(
            async_delete_cloudhook_id(self.hass, self._webhook[0]),
            f"{DOMAIN} delete cloudhook",
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Вебхук: заменить секрет после перевыпуска в кабинете."""
        entry = self._get_reconfigure_entry()
        if entry.data[CONF_KIND] != KIND_WEBHOOK:
            return self.async_abort(reason="reconfigure_unsupported")
        try:
            url, _ = await async_webhook_url(
                self.hass,
                entry.data[CONF_WEBHOOK_ID],
                cloudhook=entry.data[CONF_CLOUDHOOK],
            )
        except NoExternalHttpsError:
            return self.async_abort(reason="no_external_https")
        except CloudNotConnectedError:
            return self.async_abort(reason="cloud_not_connected")

        errors: dict[str, str] = {}
        if user_input is not None:
            secret = _parse_secret(user_input[CONF_WEBHOOK_SECRET])
            if secret is None:
                errors[CONF_WEBHOOK_SECRET] = "invalid_secret"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_WEBHOOK_SECRET: secret}
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_SECRET_SCHEMA,
            errors=errors,
            description_placeholders={"webhook_url": url},
        )

    async def async_step_api(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Принять токен API (Pro) с правами urls:read и heartbeats:read."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_API_TOKEN].strip()
            token_id, errors = await _async_check_api_token(self.hass, token)
            if not errors:
                await self.async_set_unique_id(token_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Tracker.ru API",
                    data={CONF_KIND: KIND_API, CONF_API_TOKEN: token},
                    options={CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL},
                )
        return self.async_show_form(
            step_id="api", data_schema=_TOKEN_SCHEMA, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Токен отозван — попросить новый."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Новый токен заменяет старый в data; unique_id не меняется."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_API_TOKEN].strip()
            _, errors = await _async_check_api_token(self.hass, token)
            if not errors:
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(), data_updates={CONF_API_TOKEN: token}
                )
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=_TOKEN_SCHEMA, errors=errors
        )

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
        """Точка входа options flow."""
        return await self.async_step_heartbeat()

    async def async_step_heartbeat(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Форма опций heartbeat."""
        if user_input is not None:
            return self.async_create_entry(
                data=_normalize_heartbeat_options(user_input)
            )
        return self.async_show_form(
            step_id="heartbeat",
            data_schema=_heartbeat_options_schema(dict(self.config_entry.options)),
        )


class ApiOptionsFlow(OptionsFlowWithReload):
    """Опции API: интервал опроса."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Точка входа options flow."""
        return await self.async_step_api()

    async def async_step_api(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Форма опций API."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL])}
            )
        return self.async_show_form(
            step_id="api", data_schema=_api_options_schema(self.config_entry.options)
        )
