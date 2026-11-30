"""Edge-кейсы heartbeat (QA S8): шаблон, границы интервала, сервис ping."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir

from custom_components.tracker_ru.const import (
    CONF_INTERVAL,
    CONF_MESSAGE,
    CONF_PING_URL,
    DOMAIN,
)

from .conftest import PING_URL, setup_entry

PING_OK = "binary_sensor.heartbeat_0123_ping_delivered"


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _msg(template: str) -> dict:
    return {CONF_INTERVAL: 60, CONF_MESSAGE: template}


@pytest.mark.parametrize(
    ("heartbeat_options", "state", "expected"),
    [
        # Шаблон из L1: состояние числового сенсора. HA разбирает результат
        # рендера в число, а сообщение — всё равно текст.
        (_msg("{{ states('sensor.temp') }}"), "21.5", "21.5"),
        (_msg("{{ states('sensor.temp') }}"), "42", "42"),
        (_msg("{{ 42 }}"), None, "42"),
        (_msg("{{ is_state('sensor.temp', 'on') }}"), "on", "True"),
    ],
)
async def test_template_with_non_string_result(  # noqa: PLR0917
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
    state: str | None,
    expected: str,
) -> None:
    """Шаблон, который рендерится в число или bool, не ломает пинг."""
    if state is not None:
        hass.states.async_set("sensor.temp", state)
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)

    assert aioclient_mock.call_count == 1
    assert aioclient_mock.mock_calls[0][2] == {"message": expected}
    assert hass.states.get(PING_OK).state == "on"

    # Следующий тик тоже уходит.
    await _advance(hass, freezer, 60)
    assert aioclient_mock.call_count == 2


@pytest.mark.parametrize("heartbeat_options", [_msg("{{ '<>&' }}  ")])
async def test_template_only_forbidden_chars_pings_without_body(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Шаблон из одних экранируемых символов → POST без тела, а не пустой message."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    assert aioclient_mock.call_count == 1
    assert aioclient_mock.mock_calls[0][2] is None


async def _heartbeat_form(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "heartbeat"}
    )
    return result["flow_id"]


@pytest.mark.parametrize(
    ("interval", "accepted"), [(29, False), (30, True), (86400, True), (86401, False)]
)
async def test_flow_interval_boundaries(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    interval: int,
    *,
    accepted: bool,
) -> None:
    """Интервал пинга при создании: границы 30 и 86400 включительно."""
    aioclient_mock.post(PING_URL, status=200)
    flow_id = await _heartbeat_form(hass)
    user_input = {CONF_PING_URL: PING_URL, CONF_INTERVAL: interval, CONF_MESSAGE: ""}
    if not accepted:
        with pytest.raises(InvalidData):
            await hass.config_entries.flow.async_configure(flow_id, user_input)
        assert aioclient_mock.call_count == 0
        return
    result = await hass.config_entries.flow.async_configure(flow_id, user_input)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"][CONF_INTERVAL] == interval


@pytest.mark.parametrize("status", [301, 302])
async def test_flow_redirect_is_not_success(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    """3xx на тестовый пинг (редиректы не следуются) → «недоступен», entry нет."""
    aioclient_mock.post(
        PING_URL, status=status, headers={"Location": "https://tracker.ru/"}
    )
    flow_id = await _heartbeat_form(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PING_URL: PING_URL, CONF_INTERVAL: 60, CONF_MESSAGE: ""}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_options_new_interval_applied(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Новый интервал из options действует после reload: 60 → 120 с."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    result = await hass.config_entries.options.async_init(heartbeat_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_INTERVAL: 120, CONF_MESSAGE: ""}
    )
    await hass.async_block_till_done()
    calls = aioclient_mock.call_count  # первый пинг + пинг после reload

    await _advance(hass, freezer, 60)
    assert aioclient_mock.call_count == calls
    await _advance(hass, freezer, 60)
    assert aioclient_mock.call_count == calls + 1


async def test_redirect_in_work_marks_off_without_retry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """3xx в работе → «Пинг доходит» off, без повтора и без repair-issue."""
    aioclient_mock.post(PING_URL, status=302)
    await setup_entry(hass, heartbeat_entry)
    await _advance(hass, freezer, 15)
    assert aioclient_mock.call_count == 1
    assert hass.states.get(PING_OK).state == STATE_OFF
    assert not ir.async_get(hass).issues


async def test_ping_service_unloaded_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Выгруженная heartbeat-entry → ServiceValidationError, запроса нет."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    assert await hass.config_entries.async_unload(heartbeat_entry.entry_id)
    aioclient_mock.clear_requests()
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "ping", {"config_entry_id": heartbeat_entry.entry_id}, blocking=True
        )
    assert aioclient_mock.call_count == 0


async def test_ping_service_rejects_webhook_entry(
    hass: HomeAssistant, webhook_entry: MockConfigEntry
) -> None:
    """Сервис ping для вебхук-entry → not_heartbeat_entry."""
    await setup_entry(hass, webhook_entry)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "ping", {"config_entry_id": webhook_entry.entry_id}, blocking=True
        )
    assert err.value.translation_key == "not_heartbeat_entry"


@pytest.mark.parametrize(
    ("status", "key"), [(401, "ping_unauthorized"), (400, "ping_failed")]
)
async def test_ping_service_other_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
    status: int,
    key: str,
) -> None:
    """401 и прочий 4xx из сервиса → свои переводы ошибок."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    aioclient_mock.clear_requests()
    aioclient_mock.post(PING_URL, status=status)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "ping", {"config_entry_id": heartbeat_entry.entry_id}, blocking=True
        )
    assert err.value.translation_key == key


async def test_ping_service_message_only_forbidden_chars(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Сообщение сервиса только из экранируемых символов → POST без тела."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    await hass.services.async_call(
        DOMAIN,
        "ping",
        {"config_entry_id": heartbeat_entry.entry_id, "message": " <>&\"' "},
        blocking=True,
    )
    assert aioclient_mock.mock_calls[-1][2] is None


async def test_service_ping_answer_after_unload_no_issue(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """404 на пинг из сервиса пришёл после выгрузки entry → repair-issue нет."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    release = asyncio.Event()

    async def slow(method, url, data):
        await release.wait()
        return AiohttpClientMockResponse(method, url, status=404)

    aioclient_mock.clear_requests()
    aioclient_mock.post(PING_URL, side_effect=slow)
    call = hass.async_create_task(
        hass.services.async_call(
            DOMAIN, "ping", {"config_entry_id": heartbeat_entry.entry_id}, blocking=True
        )
    )
    await asyncio.sleep(0)
    assert aioclient_mock.call_count == 1

    assert await hass.config_entries.async_unload(heartbeat_entry.entry_id)
    release.set()
    with pytest.raises(HomeAssistantError):
        await call
    await hass.async_block_till_done()
    assert not ir.async_get(hass).issues
