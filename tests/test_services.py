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
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)

from custom_components.tracker_ru.const import CONF_INTERVAL, CONF_MESSAGE, DOMAIN

from .conftest import API_URLS, PING_URL, find_device, mock_api, url_resource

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


async def _monitor_device(hass: HomeAssistant, identifier: str) -> str:
    device = find_device(hass, identifier)
    assert device is not None
    return device.id


async def _pause_setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    *,
    active: bool,
) -> None:
    mock_api(aioclient_mock, urls=[url_resource(1, active=active)])
    await _setup(hass, api_entry)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API_URLS}/1", json={"data": url_resource(1, active=active)})


@pytest.mark.parametrize(
    ("service", "active", "toggled"),
    [
        ("pause_monitor", True, True),
        ("pause_monitor", False, False),
        ("resume_monitor", False, True),
        ("resume_monitor", True, False),
    ],
)
async def test_pause_resume_url(  # noqa: PLR0917
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    service: str,
    active: bool,
    toggled: bool,
) -> None:
    """Свежий GET перед toggle; toggle только если состояние отличается."""
    await _pause_setup(hass, aioclient_mock, api_entry, active=active)
    aioclient_mock.post(f"{API_URLS}/1/toggle", json={"data": url_resource(1)})
    mock_api(aioclient_mock)
    device_id = await _monitor_device(hass, "42_url_1")

    await hass.services.async_call(
        DOMAIN, service, {"device_id": device_id}, blocking=True
    )
    await hass.async_block_till_done()

    calls = [(m.upper(), url.path) for m, url, _, _ in aioclient_mock.mock_calls]
    assert calls[0] == ("GET", "/api/urls/1")
    assert (("POST", "/api/urls/1/toggle") in calls) is toggled
    # После toggle — обновление координатора.
    assert (("GET", "/api/heartbeats") in calls) is toggled


@pytest.mark.parametrize("service", ["pause_monitor", "resume_monitor"])
async def test_pause_heartbeat_monitor_rejected(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    service: str,
) -> None:
    """Heartbeat-монитор → ошибка «в кабинете», запросов к API нет."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry)
    aioclient_mock.clear_requests()
    device_id = await _monitor_device(hass, "42_heartbeat_7")

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, service, {"device_id": device_id}, blocking=True
        )
    assert err.value.translation_key == "heartbeat_pause_unsupported"
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    ("toggle_kwargs", "key", "placeholders"),
    [
        (
            {"status": 403, "json": {"message": "no", "code": "missing_ability"}},
            "missing_urls_write",
            None,
        ),
        (
            {"status": 403, "json": {"message": "This action is unauthorized."}},
            "no_monitor_permission",
            None,
        ),
        (
            {
                "status": 422,
                "json": {
                    "message": "Лимит активных мониторов",
                    "error": "plan_limit_reached",
                    "limit": "urls",
                },
            },
            "plan_limit",
            {"message": "Лимит активных мониторов"},
        ),
        (
            {"status": 401, "json": {"message": "Unauthenticated."}},
            "invalid_auth",
            None,
        ),
        ({"status": 500}, "api_error", {"error": "HTTP 500, code=None"}),
    ],
)
async def test_toggle_errors(  # noqa: PLR0917
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    toggle_kwargs: dict,
    key: str,
    placeholders: dict | None,
) -> None:
    """Ошибки toggle → понятный HomeAssistantError."""
    await _pause_setup(hass, aioclient_mock, api_entry, active=False)
    aioclient_mock.post(f"{API_URLS}/1/toggle", **toggle_kwargs)
    device_id = await _monitor_device(hass, "42_url_1")

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "resume_monitor", {"device_id": device_id}, blocking=True
        )
    assert err.value.translation_key == key
    if placeholders:
        assert err.value.translation_placeholders == placeholders


@pytest.mark.parametrize(
    ("get_kwargs", "key"),
    [
        ({"status": 403, "json": {"code": "missing_ability"}}, "missing_ability"),
        ({"status": 403, "json": {"code": "requires_pro"}}, "requires_pro"),
    ],
)
async def test_get_errors_before_toggle(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    get_kwargs: dict,
    key: str,
) -> None:
    """Ошибка свежего GET → toggle не вызывается."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API_URLS}/1", **get_kwargs)
    device_id = await _monitor_device(hass, "42_url_1")

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "pause_monitor", {"device_id": device_id}, blocking=True
        )
    assert err.value.translation_key == key
    assert aioclient_mock.call_count == 1


async def test_pause_requires_monitor_device(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
    api_entry: MockConfigEntry,
) -> None:
    """Не устройство монитора или выгруженная API-entry → ServiceValidationError."""
    aioclient_mock.post(PING_URL, status=200)
    mock_api(aioclient_mock)
    await _setup(hass, heartbeat_entry)
    await _setup(hass, api_entry)

    hb_device = await _monitor_device(hass, heartbeat_entry.entry_id)
    for device_id, key in (
        ("missing", "not_monitor_device"),
        (hb_device, "not_monitor_device"),
    ):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN, "pause_monitor", {"device_id": device_id}, blocking=True
            )
        assert err.value.translation_key == key

    url_device = await _monitor_device(hass, "42_url_1")
    assert await hass.config_entries.async_unload(api_entry.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "pause_monitor", {"device_id": url_device}, blocking=True
        )
    assert err.value.translation_key == "api_entry_not_loaded"


@pytest.mark.parametrize("service", ["pause_monitor", "resume_monitor"])
async def test_pause_admin_only(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
    hass_read_only_user,
    service: str,
) -> None:
    """Пауза меняет монитор в аккаунте — не-админу HA отказ, запросов к API нет."""
    mock_api(aioclient_mock)
    await _setup(hass, api_entry)
    aioclient_mock.clear_requests()
    device_id = await _monitor_device(hass, "42_url_1")

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {"device_id": device_id},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    assert aioclient_mock.call_count == 0
