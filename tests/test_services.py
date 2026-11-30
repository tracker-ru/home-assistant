"""Тесты сервисов."""

from __future__ import annotations

import asyncio

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.tracker_ru.const import CONF_INTERVAL, CONF_MESSAGE, DOMAIN

from .conftest import PING_URL

PING_OK = "binary_sensor.heartbeat_0123_ping_delivered"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "heartbeat_options", [{CONF_INTERVAL: 60, CONF_MESSAGE: "из шаблона"}]
)
async def test_ping_service(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Сервис ping: своё сообщение санитизируется, без него — шаблон."""
    aioclient_mock.post(PING_URL, status=200)
    await _setup(hass, heartbeat_entry)

    await hass.services.async_call(
        DOMAIN,
        "ping",
        {"config_entry_id": heartbeat_entry.entry_id, "message": "Свет <появился>"},
        blocking=True,
    )
    assert aioclient_mock.mock_calls[-1][2] == {"message": "Свет появился"}

    await hass.services.async_call(
        DOMAIN, "ping", {"config_entry_id": heartbeat_entry.entry_id}, blocking=True
    )
    assert aioclient_mock.mock_calls[-1][2] == {"message": "из шаблона"}

    await hass.services.async_call(
        DOMAIN,
        "ping",
        {"config_entry_id": heartbeat_entry.entry_id, "message": ""},
        blocking=True,
    )
    assert aioclient_mock.mock_calls[-1][2] is None


@pytest.mark.parametrize(
    ("status", "key"),
    [(404, "ping_not_found"), (429, "ping_rate_limited"), (503, "ping_unavailable")],
)
async def test_ping_service_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
    status: int,
    key: str,
) -> None:
    """Неуспешный пинг из сервиса → HomeAssistantError с переводом, без повтора."""
    aioclient_mock.post(PING_URL, status=200)
    await _setup(hass, heartbeat_entry)
    aioclient_mock.clear_requests()
    aioclient_mock.post(PING_URL, status=status)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "ping", {"config_entry_id": heartbeat_entry.entry_id}, blocking=True
        )
    assert err.value.translation_key == key
    assert aioclient_mock.call_count == 1
    if status == 404:
        assert hass.states.get(PING_OK).state == STATE_OFF


async def test_ping_service_in_progress(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Пока плановый пинг в полёте, сервис отвечает ошибкой, второго запроса нет."""
    release = asyncio.Event()

    async def slow(method, url, data):
        await release.wait()
        return AiohttpClientMockResponse(method, url, status=200)

    aioclient_mock.post(PING_URL, side_effect=slow)
    heartbeat_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(heartbeat_entry.entry_id)
    await asyncio.sleep(0)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "ping", {"config_entry_id": heartbeat_entry.entry_id}, blocking=True
        )
    assert err.value.translation_key == "ping_in_progress"
    release.set()
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1


async def test_ping_service_unknown_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Неизвестный entry_id → ServiceValidationError."""
    aioclient_mock.post(PING_URL, status=200)
    await _setup(hass, heartbeat_entry)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "ping", {"config_entry_id": "missing"}, blocking=True
        )
