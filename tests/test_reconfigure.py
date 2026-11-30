"""Тесты reconfigure heartbeat- и API-entry (вебхук — в test_webhook.py)."""

from __future__ import annotations

import hashlib
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tracker_ru.api import TrackerConnectionError
from custom_components.tracker_ru.const import (
    CONF_API_TOKEN,
    CONF_KIND,
    CONF_PING_TOKEN,
    CONF_PING_URL,
    CONF_SCAN_INTERVAL,
    DOMAIN,
    KIND_API,
    KIND_HEARTBEAT,
)

from .conftest import (
    API_TOKEN,
    PING_URL,
    find_device,
    heartbeat_resource,
    mock_api,
    setup_entry,
    url_resource,
)

NEW_PING_TOKEN = "fe" * 16
NEW_PING_URL = f"https://hb.tracker.ru/ping/{NEW_PING_TOKEN}"
NEW_API_TOKEN = "43|" + "z" * 40


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


async def _configure(hass: HomeAssistant, flow_id: str, data: dict):
    result = await hass.config_entries.flow.async_configure(flow_id, data)
    await hass.async_block_till_done()
    return result


async def test_heartbeat_reconfigure(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Новый Ping URL: ошибки формы, затем тестовый пинг и замена токена."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)

    result = await heartbeat_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_heartbeat"
    flow_id = result["flow_id"]

    result = await _configure(hass, flow_id, {CONF_PING_URL: "not a url"})
    assert result["errors"] == {CONF_PING_URL: "invalid_ping_url"}

    aioclient_mock.post(NEW_PING_URL, status=404, json={"ok": False})
    result = await _configure(hass, flow_id, {CONF_PING_URL: NEW_PING_URL})
    assert result["errors"] == {"base": "monitor_not_found"}
    assert heartbeat_entry.data[CONF_PING_TOKEN] != NEW_PING_TOKEN

    aioclient_mock.clear_requests()
    aioclient_mock.post(PING_URL, status=200)
    aioclient_mock.post(NEW_PING_URL, status=200)
    result = await _configure(hass, flow_id, {CONF_PING_URL: NEW_PING_TOKEN})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert heartbeat_entry.data == {
        CONF_KIND: KIND_HEARTBEAT,
        CONF_PING_TOKEN: NEW_PING_TOKEN,
    }
    assert heartbeat_entry.unique_id == _hash(NEW_PING_TOKEN)
    assert heartbeat_entry.title == "Heartbeat fefe…"
    assert heartbeat_entry.state is ConfigEntryState.LOADED
    # После reload пингуется уже новый монитор.
    assert any(str(url) == NEW_PING_URL for _, url, _, _ in aioclient_mock.mock_calls)


async def test_heartbeat_reconfigure_keeps_custom_title(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Имя записи, заданное пользователем, при смене Ping URL не трогаем."""
    aioclient_mock.post(PING_URL, status=200)
    aioclient_mock.post(NEW_PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    hass.config_entries.async_update_entry(heartbeat_entry, title="Дача")

    result = await heartbeat_entry.start_reconfigure_flow(hass)
    result = await _configure(hass, result["flow_id"], {CONF_PING_URL: NEW_PING_URL})
    assert result["reason"] == "reconfigure_successful"
    assert heartbeat_entry.title == "Дача"


async def test_heartbeat_reconfigure_already_configured(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Ping URL другой heartbeat-записи → abort, пинга нет."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=_hash(NEW_PING_TOKEN),
        data={CONF_KIND: KIND_HEARTBEAT, CONF_PING_TOKEN: NEW_PING_TOKEN},
    ).add_to_hass(hass)
    aioclient_mock.clear_requests()

    result = await heartbeat_entry.start_reconfigure_flow(hass)
    result = await _configure(hass, result["flow_id"], {CONF_PING_URL: NEW_PING_URL})
    assert result["reason"] == "already_configured"
    assert aioclient_mock.call_count == 0


async def test_heartbeat_reconfigure_same_url(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Тот же Ping URL, что уже стоит, — не дубль самой себя."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    result = await heartbeat_entry.start_reconfigure_flow(hass)
    result = await _configure(hass, result["flow_id"], {CONF_PING_URL: PING_URL})
    assert result["reason"] == "reconfigure_successful"


async def _api_reconfigure(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_api"
    return result["flow_id"]


@pytest.mark.parametrize(
    ("urls", "heartbeats"),
    [
        # Тот же аккаунт: те же мониторы.
        ([url_resource(1)], [heartbeat_resource(7)]),
        # Пересечение хотя бы по одному монитору.
        ([url_resource(1), url_resource(2)], []),
        # У нового токена мониторов нет — сверять не по чему.
        ([], []),
    ],
)
async def test_api_reconfigure_rotates_token(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    urls: list,
    heartbeats: list,
) -> None:
    """Ротация токена того же аккаунта: data меняется, unique_id и устройства — нет."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    device = find_device(hass, "42_url_1")
    flow_id = await _api_reconfigure(hass, api_entry)

    aioclient_mock.clear_requests()
    mock_api(aioclient_mock, urls=urls, heartbeats=heartbeats)
    result = await _configure(hass, flow_id, {CONF_API_TOKEN: f" {NEW_API_TOKEN} "})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert api_entry.data == {CONF_KIND: KIND_API, CONF_API_TOKEN: NEW_API_TOKEN}
    assert api_entry.unique_id == "42"
    assert api_entry.state is ConfigEntryState.LOADED
    if urls:
        assert find_device(hass, "42_url_1").id == device.id


async def test_api_reconfigure_wrong_account(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Мониторы нового токена не пересекаются с текущими → другой аккаунт, abort."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    flow_id = await _api_reconfigure(hass, api_entry)

    aioclient_mock.clear_requests()
    mock_api(
        aioclient_mock, urls=[url_resource(900)], heartbeats=[heartbeat_resource(901)]
    )
    result = await _configure(hass, flow_id, {CONF_API_TOKEN: NEW_API_TOKEN})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert api_entry.data[CONF_API_TOKEN] == API_TOKEN


@pytest.mark.parametrize(
    ("token", "mock_kwargs", "errors"),
    [
        ("plain-token", None, {CONF_API_TOKEN: "invalid_token"}),
        (
            NEW_API_TOKEN,
            {"status": 403, "json": {"code": "requires_pro"}},
            {"base": "requires_pro"},
        ),
        (NEW_API_TOKEN, {"status": 401, "json": {}}, {"base": "invalid_auth"}),
    ],
)
async def test_api_reconfigure_errors(  # noqa: PLR0917
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    token: str,
    mock_kwargs: dict | None,
    errors: dict,
) -> None:
    """Ошибки проверки токена — в форме, data не меняется."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    flow_id = await _api_reconfigure(hass, api_entry)

    if mock_kwargs is not None:
        aioclient_mock.clear_requests()
        aioclient_mock.get("https://tracker.ru/api/urls", **mock_kwargs)
    result = await _configure(hass, flow_id, {CONF_API_TOKEN: token})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    assert api_entry.data[CONF_API_TOKEN] == API_TOKEN


async def test_api_reconfigure_list_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Сбой при выгрузке мониторов для сверки аккаунта → cannot_connect."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    flow_id = await _api_reconfigure(hass, api_entry)
    with patch(
        "custom_components.tracker_ru.config_flow._async_token_monitors",
        side_effect=TrackerConnectionError(None, "ClientError"),
    ):
        result = await _configure(hass, flow_id, {CONF_API_TOKEN: NEW_API_TOKEN})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_api_reconfigure_token_of_other_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Токен, который уже стоит в другой API-записи, → already_configured."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="40",
        data={CONF_KIND: KIND_API, CONF_API_TOKEN: NEW_API_TOKEN},
        options={CONF_SCAN_INTERVAL: 60},
    ).add_to_hass(hass)
    flow_id = await _api_reconfigure(hass, api_entry)
    result = await _configure(hass, flow_id, {CONF_API_TOKEN: NEW_API_TOKEN})
    assert result["reason"] == "already_configured"


async def test_api_flow_rotated_token_already_configured(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """После ротации unique_id ≠ номеру токена; новый токен всё равно не дубль."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="42",
        data={CONF_KIND: KIND_API, CONF_API_TOKEN: NEW_API_TOKEN},
        options={CONF_SCAN_INTERVAL: 60},
    ).add_to_hass(hass)
    mock_api(aioclient_mock)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await _configure(hass, result["flow_id"], {"next_step_id": "api"})
    result = await _configure(hass, result["flow_id"], {CONF_API_TOKEN: NEW_API_TOKEN})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_wrong_account(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Reauth тоже не принимает токен другого аккаунта."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    result = await api_entry.start_reauth_flow(hass)
    aioclient_mock.clear_requests()
    mock_api(aioclient_mock, urls=[url_resource(900)], heartbeats=[])
    result = await _configure(hass, result["flow_id"], {CONF_API_TOKEN: NEW_API_TOKEN})
    assert result["reason"] == "wrong_account"
    assert api_entry.data[CONF_API_TOKEN] == API_TOKEN
