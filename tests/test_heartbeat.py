"""Тесты пингера heartbeat и его сущностей."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import issue_registry as ir

from custom_components.tracker_ru.const import CONF_INTERVAL, CONF_MESSAGE, DOMAIN
from custom_components.tracker_ru.heartbeat import (
    PingResult,
    async_send_ping,
    sanitize_message,
)

from .conftest import PING_TOKEN, PING_URL

PING_OK = "binary_sensor.heartbeat_0123_ping_delivered"
LAST_PING = "sensor.heartbeat_0123_last_ping"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _issue(hass: HomeAssistant, issue: str, entry: MockConfigEntry):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{issue}_{entry.entry_id}")


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_first_ping_immediately_then_by_interval(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Первый пинг — сразу при setup, следующие — по интервалу."""
    aioclient_mock.post(PING_URL, status=200, json={"ok": True})
    await _setup(hass, heartbeat_entry)

    assert aioclient_mock.call_count == 1
    assert hass.states.get(PING_OK).state == STATE_ON
    assert hass.states.get(LAST_PING).state != STATE_UNKNOWN

    await _advance(hass, freezer, 59)
    assert aioclient_mock.call_count == 1
    await _advance(hass, freezer, 1)
    assert aioclient_mock.call_count == 2

    # Рестарт (reload) entry → снова пинг сразу, не через интервал.
    assert await hass.config_entries.async_reload(heartbeat_entry.entry_id)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 3


async def test_unload_stops_pings(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """После выгрузки пингов нет, включая отложенный повтор."""
    aioclient_mock.post(PING_URL, status=500)
    await _setup(hass, heartbeat_entry)
    assert aioclient_mock.call_count == 1

    assert await hass.config_entries.async_unload(heartbeat_entry.entry_id)
    assert heartbeat_entry.state is ConfigEntryState.NOT_LOADED
    await _advance(hass, freezer, 600)
    assert aioclient_mock.call_count == 1


@pytest.mark.parametrize(
    "heartbeat_options",
    [{CONF_INTERVAL: 60, CONF_MESSAGE: "<b>Свет & \"газ\" 'ok'</b> " + "x" * 100}],
)
async def test_message_sanitized(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Сообщение уходит POST-формой, без <>&"' и не длиннее 64 символов."""
    aioclient_mock.post(PING_URL, status=200)
    await _setup(hass, heartbeat_entry)

    data = aioclient_mock.mock_calls[0][2]
    message = data["message"]
    assert len(message) <= 64
    assert not set("<>&\"'") & set(message)
    assert message.startswith("bСвет  газ ok/b x")


def test_sanitize_message_edges() -> None:
    """Пустое и пробельное сообщение → пустая строка; ровно 64 символа сохраняются."""
    assert sanitize_message("") == ""
    assert sanitize_message("  <>&  ") == ""
    assert sanitize_message("я" * 64) == "я" * 64
    assert sanitize_message("я" * 65) == "я" * 64


@pytest.mark.parametrize(
    "heartbeat_options",
    [
        {CONF_INTERVAL: 60, CONF_MESSAGE: "{{ 1 / 0 }}"},
        {CONF_INTERVAL: 60, CONF_MESSAGE: "t={{ states('sensor.missing') }}"},
        {CONF_INTERVAL: 60, CONF_MESSAGE: "t={{ states('sensor.temp') }}"},
    ],
)
async def test_bad_template_pings_without_message(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Ошибка шаблона или сущность unavailable/unknown → пинг без message + warning."""
    hass.states.async_set("sensor.temp", "unavailable")
    aioclient_mock.post(PING_URL, status=200)
    with caplog.at_level(logging.WARNING):
        await _setup(hass, heartbeat_entry)

    assert aioclient_mock.call_count == 1
    assert aioclient_mock.mock_calls[0][2] is None
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name.startswith("custom_components")
    ]
    assert len(warnings) == 1
    assert "без сообщения" in warnings[0].getMessage()

    # Повторный сбой не спамит warning каждый тик.
    caplog.clear()
    await _advance(hass, freezer, 60)
    assert aioclient_mock.call_count == 2
    assert not [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and r.name.startswith("custom_components")
    ]


@pytest.mark.parametrize(
    "heartbeat_options",
    [{CONF_INTERVAL: 60, CONF_MESSAGE: "t={{ states('sensor.temp') }}"}],
)
async def test_template_recovers(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Когда сущность вернулась, сообщение снова уходит."""
    hass.states.async_set("sensor.temp", "unknown")
    aioclient_mock.post(PING_URL, status=200)
    await _setup(hass, heartbeat_entry)
    assert aioclient_mock.mock_calls[0][2] is None

    hass.states.async_set("sensor.temp", "21.5")
    await _advance(hass, freezer, 60)
    assert aioclient_mock.mock_calls[1][2] == {"message": "t=21.5"}


@pytest.mark.parametrize(
    "heartbeat_options",
    [{CONF_INTERVAL: 60, CONF_MESSAGE: "{{ states('sensor.temp') }}"}],
)
async def test_message_failure_does_not_skip_ping(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Любой сбой подготовки message → пинг без сообщения и warning, тик не падает."""
    hass.states.async_set("sensor.temp", "21.5")
    aioclient_mock.post(PING_URL, status=200)
    with (
        patch(
            "custom_components.tracker_ru.heartbeat.sanitize_message",
            side_effect=AttributeError("boom"),
        ),
        caplog.at_level(logging.WARNING),
    ):
        await _setup(hass, heartbeat_entry)
        await _advance(hass, freezer, 60)

    assert aioclient_mock.call_count == 2
    assert [call[2] for call in aioclient_mock.mock_calls] == [None, None]
    assert hass.states.get(PING_OK).state == STATE_ON
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name.startswith("custom_components")
    ]
    assert len(warnings) == 1
    assert "без сообщения" in warnings[0].getMessage()

    # Без сбоя тот же шаблон уходит строкой, как есть.
    await _advance(hass, freezer, 60)
    assert aioclient_mock.mock_calls[2][2] == {"message": "21.5"}


async def test_rate_limited_skips_tick_without_retry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """429 → тик пропущен, состояние не меняется, повтора нет."""
    aioclient_mock.post(PING_URL, status=200)
    await _setup(hass, heartbeat_entry)
    last_ping = hass.states.get(LAST_PING).state

    aioclient_mock.clear_requests()
    aioclient_mock.post(PING_URL, status=429, json={"ok": False})
    await _advance(hass, freezer, 60)
    assert aioclient_mock.call_count == 1
    await _advance(hass, freezer, 15)
    assert aioclient_mock.call_count == 1
    assert hass.states.get(PING_OK).state == STATE_ON
    assert hass.states.get(LAST_PING).state == last_ping


async def test_send_ping_timeout_is_at_most_10s() -> None:
    """Таймаут HTTP ≤ 10 с (меньше минимального интервала), редиректы не следуются."""
    session = MagicMock()
    response = MagicMock(status=200)
    session.post.return_value.__aenter__ = AsyncMock(return_value=response)
    session.post.return_value.__aexit__ = AsyncMock(return_value=None)

    assert await async_send_ping(session, PING_TOKEN, None, "ua") is PingResult.OK
    kwargs = session.post.call_args.kwargs
    assert kwargs["timeout"].total <= 10
    assert kwargs["allow_redirects"] is False

    session.post.side_effect = TimeoutError
    assert await async_send_ping(session, PING_TOKEN, None, "ua") is (
        PingResult.UNAVAILABLE
    )


async def test_no_overlap_with_slow_response(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Тик во время запроса в полёте пропускается: один запрос, не два."""
    release = asyncio.Event()

    async def slow(method, url, data):
        await release.wait()
        return AiohttpClientMockResponse(method, url, status=200)

    aioclient_mock.post(PING_URL, side_effect=slow)
    heartbeat_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(heartbeat_entry.entry_id)
    await asyncio.sleep(0)
    assert aioclient_mock.call_count == 1

    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await asyncio.sleep(0)
    assert aioclient_mock.call_count == 1

    release.set()
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1
    assert hass.states.get(PING_OK).state == STATE_ON


@pytest.mark.parametrize(
    "mock_kwargs",
    [{"status": 502}, {"exc": aiohttp.ClientConnectionError()}],
)
async def test_server_error_single_retry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
    mock_kwargs: dict,
) -> None:
    """5xx/сеть → один повтор через 10 с; тик в ожидании повтора пропущен."""
    aioclient_mock.post(PING_URL, **mock_kwargs)
    await _setup(hass, heartbeat_entry)
    assert aioclient_mock.call_count == 1
    # Пока повтор не случился, состояние не меняется.
    assert hass.states.get(PING_OK).state == STATE_UNKNOWN

    # Плановый тик во время ожидания повтора пропускается.
    pinger = heartbeat_entry.runtime_data
    await pinger._async_tick()
    assert aioclient_mock.call_count == 1

    await _advance(hass, freezer, 9)
    assert aioclient_mock.call_count == 1
    await _advance(hass, freezer, 1)
    assert aioclient_mock.call_count == 2
    assert hass.states.get(PING_OK).state == STATE_OFF

    # Второго повтора нет; следующий запрос — по расписанию.
    await _advance(hass, freezer, 49)
    assert aioclient_mock.call_count == 2
    await _advance(hass, freezer, 1)
    assert aioclient_mock.call_count == 3


async def test_retry_success(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Повтор прошёл → пинг доходит, сообщение повтора то же."""
    responses = iter([500, 200])

    async def flaky(method, url, data):
        return AiohttpClientMockResponse(method, url, status=next(responses))

    aioclient_mock.post(PING_URL, side_effect=flaky)
    await _setup(hass, heartbeat_entry)
    await _advance(hass, freezer, 10)
    assert aioclient_mock.call_count == 2
    assert hass.states.get(PING_OK).state == STATE_ON


async def test_not_found_keeps_entry_and_repairs(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """404 в работе: entry жив, сенсор off, repair-issue; первый 200 снимает его."""
    aioclient_mock.post(PING_URL, status=404, json={"ok": False})
    await _setup(hass, heartbeat_entry)

    assert heartbeat_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(PING_OK).state == STATE_OFF
    issue = _issue(hass, "monitor_not_found", heartbeat_entry)
    assert issue is not None
    assert issue.translation_placeholders == {"title": heartbeat_entry.title}

    # Пинги продолжаются в обычном ритме, без повторов.
    await _advance(hass, freezer, 30)
    assert aioclient_mock.call_count == 1
    await _advance(hass, freezer, 30)
    assert aioclient_mock.call_count == 2

    aioclient_mock.clear_requests()
    aioclient_mock.post(PING_URL, status=200)
    await _advance(hass, freezer, 60)
    assert hass.states.get(PING_OK).state == STATE_ON
    assert _issue(hass, "monitor_not_found", heartbeat_entry) is None


async def test_unauthorized_creates_secret_issue(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """401 → repair-issue «нужен секрет», entry жив; удаление entry снимает issue."""
    aioclient_mock.post(PING_URL, status=401)
    await _setup(hass, heartbeat_entry)
    assert hass.states.get(PING_OK).state == STATE_OFF
    assert _issue(hass, "needs_secret", heartbeat_entry) is not None

    assert await hass.config_entries.async_remove(heartbeat_entry.entry_id)
    await hass.async_block_till_done()
    assert _issue(hass, "needs_secret", heartbeat_entry) is None


async def test_other_client_error_no_retry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Прочий 4xx → пинг не дошёл, без повтора и без repair-issue."""
    aioclient_mock.post(PING_URL, status=400)
    await _setup(hass, heartbeat_entry)
    await _advance(hass, freezer, 15)
    assert aioclient_mock.call_count == 1
    assert hass.states.get(PING_OK).state == STATE_OFF
    assert not ir.async_get(hass).issues


async def test_last_ping_restored_before_first_ping(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """«Последний пинг» восстанавливается после рестарта до первого принятого пинга."""
    restored = "2026-11-29T10:00:00+00:00"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(LAST_PING, restored),
                {
                    "native_value": {
                        "__type": "<class 'datetime.datetime'>",
                        "isoformat": restored,
                    },
                    "native_unit_of_measurement": None,
                },
            )
        ],
    )
    aioclient_mock.post(PING_URL, status=429)
    await _setup(hass, heartbeat_entry)

    assert aioclient_mock.call_count == 1
    assert hass.states.get(LAST_PING).state == restored


async def test_logs_never_contain_ping_url(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Ни на одном уровне логов нет полного Ping URL и токена."""
    caplog.set_level(logging.DEBUG)
    aioclient_mock.post(
        PING_URL, exc=aiohttp.ClientConnectorError(MagicMock(), OSError("boom"))
    )
    await _setup(hass, heartbeat_entry)
    await _advance(hass, freezer, 10)
    for status in (404, 401, 429, 500):
        aioclient_mock.clear_requests()
        aioclient_mock.post(PING_URL, status=status)
        await _advance(hass, freezer, 60)
        await _advance(hass, freezer, 10)

    assert "0123…" in caplog.text
    assert PING_TOKEN not in caplog.text
    assert "/ping/" not in caplog.text


async def test_response_after_unload_ignored(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """404 пришёл уже после выгрузки entry → repair-issue не создаётся."""
    release = asyncio.Event()

    async def slow(method, url, data):
        await release.wait()
        return AiohttpClientMockResponse(method, url, status=404)

    aioclient_mock.post(PING_URL, side_effect=slow)
    heartbeat_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(heartbeat_entry.entry_id)
    await asyncio.sleep(0)
    assert aioclient_mock.call_count == 1
    pinger = heartbeat_entry.runtime_data

    assert await hass.config_entries.async_unload(heartbeat_entry.entry_id)
    release.set()
    await hass.async_block_till_done()
    assert pinger.last_result is None
    assert not ir.async_get(hass).issues
