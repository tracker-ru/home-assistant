"""Тесты config flow и options flow."""

from __future__ import annotations

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData

from custom_components.tracker_ru.const import (
    CONF_INTERVAL,
    CONF_KIND,
    CONF_MESSAGE,
    CONF_PING_TOKEN,
    CONF_PING_URL,
    DOMAIN,
    KIND_HEARTBEAT,
)

from .conftest import PING_TOKEN, PING_URL


async def _start_heartbeat_flow(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert "heartbeat" in result["menu_options"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "heartbeat"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "heartbeat"
    return result["flow_id"]


@pytest.mark.parametrize(
    "ping_input",
    [
        PING_URL,
        PING_TOKEN,
        f"  {PING_URL.upper()}/ ",
        PING_URL.replace("https", "http"),
    ],
)
async def test_heartbeat_flow_creates_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, ping_input: str
) -> None:
    """200 на тестовый пинг → entry создана, токен извлечён из любого формата."""
    aioclient_mock.post(PING_URL, status=200, json={"ok": True})
    flow_id = await _start_heartbeat_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {CONF_PING_URL: ping_input, CONF_INTERVAL: 120.0, CONF_MESSAGE: " hi "},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Heartbeat 0123…"
    assert result["data"] == {CONF_KIND: KIND_HEARTBEAT, CONF_PING_TOKEN: PING_TOKEN}
    assert result["options"] == {CONF_INTERVAL: 120, CONF_MESSAGE: "hi"}
    entry = result["result"]
    assert entry.unique_id is not None
    assert PING_TOKEN not in entry.unique_id
    assert entry.state is ConfigEntryState.LOADED

    # Тестовый пинг: POST без тела, с нашим User-Agent.
    method, url, data, headers = aioclient_mock.mock_calls[0]
    assert method.lower() == "post"
    assert str(url) == PING_URL
    assert data is None
    assert headers["User-Agent"].startswith("HomeAssistant-TrackerRu/0.1.1 ")


@pytest.mark.parametrize(
    ("mock_kwargs", "error"),
    [
        (
            {"status": 404, "json": {"ok": False, "error": "monitor not found"}},
            "monitor_not_found",
        ),
        ({"status": 401, "json": {"ok": False}}, "needs_secret"),
        ({"status": 429, "json": {"ok": False}}, "rate_limited"),
        ({"status": 500, "json": {"ok": False}}, "cannot_connect"),
        ({"status": 403}, "cannot_connect"),
        ({"exc": aiohttp.ClientConnectionError()}, "cannot_connect"),
        ({"exc": TimeoutError()}, "cannot_connect"),
    ],
)
async def test_heartbeat_flow_ping_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_kwargs: dict,
    error: str,
) -> None:
    """Ошибка тестового пинга → понятная ошибка формы, entry нет."""
    aioclient_mock.post(PING_URL, **mock_kwargs)
    flow_id = await _start_heartbeat_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PING_URL: PING_URL, CONF_INTERVAL: 60}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert not hass.config_entries.async_entries(DOMAIN)

    # После исправления форма проходит.
    aioclient_mock.clear_requests()
    aioclient_mock.post(PING_URL, status=200)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PING_URL: PING_URL, CONF_INTERVAL: 60}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "ping_input",
    [
        "",
        "not a url",
        "0123456789abcdef",
        "https://example.com/ping/0123456789abcdef0123456789abcdef",
        "https://hb.tracker.ru/ping/0123456789abcdef0123456789abcdeg",
    ],
)
async def test_heartbeat_flow_invalid_ping_url(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, ping_input: str
) -> None:
    """Невалидный Ping URL → ошибка поля, запросов нет."""
    flow_id = await _start_heartbeat_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PING_URL: ping_input, CONF_INTERVAL: 60}
    )
    assert result["errors"] == {CONF_PING_URL: "invalid_ping_url"}
    assert aioclient_mock.call_count == 0


async def test_heartbeat_flow_invalid_template(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Синтаксическая ошибка шаблона → форма не принимается, пинга нет."""
    flow_id = await _start_heartbeat_flow(hass)
    with pytest.raises(InvalidData) as err:
        await hass.config_entries.flow.async_configure(
            flow_id,
            {CONF_PING_URL: PING_URL, CONF_INTERVAL: 60, CONF_MESSAGE: "{{ states( }}"},
        )
    assert err.value.path == [CONF_MESSAGE]
    assert aioclient_mock.call_count == 0


async def test_heartbeat_flow_already_configured(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Тот же токен второй раз → abort, без пинга."""
    aioclient_mock.post(PING_URL, status=200)
    flow_id = await _start_heartbeat_flow(hass)
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PING_URL: PING_URL, CONF_INTERVAL: 60}
    )
    await hass.async_block_till_done()
    calls = aioclient_mock.call_count

    flow_id = await _start_heartbeat_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PING_URL: PING_TOKEN, CONF_INTERVAL: 60}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert aioclient_mock.call_count == calls


async def test_heartbeat_options_flow(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Options: неверный шаблон и интервал вне 30…86400 отклоняются, верные — reload."""
    aioclient_mock.post(PING_URL, status=200)
    heartbeat_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(heartbeat_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(heartbeat_entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_INTERVAL: 30, CONF_MESSAGE: "{% if %}"}
        )
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_INTERVAL: 29, CONF_MESSAGE: ""}
        )

    calls = aioclient_mock.call_count
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_INTERVAL: 300, CONF_MESSAGE: "ok"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert heartbeat_entry.options == {CONF_INTERVAL: 300, CONF_MESSAGE: "ok"}
    assert heartbeat_entry.state is ConfigEntryState.LOADED
    # Reload → сразу новый пинг.
    assert aioclient_mock.call_count == calls + 1
