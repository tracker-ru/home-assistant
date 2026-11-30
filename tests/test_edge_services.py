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


class _FakeServer:
    """Сервер Tracker.ru для гонок: GET читает состояние сразу, отвечает позже."""

    def __init__(self, aioclient_mock: AiohttpClientMocker, url_ids: list[int]):
        self.active = dict.fromkeys(url_ids, True)
        self.toggles: list[int] = []
        self.fail_next_get: set[int] = set()
        self.release = asyncio.Event()
        self.in_flight = 0
        self.max_in_flight = 0
        for url_id in url_ids:
            aioclient_mock.get(f"{API_URLS}/{url_id}", side_effect=self._get)
            aioclient_mock.post(f"{API_URLS}/{url_id}/toggle", side_effect=self._toggle)

    @staticmethod
    def _id(url) -> int:
        return int(str(url).rstrip("/").split("/urls/")[1].split("/")[0])

    async def _get(self, method, url, data):
        url_id = self._id(url)
        active = self.active[url_id]
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        if self.in_flight >= 2:
            self.release.set()
        # Не вечно: при сериализации вызовов второго запроса может не быть.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.release.wait(), 0.3)
        self.in_flight -= 1
        if url_id in self.fail_next_get:
            self.fail_next_get.discard(url_id)
            return AiohttpClientMockResponse(method, url, status=500)
        return AiohttpClientMockResponse(
            method, url, json={"data": url_resource(url_id, active=active)}
        )

    async def _toggle(self, method, url, data):
        url_id = self._id(url)
        self.active[url_id] = not self.active[url_id]
        self.toggles.append(url_id)
        return AiohttpClientMockResponse(method, url, json={"data": {}})


async def _setup_race(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
    url_ids: list[int],
) -> tuple[_FakeServer, dict[int, str]]:
    mock_api(aioclient_mock, urls=[url_resource(i) for i in url_ids])
    await setup_entry(hass, entry)
    aioclient_mock.clear_requests()
    mock_api(aioclient_mock, urls=[url_resource(i) for i in url_ids])
    devices = {i: find_device(hass, f"42_url_{i}").id for i in url_ids}
    return _FakeServer(aioclient_mock, url_ids), devices


def _call(hass: HomeAssistant, service: str, device_id: str):
    return hass.services.async_call(
        DOMAIN, service, {"device_id": device_id}, blocking=True
    )


async def test_lock_released_after_get_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Первый вызов упал на GET → lock отпущен, второй ставит паузу один раз."""
    server, devices = await _setup_race(hass, aioclient_mock, api_entry, [1])
    server.fail_next_get.add(1)
    results = await asyncio.gather(
        _call(hass, "pause_monitor", devices[1]),
        _call(hass, "pause_monitor", devices[1]),
        return_exceptions=True,
    )
    assert isinstance(results[0], HomeAssistantError)
    assert results[1] is None
    assert server.toggles == [1]
    assert server.active[1] is False


async def test_concurrent_pause_then_resume_last_wins(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Одновременные pause и resume → как последовательно: итог — в работе."""
    server, devices = await _setup_race(hass, aioclient_mock, api_entry, [1])
    await asyncio.gather(
        _call(hass, "pause_monitor", devices[1]),
        _call(hass, "resume_monitor", devices[1]),
    )
    assert server.max_in_flight == 1
    assert server.toggles == [1, 1]
    assert server.active[1] is True


async def test_lock_is_per_monitor(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Пауза двух разных мониторов идёт параллельно, а не друг за другом."""
    server, devices = await _setup_race(hass, aioclient_mock, api_entry, [1, 2])
    await asyncio.gather(
        _call(hass, "pause_monitor", devices[1]),
        _call(hass, "pause_monitor", devices[2]),
    )
    assert server.max_in_flight == 2
    assert sorted(server.toggles) == [1, 2]
