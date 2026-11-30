"""Edge-кейсы API-режима (QA S8): ошибки опроса, пагинация, устройства, опции."""

from __future__ import annotations

from datetime import timedelta

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import device_registry as dr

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
    entity_id,
    find_device,
    mock_api,
    page,
    setup_entry,
    url_resource,
)

AVAILABILITY = "42_url_1_availability"


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float = 61
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _availability(hass: HomeAssistant) -> str:
    return hass.states.get(entity_id(hass, "binary_sensor", AVAILABILITY)).state


@pytest.mark.parametrize(
    "mock_kwargs",
    [
        {"exc": TimeoutError()},
        {"exc": aiohttp.ClientConnectionError()},
        # Прокси или страница обслуживания с 200, но не JSON.
        {"status": 200, "text": "<html>Технические работы</html>"},
        {"status": 200, "json": ["not", "an", "object"]},
        {"status": 302, "headers": {"Location": "https://tracker.ru/login"}},
    ],
)
async def test_poll_failure_keeps_devices(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
    mock_kwargs: dict,
) -> None:
    """Сеть, таймаут, не-JSON, редирект → UpdateFailed: сущности unavailable.

    Ни reauth, ни repair-issue; устройства остаются даже после двух сбоев подряд,
    а успешный опрос возвращает состояние.
    """
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    coordinator = api_entry.runtime_data

    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URLS, **mock_kwargs)
    await _advance(hass, freezer)
    await _advance(hass, freezer)

    assert coordinator.last_update_success is False
    assert coordinator.last_exception.translation_key == "api_error"
    assert _availability(hass) == STATE_UNAVAILABLE
    assert find_device(hass, "42_url_1") is not None
    assert find_device(hass, "42_heartbeat_7") is not None
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    aioclient_mock.clear_requests()
    mock_api(aioclient_mock)
    await _advance(hass, freezer)
    assert coordinator.last_update_success is True
    assert _availability(hass) == STATE_ON


async def test_second_page_failure_is_not_partial_data(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """Сбой на 2-й странице: опрос неудачен целиком, мониторы 2-й страницы не «пропали».

    Иначе два таких сбоя подряд снесли бы устройства мониторов со 2-й страницы.
    """
    aioclient_mock.get(
        API_URLS,
        params={"per_page": 100, "page": 1},
        json=page([url_resource(1)], 1, 2),
    )
    aioclient_mock.get(
        API_URLS,
        params={"per_page": 100, "page": 2},
        json=page([url_resource(2)], 2, 2),
    )
    aioclient_mock.get(API_HEARTBEATS, json=page([]))
    await setup_entry(hass, api_entry)
    assert set(api_entry.runtime_data.data.urls) == {1, 2}

    for _ in range(3):
        aioclient_mock.clear_requests()
        aioclient_mock.get(
            API_URLS,
            params={"per_page": 100, "page": 1},
            json=page([url_resource(1)], 1, 2),
        )
        aioclient_mock.get(API_URLS, params={"per_page": 100, "page": 2}, status=500)
        await _advance(hass, freezer)

    assert api_entry.runtime_data.last_update_success is False
    assert set(api_entry.runtime_data.data.urls) == {1, 2}
    assert find_device(hass, "42_url_2") is not None


async def test_retry_after_http_date_falls_back_to_interval(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """429 с Retry-After в формате HTTP-date → rate_limited, опрос не застревает."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    coordinator = api_entry.runtime_data

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        API_URLS, status=429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}
    )
    await _advance(hass, freezer)
    assert coordinator.last_exception.translation_key == "rate_limited"
    assert coordinator.last_exception.retry_after is None

    aioclient_mock.clear_requests()
    mock_api(aioclient_mock)
    await _advance(hass, freezer)
    assert coordinator.last_update_success is True


async def test_unauthorized_at_startup_starts_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Токен отозван, пока HA был выключен: setup → SETUP_ERROR и сразу reauth."""
    aioclient_mock.get(API_URLS, status=401, json={"message": "Unauthenticated."})
    await setup_entry(hass, api_entry)
    assert api_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_stale_removal_isolated_between_entries(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """Две API-entry с одинаковым id монитора: пропажа в одной не трогает другую."""
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Tracker.ru API 2",
        unique_id="99",
        data={CONF_KIND: KIND_API, CONF_API_TOKEN: "99|" + "q" * 40},
        options={CONF_SCAN_INTERVAL: 60},
    )

    # aioclient_mock не различает токены — ответ urls задаёт тест перед опросом.
    current: list[list[dict]] = [[url_resource(1)]]

    async def urls_handler(method, url, data):
        return AiohttpClientMockResponse(method, url, json=page(current[0]))

    aioclient_mock.get(API_URLS, side_effect=urls_handler)
    aioclient_mock.get(API_HEARTBEATS, json=page([]))

    await setup_entry(hass, api_entry)
    await setup_entry(hass, other)
    assert find_device(hass, "42_url_1") is not None
    assert find_device(hass, "99_url_1") is not None

    # У второй entry монитор пропал в двух опросах, у первой — на месте.
    for _ in range(2):
        current[0] = []
        await other.runtime_data.async_refresh()
        current[0] = [url_resource(1)]
        await api_entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    assert find_device(hass, "99_url_1") is None
    assert find_device(hass, "42_url_1") is not None


async def test_foreign_device_identifier_kept(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """Устройство entry с не-мониторным идентификатором не удаляется чисткой."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=api_entry.entry_id, identifiers={(DOMAIN, "account")}
    )
    for _ in range(2):
        await _advance(hass, freezer)
    assert dr.async_get(hass).async_get(device.id) is not None


@pytest.mark.parametrize(
    ("interval", "accepted"), [(29, False), (30, True), (3600, True), (3601, False)]
)
async def test_scan_interval_boundaries(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    interval: int,
    *,
    accepted: bool,
) -> None:
    """Интервал опроса в options: границы 30 и 3600 включительно."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    result = await hass.config_entries.options.async_init(api_entry.entry_id)
    if not accepted:
        with pytest.raises(InvalidData):
            await hass.config_entries.options.async_configure(
                result["flow_id"], {CONF_SCAN_INTERVAL: interval}
            )
        return
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: interval}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert api_entry.runtime_data.update_interval == timedelta(seconds=interval)


async def test_diagnostics_after_network_error_has_no_secrets(
    hass: HomeAssistant,
    hass_client,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """last_exception после сетевой ошибки не несёт URL API и токен."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        API_URLS,
        exc=aiohttp.ClientConnectionError(f"{API_URLS}?token={API_TOKEN}"),
    )
    await _advance(hass, freezer)

    result = await get_diagnostics_for_config_entry(hass, hass_client, api_entry)
    text = str(result)
    assert result["api"]["last_update_success"] is False
    assert "api_error" in result["api"]["last_exception"]
    assert API_TOKEN not in text
    assert API_TOKEN.split("|")[1] not in text
    assert "/api/urls" not in text
    assert "Bearer" not in text
