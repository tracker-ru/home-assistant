"""Приём вебхуков Tracker.ru: HMAC по сырому телу, событие в HA."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
import hashlib
import hmac
from http import HTTPStatus
import json
import logging
from typing import Any

from aiohttp.web import Request, Response

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.util import dt as dt_util

from . import issues
from .const import (
    CONF_CLOUDHOOK,
    CONF_KIND,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    DOMAIN,
    EVENT_TRACKER_RU,
    KIND_API,
    WEBHOOK_EVENT_TYPES,
    WEBHOOK_MAX_AGE,
    WEBHOOK_MAX_BODY,
)

_LOGGER = logging.getLogger(__name__)

SIGNATURE_HEADER = "X-Tracker-Signature"
WARNING_INTERVAL = timedelta(minutes=10)
# Отпечатков принятых тел в памяти: ретраи одного события приходят в пределах минут.
DEDUP_MAX_SIZE = 256


class NoExternalHttpsError(Exception):
    """У Home Assistant нет внешнего HTTPS-адреса."""


class CloudNotConnectedError(Exception):
    """Подписка Nabu Casa есть, но облако не подключено."""


def _cloud_active(hass: HomeAssistant) -> bool:
    if "cloud" not in hass.config.components:
        return False
    from homeassistant.components import cloud  # noqa: PLC0415 — cloud опционален

    return cloud.async_active_subscription(hass)


async def async_webhook_url(
    hass: HomeAssistant, webhook_id: str, *, cloudhook: bool | None = None
) -> tuple[str, bool]:
    """Адрес вебхука: cloudhook при Nabu Casa, иначе внешний HTTPS.

    `cloudhook=None` — выбрать по наличию подписки. Возвращает (url, cloudhook).
    Без внешнего HTTPS — NoExternalHttpsError, облако не на связи —
    CloudNotConnectedError.
    """
    if cloudhook is None:
        cloudhook = _cloud_active(hass)
    if cloudhook:
        if "cloud" not in hass.config.components:
            raise CloudNotConnectedError
        from homeassistant.components import cloud  # noqa: PLC0415

        if not cloud.async_is_connected(hass):
            raise CloudNotConnectedError
        return await cloud.async_get_or_create_cloudhook(hass, webhook_id), True
    try:
        url = webhook.async_generate_url(
            hass, webhook_id, allow_internal=False, prefer_external=True
        )
    except NoURLAvailableError as err:
        raise NoExternalHttpsError from err
    if not url.startswith("https://"):
        raise NoExternalHttpsError
    return url, False


async def async_delete_cloudhook(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Удалить cloudhook удалённой entry."""
    if entry.data.get(CONF_CLOUDHOOK):
        await async_delete_cloudhook_id(hass, entry.data[CONF_WEBHOOK_ID])


async def async_delete_cloudhook_id(hass: HomeAssistant, webhook_id: str) -> None:
    """Удалить cloudhook по webhook_id."""
    if "cloud" not in hass.config.components:
        return
    from homeassistant.components import cloud  # noqa: PLC0415

    await cloud.async_delete_cloudhook(hass, webhook_id)


def signature_valid(secret: str, body: bytes, header: str) -> bool:
    """Сравнить `sha256=<hex>` с HMAC-SHA256 сырого тела за постоянное время."""
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode())


def _fresh_until(payload: dict[str, Any]) -> datetime | None:
    """До какого момента тело проходит проверку свежести; None — уже не проходит.

    `timestamp` из подписанного тела должен быть не дальше 15 минут от текущего
    времени.
    """
    value = payload.get("timestamp")
    sent = dt_util.parse_datetime(value) if isinstance(value, str) else None
    if sent is None or sent.tzinfo is None:
        return None
    if abs(dt_util.utcnow() - sent) > WEBHOOK_MAX_AGE:
        return None
    return sent + WEBHOOK_MAX_AGE


async def _read_body(request: Request) -> bytes | None:
    """Тело не больше 64 КБ; None — если больше."""
    # Cloudhook (Nabu Casa) передаёт MockRequest: без content_length, а content —
    # property, которая на каждый вызов отдаёт новый ридер с начала тела.
    if (getattr(request, "content_length", None) or 0) > WEBHOOK_MAX_BODY:
        return None
    reader = request.content
    body = b""
    while chunk := await reader.read(WEBHOOK_MAX_BODY + 1 - len(body)):
        body += chunk
        if len(body) > WEBHOOK_MAX_BODY:
            return None
    return body


class WebhookReceiver:
    """Приёмник вебхуков одной entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Подготовить приёмник."""
        self.hass = hass
        self.entry = entry
        self.last_received: datetime | None = None
        self._last_warning: datetime | None = None
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        # sha256 принятого тела → до какого момента его повтор прошёл бы проверку
        # свежести. Порядок вставки = порядок вытеснения при переполнении.
        self._seen: dict[str, datetime] = {}

    @callback
    def async_add_listener(
        self, listener: Callable[[dict[str, Any]], None]
    ) -> CALLBACK_TYPE:
        """Подписать сущность на принятые события."""
        self._listeners.append(listener)
        return partial(self._listeners.remove, listener)

    @callback
    def async_register(self) -> None:
        """Зарегистрировать webhook; снимается при выгрузке entry."""
        webhook_id = self.entry.data[CONF_WEBHOOK_ID]
        webhook.async_register(
            self.hass,
            DOMAIN,
            self.entry.title,
            webhook_id,
            self._async_handle,
            local_only=False,
            allowed_methods=("POST",),
        )
        self.entry.async_on_unload(
            partial(webhook.async_unregister, self.hass, webhook_id)
        )

    async def _async_handle(  # noqa: PLR0911 — по ответу на каждый шаг проверки
        self, hass: HomeAssistant, webhook_id: str, request: Request
    ) -> Response:
        body = await _read_body(request)
        if body is None:
            _LOGGER.warning("Вебхук «%s»: тело больше 64 КБ", self.entry.title)
            return Response(status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        header = request.headers.get(SIGNATURE_HEADER)
        if header is None:
            # Чужой запрос без подписи: не повод для repair — секрет не виноват.
            _LOGGER.debug("Вебхук «%s»: запрос без подписи", self.entry.title)
            return Response(status=HTTPStatus.UNAUTHORIZED)
        if not signature_valid(self.entry.data[CONF_WEBHOOK_SECRET], body, header):
            self._warn("Вебхук «%s»: подпись не сходится")
            issues.async_create(hass, issues.BAD_SIGNATURE, self.entry)
            return Response(status=HTTPStatus.UNAUTHORIZED)
        issues.async_delete(hass, issues.BAD_SIGNATURE, self.entry)
        try:
            payload = json.loads(body)
        except ValueError:
            return Response(status=HTTPStatus.BAD_REQUEST)
        if not isinstance(payload, dict) or payload.get("event") not in (
            WEBHOOK_EVENT_TYPES
        ):
            _LOGGER.debug("Вебхук «%s»: неизвестное событие", self.entry.title)
            return Response(status=HTTPStatus.OK)
        fresh_until = _fresh_until(payload)
        if fresh_until is None:
            # Повтор старого подписанного тела. 200, а не 4xx: Tracker.ru
            # повторяет любой не-2xx ответ и выжег бы лимит доставок.
            self._warn("Вебхук «%s»: событие старше 15 минут, пропущено")
            return Response(status=HTTPStatus.OK)
        if self._is_duplicate(hashlib.sha256(body).hexdigest(), fresh_until):
            # Ретрай Tracker.ru после потерянного ответа: то же тело байт в байт.
            _LOGGER.debug("Вебхук «%s»: повтор доставки, пропущен", self.entry.title)
            return Response(status=HTTPStatus.OK)
        # Отвечаем сразу, обработка — отдельной задачей (таймаут Tracker.ru 30 с).
        self.entry.async_create_background_task(
            hass, self._async_process(payload), f"{DOMAIN} webhook event"
        )
        return Response(status=HTTPStatus.OK)

    def _is_duplicate(self, digest: str, fresh_until: datetime) -> bool:
        """Тело уже принималось; иначе запомнить его до конца окна свежести."""
        now = dt_util.utcnow()
        for key in [key for key, until in self._seen.items() if until < now]:
            del self._seen[key]
        if digest in self._seen:
            return True
        if len(self._seen) >= DEDUP_MAX_SIZE:
            del self._seen[next(iter(self._seen))]
        self._seen[digest] = fresh_until
        return False

    def _warn(self, message: str) -> None:
        """Warning не чаще раза в 10 минут, остальное — debug."""
        now = dt_util.utcnow()
        if self._last_warning is None or now - self._last_warning >= WARNING_INTERVAL:
            self._last_warning = now
            _LOGGER.warning(message, self.entry.title)
        else:
            _LOGGER.debug(message, self.entry.title)

    async def _async_process(self, payload: dict[str, Any]) -> None:
        _LOGGER.debug("Вебхук «%s»: %s", self.entry.title, payload["event"])
        self.last_received = dt_util.utcnow()
        self.hass.bus.async_fire(
            EVENT_TRACKER_RU, {**payload, "entry_id": self.entry.entry_id}
        )
        for listener in list(self._listeners):
            listener(payload)
        await async_refresh_api_entries(self.hass, payload.get("url_id"))


async def async_refresh_api_entries(hass: HomeAssistant, url_id: Any) -> None:
    """Обновить API-entry, в данных которых есть этот url_id (debounce 10 с)."""
    if not isinstance(url_id, int):
        return
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if entry.data[CONF_KIND] != KIND_API:
            continue
        coordinator = entry.runtime_data
        if url_id in coordinator.data.urls:
            await coordinator.async_request_refresh()
