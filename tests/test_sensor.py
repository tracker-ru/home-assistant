"""Тесты сенсоров API."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.tracker_ru.sensor import _number

from .conftest import (
    entity_id,
    heartbeat_resource,
    mock_api,
    setup_entry,
    url_resource,
)


def _state(hass: HomeAssistant, unique_id: str) -> str:
    return hass.states.get(entity_id(hass, "sensor", unique_id)).state


async def test_url_sensors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """Код, время ответа, uptime и SSL у https-монитора."""
    mock_api(aioclient_mock)
    await setup_entry(hass, api_entry)

    assert _state(hass, "42_url_1_http_status") == "200"
    assert _state(hass, "42_url_1_response_time") == "123"
    assert _state(hass, "42_url_1_uptime") == "99.95"
    assert _state(hass, "42_url_1_ssl_expiry") == "2027-02-01T00:00:00+00:00"


async def test_ssl_sensor_only_for_https(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """У http-монитора нет SSL-сенсора; пустые значения → unknown."""
    mock_api(
        aioclient_mock,
        urls=[
            url_resource(
                1,
                url="http://plain.example",
                ssl_expired_at=None,
                last_response_ms=None,
                uptime=None,
                http_status=None,
            )
        ],
    )
    await setup_entry(hass, api_entry)
    assert entity_id(hass, "sensor", "42_url_1_ssl_expiry") is None
    assert _state(hass, "42_url_1_response_time") == STATE_UNKNOWN
    assert _state(hass, "42_url_1_uptime") == STATE_UNKNOWN
    assert _state(hass, "42_url_1_http_status") == STATE_UNKNOWN


async def test_tcp_http_status_disabled(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """У TCP-монитора «Код ответа» выключен по умолчанию."""
    mock_api(
        aioclient_mock,
        urls=[url_resource(1, url="db.example", monitor_type="tcp", port=5432)],
    )
    await setup_entry(hass, api_entry)
    eid = entity_id(hass, "sensor", "42_url_1_http_status")
    assert (
        er.async_get(hass).async_get(eid).disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    assert hass.states.get(eid) is None


async def test_heartbeat_sensors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """last_ping_at и next_expected_at — timestamp; null → unknown."""
    mock_api(
        aioclient_mock,
        heartbeats=[heartbeat_resource(7), heartbeat_resource(8, last_ping_at=None)],
    )
    await setup_entry(hass, api_entry)
    assert _state(hass, "42_heartbeat_7_last_ping_at") == "2026-11-30T10:00:00+00:00"
    assert (
        _state(hass, "42_heartbeat_7_next_expected_at") == "2026-11-30T10:05:00+00:00"
    )
    assert _state(hass, "42_heartbeat_8_last_ping_at") == STATE_UNKNOWN


async def test_pending_http_status_unknown(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """http_status -1 (ещё не проверялся) → «Код ответа» unknown, а не -1."""
    mock_api(aioclient_mock, urls=[url_resource(1, http_status=-1)])
    await setup_entry(hass, api_entry)
    assert _state(hass, "42_url_1_http_status") == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("99.94", 99.94),
        ("100.00", 100.0),
        (99.5, 99.5),
        (123, 123),
        (True, None),
        ("abc", None),
        ("nan", None),
        (None, None),
        ([1], None),
    ],
)
def test_number(value: object, expected: float | None) -> None:
    """Число из API: int/float как есть, числовая строка — float."""
    assert _number(value) == expected
