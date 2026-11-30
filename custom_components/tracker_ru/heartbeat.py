"""Heartbeat: пинги Home Assistant в монитор Tracker.ru."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
import logging
import re

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    __version__ as ha_version,
)
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.template import Template
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from . import issues
from .const import (
    CONF_INTERVAL,
    CONF_MESSAGE,
    CONF_PING_TOKEN,
    DOMAIN,
    HEARTBEAT_BASE_URL,
    MESSAGE_MAX_LENGTH,
    PING_RETRY_DELAY,
    PING_TIMEOUT,
)

_LOGGER = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[0-9a-f]{32}")
_PING_URL_RE = re.compile(r"https?://hb\.tracker\.ru/ping/([0-9a-f]{32})/?")
# Сервер HTML-экранирует эти символы, и каждый съедает до 6 из 64 символов.
_FORBIDDEN_CHARS = str.maketrans("", "", "<>&\"'")


class PingResult(StrEnum):
    """Итог одного пинга."""

    OK = "ok"
    NOT_FOUND = "not_found"
    UNAUTHORIZED = "unauthorized"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


def parse_ping_token(value: str) -> str | None:
    """Достать ping-токен из Ping URL или голого токена."""
    value = value.strip().lower()
    if _TOKEN_RE.fullmatch(value):
        return value
    if match := _PING_URL_RE.fullmatch(value):
        return match.group(1)
    return None


def mask_token(token: str) -> str:
    """Замаскировать токен для логов и заголовков: первые 4 символа."""
    return f"{token[:4]}…"


def sanitize_message(text: str) -> str:
    """Убрать экранируемые сервером символы и обрезать до 64 символов."""
    return text.translate(_FORBIDDEN_CHARS).strip()[:MESSAGE_MAX_LENGTH].rstrip()


async def async_user_agent(hass: HomeAssistant) -> str:
    """User-Agent пингов: по нему считаются установки интеграции."""
    integration = await async_get_integration(hass, DOMAIN)
    return f"HomeAssistant-TrackerRu/{integration.version} HomeAssistant/{ha_version}"


def _classify(status: int) -> PingResult:
    if status == 200:
        return PingResult.OK
    if status == 404:
        return PingResult.NOT_FOUND
    if status == 401:
        return PingResult.UNAUTHORIZED
    if status == 429:
        return PingResult.RATE_LIMITED
    if status >= 500:
        return PingResult.UNAVAILABLE
    return PingResult.FAILED


async def async_send_ping(
    session: aiohttp.ClientSession,
    token: str,
    message: str | None,
    user_agent: str,
) -> PingResult:
    """Отправить POST-пинг. URL с токеном в логи не попадает."""
    try:
        async with session.post(
            f"{HEARTBEAT_BASE_URL}/ping/{token}",
            data={"message": message} if message else None,
            headers={"User-Agent": user_agent},
            timeout=aiohttp.ClientTimeout(total=PING_TIMEOUT),
            allow_redirects=False,
        ) as resp:
            status = resp.status
    except (aiohttp.ClientError, TimeoutError) as err:
        _LOGGER.debug("Пинг %s: ошибка сети %s", mask_token(token), type(err).__name__)
        return PingResult.UNAVAILABLE
    _LOGGER.debug("Пинг %s: HTTP %s", mask_token(token), status)
    return _classify(status)


class HeartbeatPinger:
    """Периодический пинг монитора с одним повтором при сбое сервера."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, user_agent: str):
        """Подготовить пингер из config entry."""
        self.hass = hass
        self.entry = entry
        self._token: str = entry.data[CONF_PING_TOKEN]
        self._interval = timedelta(seconds=entry.options[CONF_INTERVAL])
        template = entry.options.get(CONF_MESSAGE)
        self._template = Template(template, hass) if template else None
        self._user_agent = user_agent
        self._session = async_get_clientsession(hass)
        self._busy = False
        self._stopped = False
        self._cancel_retry: CALLBACK_TYPE | None = None
        self._message_warned = False
        self._listeners: list[CALLBACK_TYPE] = []
        self.reachable: bool | None = None
        self.last_ping: datetime | None = None
        self.last_result: PingResult | None = None

    @property
    def masked_token(self) -> str:
        """Токен для логов."""
        return mask_token(self._token)

    @callback
    def async_add_listener(self, update_callback: CALLBACK_TYPE) -> Callable[[], None]:
        """Подписать сущность на изменения состояния."""
        self._listeners.append(update_callback)
        return partial(self._listeners.remove, update_callback)

    @callback
    def async_start(self) -> None:
        """Пинговать сразу и затем по интервалу."""
        self.entry.async_on_unload(
            async_track_time_interval(
                self.hass,
                self._async_tick,
                self._interval,
                name=f"{DOMAIN} heartbeat",
                cancel_on_shutdown=True,
            )
        )
        self.entry.async_on_unload(self._async_stop)
        self.entry.async_create_background_task(
            self.hass, self._async_tick(), f"{DOMAIN} first ping"
        )

    @callback
    def _async_stop(self) -> None:
        # Ответ пинга, пришедший после выгрузки entry, не создаёт repair-issue.
        self._stopped = True
        if self._cancel_retry is not None:
            self._cancel_retry()
            self._cancel_retry = None

    async def _async_tick(self, _now: datetime | None = None) -> None:
        if self._busy:
            _LOGGER.debug(
                "Пинг %s: предыдущий ещё в работе, тик пропущен", self.masked_token
            )
            return
        await self._async_attempt(self._render_message(), retry=True)

    async def _async_attempt(self, message: str | None, *, retry: bool) -> None:
        self._busy = True
        retry_scheduled = False
        try:
            result = await async_send_ping(
                self._session, self._token, message, self._user_agent
            )
            if result is PingResult.UNAVAILABLE and retry:
                _LOGGER.debug(
                    "Пинг %s: повтор через %s с", self.masked_token, PING_RETRY_DELAY
                )
                self._cancel_retry = async_call_later(
                    self.hass,
                    PING_RETRY_DELAY,
                    HassJob(
                        partial(self._async_retry, message), cancel_on_shutdown=True
                    ),
                )
                retry_scheduled = True
                return
            self._apply(result)
        finally:
            if not retry_scheduled:
                self._busy = False

    async def _async_retry(self, message: str | None, _now: datetime) -> None:
        self._cancel_retry = None
        await self._async_attempt(message, retry=False)

    async def async_ping_now(self, message: str | None) -> PingResult:
        """Внеплановый пинг из сервиса: одна попытка, без повтора."""
        if self._busy:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="ping_in_progress"
            )
        text = self._render_message() if message is None else sanitize_message(message)
        self._busy = True
        try:
            result = await async_send_ping(
                self._session, self._token, text or None, self._user_agent
            )
            self._apply(result)
        finally:
            self._busy = False
        return result

    def _render_message(self) -> str | None:
        """Сообщение пинга; любой сбой — пинг уходит без сообщения, тик не падает."""
        try:
            return self._render_template()
        except Exception as err:  # noqa: BLE001 — пинг важнее сообщения
            self._warn_message("сбой подготовки сообщения", repr(err))
            return None

    def _render_template(self) -> str | None:
        """Отрисовать шаблон строкой; при ошибке шаблона — None."""
        if self._template is None:
            return None
        # parse_result=False: "21.5" и "True" остаются строками, а не float/bool.
        info = self._template.async_render_to_info(parse_result=False)
        try:
            text = info.result()
        except TemplateError as err:
            self._warn_message("ошибка шаблона", err)
            return None
        bad = sorted(
            entity_id
            for entity_id in info.entities
            if (state := self.hass.states.get(entity_id)) is None
            or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
        )
        if bad:
            self._warn_message("недоступны сущности", ", ".join(bad))
            return None
        message = sanitize_message(text) or None
        self._message_warned = False
        return message

    def _warn_message(self, reason: str, detail: object) -> None:
        # Warning один раз на серию сбоев, дальше debug — без спама каждый тик.
        level = logging.DEBUG if self._message_warned else logging.WARNING
        self._message_warned = True
        _LOGGER.log(
            level,
            "Пинг %s уйдёт без сообщения, %s: %s",
            self.masked_token,
            reason,
            detail,
        )

    @callback
    def _apply(self, result: PingResult) -> None:
        if self._stopped:
            return
        if result is PingResult.RATE_LIMITED:
            _LOGGER.warning(
                "Пинг %s: Tracker.ru ограничил частоту (429), тик пропущен",
                self.masked_token,
            )
            return
        self.last_result = result
        self.reachable = result is PingResult.OK
        if result is PingResult.OK:
            self.last_ping = dt_util.utcnow()
            issues.async_delete(self.hass, issues.MONITOR_NOT_FOUND, self.entry)
            issues.async_delete(self.hass, issues.NEEDS_SECRET, self.entry)
        elif result is PingResult.NOT_FOUND:
            issues.async_create(self.hass, issues.MONITOR_NOT_FOUND, self.entry)
        elif result is PingResult.UNAUTHORIZED:
            issues.async_create(self.hass, issues.NEEDS_SECRET, self.entry)
        else:
            _LOGGER.debug("Пинг %s не доставлен: %s", self.masked_token, result)
        for update_callback in list(self._listeners):
            update_callback()
