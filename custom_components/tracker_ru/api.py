"""Клиент публичного API Tracker.ru (тариф Pro)."""

from __future__ import annotations

import logging
import re
from typing import Any

import aiohttp

from .const import API_BASE_URL, API_PER_PAGE, API_TIMEOUT

_LOGGER = logging.getLogger(__name__)

_PAT_RE = re.compile(r"(\d+)\|\S+")


def parse_token_id(token: str) -> str | None:
    """ID токена Sanctum — часть до «|»; None, если формат не PAT."""
    if match := _PAT_RE.fullmatch(token.strip()):
        return match.group(1)
    return None


class TrackerApiError(Exception):
    """Ошибка API. В тексте нет URL и токена."""

    def __init__(
        self, status: int | None, code: str | None = None, message: str | None = None
    ) -> None:
        """Сохранить статус, машинный код и текст сервера."""
        super().__init__(f"HTTP {status}, code={code}")
        self.status = status
        self.code = code
        self.message = message


class TrackerAuthError(TrackerApiError):
    """401: токен отозван или неверен."""


class TrackerForbiddenError(TrackerApiError):
    """403: нет Pro (`requires_pro`), нет права (`missing_ability`) или политики."""


class TrackerRateLimitError(TrackerApiError):
    """429: превышен лимит API."""

    def __init__(self, retry_after: float | None) -> None:
        """Запомнить Retry-After в секундах."""
        super().__init__(429)
        self.retry_after = retry_after


class TrackerConnectionError(TrackerApiError):
    """Сеть, таймаут или неразборчивый ответ."""


def _retry_after(value: str | None) -> float | None:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


class TrackerApiClient:
    """Bearer-клиент: `Accept: application/json` в каждом запросе, без редиректов."""

    def __init__(
        self, session: aiohttp.ClientSession, token: str, user_agent: str
    ) -> None:
        """Подготовить клиента."""
        self._session = session
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": user_agent,
        }

    async def _request(
        self, method: str, path: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        try:
            async with self._session.request(
                method,
                f"{API_BASE_URL}{path}",
                params=params,
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=API_TIMEOUT),
                allow_redirects=False,
            ) as resp:
                _LOGGER.debug("API %s %s → %s", method, path, resp.status)
                if resp.status == 429:
                    raise TrackerRateLimitError(
                        _retry_after(resp.headers.get("Retry-After"))
                    )
                body = await self._json(resp)
                if resp.status < 300:
                    return body
                code = body.get("code") or body.get("error")
                message = body.get("message")
                if resp.status == 401:
                    raise TrackerAuthError(401, code, message)
                if resp.status == 403:
                    raise TrackerForbiddenError(403, code, message)
                raise TrackerApiError(resp.status, code, message)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise TrackerConnectionError(None, type(err).__name__) from err

    @staticmethod
    async def _json(resp: aiohttp.ClientResponse) -> dict[str, Any]:
        try:
            body = await resp.json(content_type=None)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            if resp.status < 300:
                raise TrackerConnectionError(resp.status, "invalid_response")
            return {}
        return body

    async def async_list(self, resource: str) -> list[dict[str, Any]]:
        """Все записи ресурса с обходом `meta.last_page`."""
        items: list[dict[str, Any]] = []
        page = 1
        while True:
            body = await self._request(
                "GET", f"/api/{resource}", {"per_page": API_PER_PAGE, "page": page}
            )
            items.extend(body.get("data") or [])
            last_page = (body.get("meta") or {}).get("last_page") or 1
            if page >= last_page:
                return items
            page += 1

    async def async_probe(self) -> None:
        """Проверить тариф и права: по одной записи URL и heartbeat."""
        await self._request("GET", "/api/urls", {"per_page": 1})
        await self._request("GET", "/api/heartbeats", {"per_page": 1})

    async def async_get_url(self, url_id: int) -> dict[str, Any]:
        """Свежее состояние URL-монитора."""
        return (await self._request("GET", f"/api/urls/{url_id}"))["data"]

    async def async_toggle_url(self, url_id: int) -> None:
        """Инвертировать `active` URL-монитора (неидемпотентно)."""
        await self._request("POST", f"/api/urls/{url_id}/toggle")
