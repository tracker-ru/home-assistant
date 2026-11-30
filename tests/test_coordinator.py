"""Тесты координатора API, reauth и опций API-entry."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir

from custom_components.tracker_ru.const import (
    CONF_API_TOKEN,
    CONF_SCAN_INTERVAL,
    DOMAIN,
)

from .conftest import API_HEARTBEATS, API_URLS, mock_api

NEW_TOKEN = "43|" + "z" * 40


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, *, listen: bool = True
) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if listen and entry.state is ConfigEntryState.LOADED:
        # Опрос идёт, только пока есть подписчики (сущности появятся в S4).
        entry.async_on_unload(entry.runtime_data.async_add_listener(lambda: None))


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _requires_pro_issue(hass: HomeAssistant, entry: MockConfigEntry):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"requires_pro_{entry.entry_id}")


async def test_poll_two_requests_per_cycle(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """Цикл опроса = 2 запроса, по интервалу из опций."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry)
    assert aioclient_mock.call_count == 2
    data = api_entry.runtime_data.data
    assert set(data.urls) == {1}
    assert set(data.heartbeats) == {7}

    # Планировщик координатора округляет время вниз до секунды — допуск 2 с.
    await _advance(hass, freezer, 58)
    assert aioclient_mock.call_count == 2
    await _advance(hass, freezer, 2)
    assert aioclient_mock.call_count == 4


async def test_unauthorized_starts_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """401 в работе → reauth; новый токен меняет data, не unique_id."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry)

    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URLS, status=401, json={"message": "Unauthenticated."})
    await _advance(hass, freezer, 60)

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    flow_id = flows[0]["flow_id"]

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_API_TOKEN: "garbage"}
    )
    assert result["errors"] == {CONF_API_TOKEN: "invalid_token"}

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_API_TOKEN: NEW_TOKEN}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    aioclient_mock.clear_requests()
    mock_api(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_API_TOKEN: NEW_TOKEN}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert api_entry.data[CONF_API_TOKEN] == NEW_TOKEN
    assert api_entry.unique_id == "42"
    assert api_entry.state is ConfigEntryState.LOADED


async def test_rate_limited_honors_retry_after(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """429 → UpdateFailed, следующий опрос не раньше Retry-After."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry)
    coordinator = api_entry.runtime_data

    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URLS, status=429, headers={"Retry-After": "150"})
    await _advance(hass, freezer, 60)
    assert aioclient_mock.call_count == 1
    assert coordinator.last_update_success is False

    aioclient_mock.clear_requests()
    mock_api(aioclient_mock)
    await _advance(hass, freezer, 148)
    assert aioclient_mock.call_count == 0
    await _advance(hass, freezer, 2)
    assert aioclient_mock.call_count == 2
    assert coordinator.last_update_success is True


async def test_requires_pro_creates_issue(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """403 requires_pro в работе → repair-issue; успешный опрос снимает его."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry)

    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URLS, status=403, json={"code": "requires_pro"})
    await _advance(hass, freezer, 60)
    assert api_entry.runtime_data.last_update_success is False
    assert _requires_pro_issue(hass, api_entry) is not None
    assert api_entry.state is ConfigEntryState.LOADED

    aioclient_mock.clear_requests()
    mock_api(aioclient_mock)
    await _advance(hass, freezer, 60)
    assert _requires_pro_issue(hass, api_entry) is None


@pytest.mark.parametrize(
    ("mock_kwargs", "key"),
    [
        ({"status": 403, "json": {"code": "missing_ability"}}, "missing_ability"),
        ({"status": 403, "json": {"message": "demo"}}, "forbidden"),
        ({"status": 500}, "api_error"),
    ],
)
async def test_other_errors_update_failed(  # noqa: PLR0917
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
    mock_kwargs: dict,
    key: str,
) -> None:
    """Прочие ошибки → UpdateFailed с переводом, без reauth и repair-issue."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry)
    coordinator = api_entry.runtime_data

    aioclient_mock.clear_requests()
    aioclient_mock.get(API_HEARTBEATS, **mock_kwargs)
    aioclient_mock.get(API_URLS, json={"data": [], "meta": {"last_page": 1}})
    await _advance(hass, freezer, 60)
    assert coordinator.last_update_success is False
    assert coordinator.last_exception.translation_key == key
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert not ir.async_get(hass).issues


async def test_first_refresh_failure_retries_setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Нет Pro при старте → setup откладывается, repair-issue создан."""
    aioclient_mock.get(API_URLS, status=403, json={"code": "requires_pro"})
    await _setup(hass, api_entry, listen=False)
    assert api_entry.state is ConfigEntryState.SETUP_RETRY
    assert _requires_pro_issue(hass, api_entry) is not None


async def test_api_options_flow(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Интервал опроса 30…3600, по умолчанию 60; смена → reload."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry, listen=False)
    result = await hass.config_entries.options.async_init(api_entry.entry_id)
    assert result["step_id"] == "api"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 120.0}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert api_entry.options == {CONF_SCAN_INTERVAL: 120}
    assert api_entry.runtime_data.update_interval == timedelta(seconds=120)


async def test_ping_service_rejects_api_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Сервис ping для API-entry → ServiceValidationError."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry, listen=False)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "ping", {"config_entry_id": api_entry.entry_id}, blocking=True
        )
    assert err.value.translation_key == "not_heartbeat_entry"
