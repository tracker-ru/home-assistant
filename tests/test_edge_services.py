"""Edge-кейсы сервисов pause/resume (QA S8): сетевые ошибки, чужие устройства."""

from __future__ import annotations

import asyncio
import contextlib

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from custom_components.tracker_ru.const import DOMAIN

from .conftest import API_URLS, find_device, mock_api, setup_entry, url_resource

TOGGLE = f"{API_URLS}/1/toggle"


async def _setup_paused(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry
) -> str:
    """API-entry с выключенным URL-монитором 1; вернуть device_id."""
    mock_api(aioclient_mock, urls=[url_resource(1, active=False)])
    await setup_entry(hass, entry)
    aioclient_mock.clear_requests()
    return find_device(hass, "42_url_1").id


@pytest.mark.parametrize(
    "toggle_kwargs",
    [
        {"status": 429, "headers": {"Retry-After": "30"}},
        {"exc": TimeoutError()},
        {"exc": aiohttp.ClientConnectionError()},
    ],
)
async def test_toggle_transport_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    toggle_kwargs: dict,
) -> None:
    """429, таймаут и сеть на toggle → HomeAssistantError api_error, без трейса."""
    device_id = await _setup_paused(hass, aioclient_mock, api_entry)
    aioclient_mock.get(f"{API_URLS}/1", json={"data": url_resource(1, active=False)})
    aioclient_mock.post(TOGGLE, **toggle_kwargs)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "resume_monitor", {"device_id": device_id}, blocking=True
        )
    assert err.value.translation_key == "api_error"
    # Ровно одна попытка toggle: повтор неидемпотентного запроса опасен.
    assert sum(call[0].lower() == "post" for call in aioclient_mock.mock_calls) == 1


@pytest.mark.parametrize(
    "get_kwargs",
    [
        {"exc": TimeoutError()},
        # Монитор удалён в кабинете между опросом и вызовом сервиса.
        {"status": 404, "json": {"message": "Not found"}},
        {"status": 401, "json": {"message": "Unauthenticated."}},
    ],
)
async def test_get_failure_never_toggles(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    get_kwargs: dict,
) -> None:
    """Свежий GET не удался → HomeAssistantError, toggle не вызывается."""
    device_id = await _setup_paused(hass, aioclient_mock, api_entry)
    aioclient_mock.get(f"{API_URLS}/1", **get_kwargs)
    aioclient_mock.post(TOGGLE, status=200, json={"data": {}})

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "resume_monitor", {"device_id": device_id}, blocking=True
        )
    assert not any(call[0].lower() == "post" for call in aioclient_mock.mock_calls)


async def test_pause_rejects_device_of_other_integration(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Устройство чужой интеграции с похожим идентификатором → not_monitor_device."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    other = MockConfigEntry(domain="other_domain")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other_domain", "42_url_1")}
    )
    aioclient_mock.clear_requests()

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "pause_monitor", {"device_id": device.id}, blocking=True
        )
    assert err.value.translation_key == "not_monitor_device"
    assert aioclient_mock.call_count == 0


@pytest.mark.xfail(
    strict=True,
    reason="Нет блокировки GET+toggle: два одновременных pause_monitor дают два "
    "toggle, монитор остаётся в работе (находка QA S8)",
)
async def test_concurrent_pause_toggles_once(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Два pause_monitor одновременно (две автоматизации) → toggle ровно один раз.

    toggle неидемпотентен: два GET увидят active=true, два toggle вернут монитор
    в работу — вместо паузы.
    """
    mock_api(aioclient_mock, urls=[url_resource(1, active=True)])
    await setup_entry(hass, api_entry)
    aioclient_mock.clear_requests()
    mock_api(aioclient_mock, urls=[url_resource(1, active=False)])
    device_id = find_device(hass, "42_url_1").id

    server = {"active": True, "gets": 0}
    both_in_flight = asyncio.Event()

    async def get_url(method, url, data):
        # Сервер читает состояние в момент запроса, ответ приходит позже.
        active = server["active"]
        server["gets"] += 1
        if server["gets"] >= 2:
            both_in_flight.set()
        # Ждём второй GET, но не вечно: при сериализации вызовов он не придёт.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(both_in_flight.wait(), 0.5)
        return AiohttpClientMockResponse(
            method, url, json={"data": url_resource(1, active=active)}
        )

    async def toggle(method, url, data):
        server["active"] = not server["active"]
        return AiohttpClientMockResponse(method, url, json={"data": {}})

    aioclient_mock.get(f"{API_URLS}/1", side_effect=get_url)
    aioclient_mock.post(TOGGLE, side_effect=toggle)

    await asyncio.gather(
        *(
            hass.services.async_call(
                DOMAIN, "pause_monitor", {"device_id": device_id}, blocking=True
            )
            for _ in range(2)
        )
    )
    await hass.async_block_till_done()
    assert server["active"] is False
    assert sum(call[0].lower() == "post" for call in aioclient_mock.mock_calls) == 1
