"""Edge-кейсы вебхука (QA S8): окно свежести, дубли, секрет, удаление entry."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import hashlib
import hmac
import json
import sys
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from homeassistant.components import webhook as ha_webhook
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.util.aiohttp import MockRequest

from custom_components.tracker_ru.const import (
    CONF_CLOUDHOOK,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    DOMAIN,
)

from .conftest import (
    API_URLS,
    PING_URL,
    WEBHOOK_ID,
    WEBHOOK_SECRET,
    setup_entry,
)

EXTERNAL_URL = "https://ha.example.test"
NOW = "2026-11-30T12:00:00Z"


def _sign(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _body(event: str = "test", timestamp: str = NOW, **extra) -> bytes:
    data = {"event": event, "url_id": None, "timestamp": timestamp} | extra
    return json.dumps(data).encode()


async def _post(hass_client_no_auth, body: bytes, secret: str = WEBHOOK_SECRET):
    client = await hass_client_no_auth()
    return await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        data=body,
        headers={"X-Tracker-Signature": _sign(body, secret)},
    )


@pytest.fixture
def fake_cloud(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Подменить модуль cloud (его зависимостей нет в тестовом окружении)."""
    module = ModuleType("homeassistant.components.cloud")
    module.async_active_subscription = MagicMock(return_value=True)
    module.async_is_connected = MagicMock(return_value=True)
    module.async_get_or_create_cloudhook = AsyncMock(
        return_value="https://hooks.nabu.casa/abc"
    )
    module.async_delete_cloudhook = AsyncMock()
    monkeypatch.setitem(sys.modules, "homeassistant.components.cloud", module)
    return module


@pytest.mark.parametrize(
    ("timestamp", "accepted"),
    [
        ("2026-11-30T11:45:00Z", True),  # ровно 15 минут — ещё в окне
        ("2026-11-30T12:15:00Z", True),
        ("2026-11-30T15:00:00+03:00", True),  # то же время в МСК
        ("2026-11-30T14:44:59+03:00", False),
        ("1764504000", False),  # unix-время строкой — не RFC3339
    ],
)
async def test_freshness_window_boundaries(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
    timestamp: str,
    *,
    accepted: bool,
) -> None:
    """Граница окна включительно, часовой пояс учитывается."""
    freezer.move_to(NOW)
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    resp = await _post(hass_client_no_auth, _body(timestamp=timestamp))
    await hass.async_block_till_done()
    assert resp.status == 200
    assert len(bus_events) == int(accepted)


async def test_numeric_timestamp_rejected(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
) -> None:
    """Поле timestamp числом (не строкой) → пропуск без исключения."""
    freezer.move_to(NOW)
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    body = json.dumps({"event": "test", "timestamp": 1764504000}).encode()
    resp = await _post(hass_client_no_auth, body)
    await hass.async_block_till_done()
    assert resp.status == 200
    assert not bus_events


async def test_duplicate_delivery_processed_once(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
) -> None:
    """Ретрай Tracker.ru шлёт байт-в-байт то же тело: автоматизация — один раз."""
    freezer.move_to(NOW)
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    body = _body("url.down", url_id=5)
    for _ in range(2):
        resp = await _post(hass_client_no_auth, body)
        assert resp.status == 200
    await hass.async_block_till_done()
    assert len(bus_events) == 1


async def test_same_event_new_timestamp_processed_twice(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
) -> None:
    """Два разных события (разный timestamp) — оба доходят: это не дубль."""
    freezer.move_to(NOW)
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    await _post(hass_client_no_auth, _body("url.down", url_id=5))
    await _post(
        hass_client_no_auth,
        _body("url.down", url_id=5, timestamp="2026-11-30T12:00:30Z"),
    )
    await hass.async_block_till_done()
    assert len(bus_events) == 2


async def test_get_request_not_processed(
    hass: HomeAssistant, hass_client_no_auth, webhook_entry: MockConfigEntry
) -> None:
    """Вебхук принимает только POST: GET не доходит до обработчика."""
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    client = await hass_client_no_auth()
    resp = await client.get(f"/api/webhook/{WEBHOOK_ID}")
    await hass.async_block_till_done()
    assert resp.status != 401  # до проверки подписи не дошло
    assert not bus_events


async def test_empty_body_with_valid_signature(
    hass: HomeAssistant, hass_client_no_auth, webhook_entry: MockConfigEntry
) -> None:
    """Пустое тело с верной подписью → 400, событий нет."""
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    resp = await _post(hass_client_no_auth, b"")
    await hass.async_block_till_done()
    assert resp.status == 400
    assert not bus_events


async def test_entry_id_in_payload_cannot_be_spoofed(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
) -> None:
    """entry_id на шине — всегда настоящий, даже если он есть в payload."""
    freezer.move_to(NOW)
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    await _post(hass_client_no_auth, _body(entry_id="spoofed"))
    await hass.async_block_till_done()
    assert bus_events[0].data["entry_id"] == webhook_entry.entry_id


async def test_cloudhook_body_too_large(
    hass: HomeAssistant, webhook_entry: MockConfigEntry
) -> None:
    """Cloudhook (MockRequest без content_length): >64 КБ → 413 без обработки."""
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    body = _body(pad="x" * (64 * 1024))
    resp = await ha_webhook.async_handle_webhook(
        hass,
        WEBHOOK_ID,
        MockRequest(
            content=body,
            mock_source="cloud",
            method="POST",
            headers={"X-Tracker-Signature": _sign(body)},
        ),
    )
    await hass.async_block_till_done()
    assert resp.status == 413
    assert not bus_events


async def test_reconfigured_secret_applies_immediately(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
) -> None:
    """После смены секрета старый даёт 401, новый принимается без перезапуска."""
    freezer.move_to(NOW)
    hass.config.external_url = EXTERNAL_URL
    await setup_entry(hass, webhook_entry)
    new_secret = "ab" * 32
    result = await webhook_entry.start_reconfigure_flow(hass)
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_WEBHOOK_SECRET: new_secret}
    )
    await hass.async_block_till_done()

    bus_events = async_capture_events(hass, "tracker_ru_event")
    resp = await _post(hass_client_no_auth, _body())
    assert resp.status == 401
    resp = await _post(hass_client_no_auth, _body(), new_secret)
    await hass.async_block_till_done()
    assert resp.status == 200
    assert len(bus_events) == 1


@pytest.mark.parametrize(
    ("secret", "valid"),
    [
        ("5E" * 32, True),
        ("\t" + "5e" * 32 + "\n", True),
        ("5e" * 31 + "5", False),  # 63 символа
        ("5e" * 32 + "5", False),  # 65 символов
        ("5g" * 32, False),  # не hex
        ("sha256=" + "5e" * 32, False),
    ],
)
async def test_secret_format(hass: HomeAssistant, secret: str, *, valid: bool) -> None:
    """Секрет — ровно 64 hex, регистр и пробелы по краям не важны."""
    hass.config.external_url = EXTERNAL_URL
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "webhook"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_WEBHOOK_SECRET: secret}
    )
    if valid:
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_WEBHOOK_SECRET] == WEBHOOK_SECRET
    else:
        assert result["errors"] == {CONF_WEBHOOK_SECRET: "invalid_secret"}


async def test_cloudhook_created_once_and_kept(
    hass: HomeAssistant, fake_cloud: ModuleType
) -> None:
    """Неверный секрет и повтор: cloudhook создан один раз и не удалён после entry."""
    hass.config.components.add("cloud")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "webhook"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_WEBHOOK_SECRET: "bad"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_WEBHOOK_SECRET: WEBHOOK_SECRET}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    fake_cloud.async_get_or_create_cloudhook.assert_awaited_once()
    assert (
        fake_cloud.async_get_or_create_cloudhook.await_args.args[1]
        == (result["data"][CONF_WEBHOOK_ID])
    )
    fake_cloud.async_delete_cloudhook.assert_not_awaited()


async def test_remove_cloudhook_entry_without_cloud(
    hass: HomeAssistant, webhook_entry: MockConfigEntry
) -> None:
    """Cloudhook-entry удаляется, даже если облако уже не загружено."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=webhook_entry.title,
        data={**webhook_entry.data, CONF_CLOUDHOOK: True},
    )
    await setup_entry(hass, entry)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_remove_entries_clears_repair_issues(  # noqa: PLR0917
    hass: HomeAssistant,
    hass_client_no_auth,
    aioclient_mock: AiohttpClientMocker,
    webhook_entry: MockConfigEntry,
    api_entry: MockConfigEntry,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Удаление entry каждого типа снимает её repair-issues."""
    aioclient_mock.post(PING_URL, status=404)
    await setup_entry(hass, heartbeat_entry)
    aioclient_mock.get(API_URLS, status=403, json={"code": "requires_pro"})
    await setup_entry(hass, api_entry)
    await setup_entry(hass, webhook_entry)
    await _post(hass_client_no_auth, _body(), "ff" * 32)

    issues = ir.async_get(hass)
    expected = {
        f"monitor_not_found_{heartbeat_entry.entry_id}",
        f"requires_pro_{api_entry.entry_id}",
        f"bad_signature_{webhook_entry.entry_id}",
    }
    assert expected <= {issue_id for _, issue_id in issues.issues}

    for entry in (heartbeat_entry, api_entry, webhook_entry):
        assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not {issue_id for _, issue_id in issues.issues} & expected


async def test_webhook_received_restored_after_restart(
    hass: HomeAssistant, webhook_entry: MockConfigEntry
) -> None:
    """«Вебхук получен» переживает рестарт HA до первого нового события."""
    restored = "2026-11-29T10:00:00+00:00"
    sensor = "sensor.tracker_ru_webhook_webhook_received"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(sensor, restored),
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
    await setup_entry(hass, webhook_entry)
    assert hass.states.get(sensor).state == restored


@pytest.mark.parametrize(
    ("timestamp", "retry_after"),
    [
        # Обычная отправка: повтор ровно на границе окна — всё ещё дубль.
        (NOW, timedelta(minutes=15)),
        # Часы Tracker.ru впереди на 10 минут: окно тела кончается через 25 минут,
        # отпечаток должен жить столько же, а не 15 минут от приёма.
        ("2026-11-30T12:10:00Z", timedelta(minutes=20)),
        ("2026-11-30T12:10:00Z", timedelta(minutes=25)),
    ],
)
async def test_dedup_lives_until_body_window_ends(  # noqa: PLR0917
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
    timestamp: str,
    retry_after: timedelta,
) -> None:
    """Повтор, который ещё проходит проверку свежести, всегда ловится дедупом."""
    freezer.move_to(NOW)
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    body = _body("url.down", timestamp=timestamp, url_id=5)
    await _post(hass_client_no_auth, body)
    freezer.tick(retry_after)
    resp = await _post(hass_client_no_auth, body)
    await hass.async_block_till_done()
    assert resp.status == 200
    assert len(bus_events) == 1


async def test_concurrent_duplicates_processed_once(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
) -> None:
    """Одно тело двумя параллельными запросами → одно событие."""
    freezer.move_to(NOW)
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    body = _body("url.down", url_id=5)
    responses = await asyncio.gather(
        *(_post(hass_client_no_auth, body) for _ in range(3))
    )
    await hass.async_block_till_done()
    assert [resp.status for resp in responses] == [200, 200, 200]
    assert len(bus_events) == 1


async def test_rejected_body_does_not_poison_dedup(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
) -> None:
    """Тело с неверной подписью не запоминается: верная доставка того же тела проходит.

    Иначе чужой без секрета мог бы заранее «погасить» настоящее событие.
    """
    freezer.move_to(NOW)
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    body = _body("url.down", url_id=5)
    resp = await _post(hass_client_no_auth, body, "ff" * 32)
    assert resp.status == 401
    resp = await _post(hass_client_no_auth, body)
    await hass.async_block_till_done()
    assert resp.status == 200
    assert len(bus_events) == 1


async def test_duplicate_does_not_touch_received_sensor(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
) -> None:
    """Повтор не обновляет «Вебхук получен» и не дёргает event-сущность."""
    freezer.move_to(NOW)
    await setup_entry(hass, webhook_entry)
    body = _body("url.down", url_id=5)
    await _post(hass_client_no_auth, body)
    await hass.async_block_till_done()
    sensor = "sensor.tracker_ru_webhook_webhook_received"
    event = "event.tracker_ru_webhook_events"
    before = (hass.states.get(sensor).state, hass.states.get(event).state)

    freezer.tick(timedelta(seconds=30))
    await _post(hass_client_no_auth, body)
    await hass.async_block_till_done()
    assert (hass.states.get(sensor).state, hass.states.get(event).state) == before
