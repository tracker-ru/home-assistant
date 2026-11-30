"""Тесты клиента API и шага API в config flow."""

from __future__ import annotations

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tracker_ru.api import (
    TrackerApiClient,
    TrackerApiError,
    TrackerConnectionError,
    parse_token_id,
)
from custom_components.tracker_ru.const import (
    CONF_API_TOKEN,
    CONF_KIND,
    CONF_SCAN_INTERVAL,
    DOMAIN,
    KIND_API,
)

from .conftest import (
    API_HEARTBEATS,
    API_TOKEN,
    API_URLS,
    heartbeat_resource,
    mock_api,
    page,
    url_resource,
)

REQUIRES_PRO = {
    "message": "API доступно на тарифе Pro",
    "code": "requires_pro",
    "upgrade_url": "/my/billing",
}
MISSING_ABILITY = {"message": "Недостаточно прав", "code": "missing_ability"}


async def _start_api_flow(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert "api" in result["menu_options"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "api"}
    )
    assert result["step_id"] == "api"
    return result["flow_id"]


def test_parse_token_id() -> None:
    """ID токена — часть до «|»; иное — не PAT."""
    assert parse_token_id(API_TOKEN) == "42"
    assert parse_token_id(f"  {API_TOKEN}\n") == "42"
    assert parse_token_id("abc|def") is None
    assert parse_token_id("42|") is None
    assert parse_token_id("plain-token") is None


@pytest.mark.parametrize(
    "heartbeats",
    [
        # read-токен после W1: без token/ping_url.
        [heartbeat_resource()],
        # старый токен с heartbeats:manage: поля есть.
        [
            heartbeat_resource()
            | {"token": "f" * 32, "ping_url": "https://hb.tracker.ru/ping/" + "f" * 32}
        ],
    ],
)
async def test_api_flow_creates_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, heartbeats: list
) -> None:
    """Пробой urls+heartbeats токен проходит одинаково для read и manage."""
    mock_api(aioclient_mock, heartbeats=heartbeats)
    flow_id = await _start_api_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_API_TOKEN: f" {API_TOKEN} "}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_KIND: KIND_API, CONF_API_TOKEN: API_TOKEN}
    assert result["options"] == {CONF_SCAN_INTERVAL: 60}
    entry = result["result"]
    assert entry.unique_id == "42"
    assert entry.runtime_data.data.heartbeats[7]["name"] == "Бэкап 7"

    probe = aioclient_mock.mock_calls[:2]
    assert [str(call[1]) for call in probe] == [
        f"{API_URLS}?per_page=1",
        f"{API_HEARTBEATS}?per_page=1",
    ]
    for _, _, _, headers in aioclient_mock.mock_calls:
        assert headers["Accept"] == "application/json"
        assert headers["Authorization"] == f"Bearer {API_TOKEN}"


@pytest.mark.parametrize(
    ("mock_kwargs", "error"),
    [
        ({"status": 403, "json": REQUIRES_PRO}, "requires_pro"),
        ({"status": 403, "json": MISSING_ABILITY}, "missing_ability"),
        ({"status": 403, "json": {"message": "Демо-аккаунт"}}, "forbidden"),
        ({"status": 401, "json": {"message": "Unauthenticated."}}, "invalid_auth"),
        ({"status": 429, "headers": {"Retry-After": "30"}}, "rate_limited"),
        ({"status": 500, "text": "<html>oops</html>"}, "cannot_connect"),
        ({"status": 302, "headers": {"Location": "/login"}}, "cannot_connect"),
        ({"status": 200, "text": "not json"}, "cannot_connect"),
        ({"exc": aiohttp.ClientConnectionError()}, "cannot_connect"),
        ({"exc": TimeoutError()}, "cannot_connect"),
    ],
)
async def test_api_flow_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_kwargs: dict,
    error: str,
) -> None:
    """Ошибки пробы → понятная ошибка формы без трейса; затем форма проходит."""
    aioclient_mock.get(API_URLS, **mock_kwargs)
    flow_id = await _start_api_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_API_TOKEN: API_TOKEN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    aioclient_mock.clear_requests()
    mock_api(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_API_TOKEN: API_TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_api_flow_missing_heartbeats_ability(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Токен только с urls:read → «нужны urls:read и heartbeats:read»."""
    aioclient_mock.get(API_URLS, json=page([]))
    aioclient_mock.get(API_HEARTBEATS, status=403, json=MISSING_ABILITY)
    flow_id = await _start_api_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_API_TOKEN: API_TOKEN}
    )
    assert result["errors"] == {"base": "missing_ability"}


async def test_api_flow_invalid_token_format(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Строка не в формате PAT → ошибка поля без запросов."""
    flow_id = await _start_api_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_API_TOKEN: "not-a-token"}
    )
    assert result["errors"] == {CONF_API_TOKEN: "invalid_token"}
    assert aioclient_mock.call_count == 0


async def test_api_flow_already_configured(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Тот же token_id второй раз → abort."""
    api_entry.add_to_hass(hass)
    mock_api(aioclient_mock)
    flow_id = await _start_api_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_API_TOKEN: API_TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_list_walks_all_pages(aioclient_mock: AiohttpClientMocker) -> None:
    """2 страницы urls → все мониторы, обход по meta.last_page."""
    aioclient_mock.get(
        API_URLS,
        params={"page": "2"},
        json=page([url_resource(3)], current=2, last=2),
    )
    aioclient_mock.get(
        API_URLS,
        params={"page": "1"},
        json=page([url_resource(1), url_resource(2)], current=1, last=2),
    )
    session = aiohttp.ClientSession()
    object.__setattr__(session, "_request", aioclient_mock.match_request)
    try:
        client = TrackerApiClient(session, API_TOKEN, "ua")
        items = await client.async_list("urls")
    finally:
        await session.close()

    assert [item["id"] for item in items] == [1, 2, 3]
    assert aioclient_mock.call_count == 2
    for _, url, _, headers in aioclient_mock.mock_calls:
        assert url.query["per_page"] == "100"
        assert headers["Accept"] == "application/json"


async def test_errors_have_no_url_or_token(aioclient_mock: AiohttpClientMocker) -> None:
    """Текст ошибок клиента не содержит URL и токен."""
    aioclient_mock.get(API_URLS, exc=aiohttp.ClientConnectionError("tracker.ru"))
    aioclient_mock.get(f"{API_URLS}/5", status=422, json={"error": "plan_limit"})
    session = aiohttp.ClientSession()
    object.__setattr__(session, "_request", aioclient_mock.match_request)
    client = TrackerApiClient(session, API_TOKEN, "ua")
    try:
        with pytest.raises(TrackerConnectionError) as conn:
            await client.async_list("urls")
        with pytest.raises(TrackerApiError) as api:
            await client.async_get_url(5)
    finally:
        await session.close()
    assert str(conn.value) == "HTTP None, code=ClientConnectionError"
    assert api.value.status == 422
    assert api.value.code == "plan_limit"
    for err in (conn.value, api.value):
        assert API_TOKEN not in str(err)
        assert "/api/" not in str(err)
