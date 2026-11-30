"""Тесты бинарных сенсоров API и жизненного цикла устройств."""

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

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from .conftest import (
    entity_id,
    find_device,
    heartbeat_resource,
    mock_api,
    setup_entry,
    url_resource,
)


async def _poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    **data: list,
) -> None:
    aioclient_mock.clear_requests()
    mock_api(aioclient_mock, **data)
    # Координатор округляет время следующего опроса вверх до секунды.
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"active": False}, STATE_UNAVAILABLE),
        ({"http_status": -1}, STATE_UNAVAILABLE),
        ({"http_status": None}, STATE_UNAVAILABLE),
        ({"http_status": 200}, STATE_ON),
        ({"http_status": 204}, STATE_ON),
        ({"http_status": 500}, STATE_OFF),
        ({"http_status": 301}, STATE_OFF),
        ({"http_status": 200, "error_status": "Сертификат истёк"}, STATE_OFF),
        ({"http_status": 200, "error_status": ""}, STATE_ON),
        ({"monitor_type": "tcp", "http_status": 0}, STATE_ON),
        (
            {"monitor_type": "tcp", "http_status": 0, "error_status": "refused"},
            STATE_OFF,
        ),
        ({"monitor_type": "tcp", "http_status": -1}, STATE_UNAVAILABLE),
    ],
)
async def test_url_availability(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    overrides: dict,
    expected: str,
) -> None:
    """Доступность URL по правилу SPA: paused/pending → unavailable."""
    mock_api(aioclient_mock, urls=[url_resource(1, **overrides)])
    await setup_entry(hass, api_entry)
    state = hass.states.get(entity_id(hass, "binary_sensor", "42_url_1_availability"))
    assert state.state == expected


async def test_url_error_attribute_truncated(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """error_status в атрибуте обрезан до 255 символов."""
    mock_api(
        aioclient_mock, urls=[url_resource(1, http_status=500, error_status="x" * 400)]
    )
    await setup_entry(hass, api_entry)
    state = hass.states.get(entity_id(hass, "binary_sensor", "42_url_1_availability"))
    assert state.attributes["error"] == "x" * 255


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("up", STATE_ON),
        ("down", STATE_OFF),
        ("new", STATE_UNAVAILABLE),
        ("paused", STATE_UNAVAILABLE),
    ],
)
async def test_heartbeat_status(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    status: str,
    expected: str,
) -> None:
    """Статус heartbeat-монитора: up/down → on/off, new/paused → unavailable."""
    mock_api(aioclient_mock, heartbeats=[heartbeat_resource(7, status=status)])
    await setup_entry(hass, api_entry)
    eid = entity_id(hass, "binary_sensor", "42_heartbeat_7_heartbeat_status")
    assert hass.states.get(eid).state == expected


async def test_monitor_lifecycle(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """Новый монитор — сущности без reload; пропал в двух опросах — устройства нет."""
    mock_api(aioclient_mock, urls=[url_resource(1)], heartbeats=[])
    await setup_entry(hass, api_entry)
    assert entity_id(hass, "binary_sensor", "42_url_2_availability") is None

    await _poll(
        hass,
        aioclient_mock,
        freezer,
        urls=[url_resource(1), url_resource(2, display_name="Магазин")],
        heartbeats=[heartbeat_resource(7)],
    )
    eid = entity_id(hass, "binary_sensor", "42_url_2_availability")
    assert hass.states.get(eid).state == STATE_ON
    device = find_device(hass, "42_url_2")
    assert device.name == "Магазин"
    assert device.configuration_url == "https://tracker.ru/my/urls/2"
    assert find_device(hass, "42_heartbeat_7")

    await _poll(hass, aioclient_mock, freezer, urls=[url_resource(2)], heartbeats=[])
    # Первый пропуск: устройство на месте, сущность недоступна.
    assert find_device(hass, "42_url_1")
    eid = entity_id(hass, "binary_sensor", "42_url_1_availability")
    assert hass.states.get(eid).state == STATE_UNAVAILABLE

    await _poll(hass, aioclient_mock, freezer, urls=[url_resource(2)], heartbeats=[])
    assert find_device(hass, "42_url_1") is None
    assert find_device(hass, "42_heartbeat_7") is None
    assert entity_id(hass, "binary_sensor", "42_url_1_availability") is None
    assert hass.states.get("binary_sensor.https_site1_example_availability") is None

    # Вернулся — сущности создаются снова.
    await _poll(hass, aioclient_mock, freezer, urls=[url_resource(1), url_resource(2)])
    eid = entity_id(hass, "binary_sensor", "42_url_1_availability")
    assert hass.states.get(eid).state == STATE_ON


async def test_failed_poll_keeps_devices_and_marks_unavailable(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
) -> None:
    """Неудачный опрос не удаляет устройства, сущности — unavailable."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        "https://tracker.ru/api/urls", status=403, json={"code": "requires_pro"}
    )
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    eid = entity_id(hass, "binary_sensor", "42_url_1_availability")
    assert hass.states.get(eid).state == STATE_UNAVAILABLE
    assert find_device(hass, "42_url_1")


async def test_monitor_back_after_one_missing_poll(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    api_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Пропал на один опрос и вернулся: устройство то же, сущности без дублей."""
    mock_api(aioclient_mock, urls=[url_resource(1)])
    await setup_entry(hass, api_entry)
    device = find_device(hass, "42_url_1")

    await _poll(hass, aioclient_mock, freezer, urls=[])
    await _poll(hass, aioclient_mock, freezer, urls=[url_resource(1)])
    await _poll(hass, aioclient_mock, freezer, urls=[])

    assert find_device(hass, "42_url_1").id == device.id
    eid = entity_id(hass, "binary_sensor", "42_url_1_availability")
    assert hass.states.get(eid).state == STATE_UNAVAILABLE
    assert "does not generate unique IDs" not in caplog.text
