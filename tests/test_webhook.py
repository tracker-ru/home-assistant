"""Тесты вебхука: config flow, приём, подпись, refresh API-entry."""

from __future__ import annotations

from datetime import timedelta
import hashlib
import hmac
import json
import sys
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from homeassistant.components import webhook as ha_webhook
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from homeassistant.util.aiohttp import MockRequest

from custom_components.tracker_ru.const import (
    CONF_CLOUDHOOK,
    CONF_KIND,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    DOMAIN,
    KIND_API,
    KIND_WEBHOOK,
)
from custom_components.tracker_ru.webhook import DEDUP_MAX_SIZE, WebhookReceiver

from .conftest import (
    WEBHOOK_ID,
    WEBHOOK_SECRET,
    entity_id,
    mock_api,
    setup_entry,
    url_resource,
)

EXTERNAL_URL = "https://ha.example.test"
CLOUDHOOK_URL = "https://hooks.nabu.casa/abc"


def _sign(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _now() -> str:
    return dt_util.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def _payload(event: str = "test", **extra) -> bytes:
    # Как PHP json_encode: слеши экранированы — подпись считается по сырому телу.
    data = {
        "event": event,
        "url": "https://example.com",
        "url_id": None,
        "timestamp": _now(),
    } | extra
    return json.dumps(data).replace("/", "\\/").encode()


@pytest.fixture
def fake_cloud(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Подменить модуль cloud (его зависимостей нет в тестовом окружении)."""
    module = ModuleType("homeassistant.components.cloud")
    module.async_active_subscription = MagicMock(return_value=True)
    module.async_is_connected = MagicMock(return_value=True)
    module.async_get_or_create_cloudhook = AsyncMock(return_value=CLOUDHOOK_URL)
    module.async_delete_cloudhook = AsyncMock()
    monkeypatch.setitem(sys.modules, "homeassistant.components.cloud", module)
    return module


async def _start_webhook_flow(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert "webhook" in result["menu_options"]
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "webhook"}
    )


async def _post(
    hass_client_no_auth,
    body: bytes,
    signature: str | None = None,
    *,
    signed: bool = True,
):
    client = await hass_client_no_auth()
    headers = {"Content-Type": "application/json"}
    if signed:
        headers["X-Tracker-Signature"] = _sign(body) if signature is None else signature
    return await client.post(f"/api/webhook/{WEBHOOK_ID}", data=body, headers=headers)


@pytest.mark.parametrize("external_url", [None, "http://ha.example.test"])
async def test_flow_requires_external_https(
    hass: HomeAssistant, external_url: str | None
) -> None:
    """Без внешнего HTTPS форма не проходит."""
    hass.config.external_url = external_url
    result = await _start_webhook_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_external_https"


async def test_flow_creates_entry(hass: HomeAssistant) -> None:
    """Внешний HTTPS → адрес в описании, неверный секрет отклонён, верный — entry."""
    hass.config.external_url = EXTERNAL_URL
    result = await _start_webhook_flow(hass)
    assert result["type"] is FlowResultType.FORM
    url = result["description_placeholders"]["webhook_url"]
    assert url.startswith(f"{EXTERNAL_URL}/api/webhook/")
    webhook_id = url.rsplit("/", 1)[1]
    assert len(webhook_id) == 64

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_WEBHOOK_SECRET: "short"}
    )
    assert result["errors"] == {CONF_WEBHOOK_SECRET: "invalid_secret"}
    # Адрес не перегенерируется между показами формы.
    assert result["description_placeholders"]["webhook_url"] == url

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_WEBHOOK_SECRET: f" {WEBHOOK_SECRET.upper()} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_KIND: KIND_WEBHOOK,
        CONF_WEBHOOK_ID: webhook_id,
        CONF_WEBHOOK_SECRET: WEBHOOK_SECRET,
        CONF_CLOUDHOOK: False,
    }
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id is None
    # У вебхука нет options flow — только reconfigure.
    assert entry.supports_options is False


async def test_flow_cloudhook(hass: HomeAssistant, fake_cloud: ModuleType) -> None:
    """Nabu Casa → cloudhook; удаление entry удаляет cloudhook."""
    hass.config.components.add("cloud")
    result = await _start_webhook_flow(hass)
    assert result["description_placeholders"]["webhook_url"] == CLOUDHOOK_URL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_WEBHOOK_SECRET: WEBHOOK_SECRET}
    )
    entry = result["result"]
    assert entry.data[CONF_CLOUDHOOK] is True
    webhook_id = entry.data[CONF_WEBHOOK_ID]
    fake_cloud.async_get_or_create_cloudhook.assert_awaited_once_with(hass, webhook_id)

    assert await hass.config_entries.async_remove(entry.entry_id)
    fake_cloud.async_delete_cloudhook.assert_awaited_once_with(hass, webhook_id)


async def test_flow_cloud_not_connected(
    hass: HomeAssistant, fake_cloud: ModuleType
) -> None:
    """Подписка есть, облако не на связи → abort."""
    hass.config.components.add("cloud")
    fake_cloud.async_is_connected.return_value = False
    result = await _start_webhook_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cloud_not_connected"


async def test_reconfigure_updates_secret(
    hass: HomeAssistant, webhook_entry: MockConfigEntry
) -> None:
    """Reconfigure меняет только секрет, адрес — тот же."""
    hass.config.external_url = EXTERNAL_URL
    await setup_entry(hass, webhook_entry)
    result = await webhook_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure_webhook"
    assert result["description_placeholders"]["webhook_url"] == (
        f"{EXTERNAL_URL}/api/webhook/{WEBHOOK_ID}"
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_WEBHOOK_SECRET: "x"}
    )
    assert result["errors"] == {CONF_WEBHOOK_SECRET: "invalid_secret"}

    new_secret = "ab" * 32
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_WEBHOOK_SECRET: new_secret}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert webhook_entry.data[CONF_WEBHOOK_SECRET] == new_secret
    assert webhook_entry.data[CONF_WEBHOOK_ID] == WEBHOOK_ID


async def test_reconfigure_aborts(
    hass: HomeAssistant,
    webhook_entry: MockConfigEntry,
    fake_cloud: ModuleType,
) -> None:
    """Reconfigure вебхука без внешнего адреса или облака → abort."""
    await setup_entry(hass, webhook_entry)
    result = await webhook_entry.start_reconfigure_flow(hass)
    assert result["reason"] == "no_external_https"

    hass.config_entries.async_update_entry(
        webhook_entry, data={**webhook_entry.data, CONF_CLOUDHOOK: True}
    )
    result = await webhook_entry.start_reconfigure_flow(hass)
    assert result["reason"] == "cloud_not_connected"


async def test_valid_test_event(
    hass: HomeAssistant, hass_client_no_auth, webhook_entry: MockConfigEntry
) -> None:
    """Валидная подпись → 200, событие в event-сущности, на шине и «Вебхук получен»."""
    await setup_entry(hass, webhook_entry)
    received = entity_id(hass, "sensor", f"{webhook_entry.entry_id}_webhook_received")
    events_entity = entity_id(hass, "event", f"{webhook_entry.entry_id}_events")
    assert hass.states.get(received).state == STATE_UNKNOWN
    bus_events = async_capture_events(hass, "tracker_ru_event")

    resp = await _post(hass_client_no_auth, _payload("test", test=True))
    await hass.async_block_till_done()

    assert resp.status == 200
    assert hass.states.get(received).state != STATE_UNKNOWN
    state = hass.states.get(events_entity)
    assert state.attributes["event_type"] == "test"
    assert state.attributes["url"] == "https://example.com"
    assert len(bus_events) == 1
    assert bus_events[0].data["event"] == "test"
    assert bus_events[0].data["entry_id"] == webhook_entry.entry_id


async def test_url_down_event(
    hass: HomeAssistant, hass_client_no_auth, webhook_entry: MockConfigEntry
) -> None:
    """url.down — в event-сущности с полями payload."""
    await setup_entry(hass, webhook_entry)
    body = _payload("url.down", url_id=5, status=503, regions=[{"code": "msk"}])
    resp = await _post(hass_client_no_auth, body)
    await hass.async_block_till_done()
    assert resp.status == 200
    state = hass.states.get(
        entity_id(hass, "event", f"{webhook_entry.entry_id}_events")
    )
    assert state.attributes["event_type"] == "url.down"
    assert state.attributes["status"] == 503
    assert state.attributes["regions"] == [{"code": "msk"}]


async def test_bad_signature(
    hass: HomeAssistant, hass_client_no_auth, webhook_entry: MockConfigEntry
) -> None:
    """Неверная подпись → 401 и repair-issue; верная снимает issue."""
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    issue_id = f"bad_signature_{webhook_entry.entry_id}"

    for signature in ("sha256=" + "0" * 64, "", _sign(_payload(), "ff" * 32)):
        resp = await _post(hass_client_no_auth, _payload(), signature)
        assert resp.status == 401
        assert await resp.text() == ""
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    assert not bus_events

    resp = await _post(hass_client_no_auth, _payload())
    await hass.async_block_till_done()
    assert resp.status == 200
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize(
    "body",
    [
        _payload("reminder"),
        _payload("heartbeat.down"),
        b"[1, 2]",
    ],
)
async def test_unknown_event_ignored(
    hass: HomeAssistant,
    hass_client_no_auth,
    webhook_entry: MockConfigEntry,
    body: bytes,
) -> None:
    """Неизвестное событие → 200 и игнор."""
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    resp = await _post(hass_client_no_auth, body)
    await hass.async_block_till_done()
    assert resp.status == 200
    assert not bus_events


async def test_invalid_json(
    hass: HomeAssistant, hass_client_no_auth, webhook_entry: MockConfigEntry
) -> None:
    """Подписанный не-JSON → 400."""
    await setup_entry(hass, webhook_entry)
    resp = await _post(hass_client_no_auth, b"not json")
    assert resp.status == 400


async def test_body_too_large(
    hass: HomeAssistant, hass_client_no_auth, webhook_entry: MockConfigEntry
) -> None:
    """Тело больше 64 КБ отклоняется до проверки подписи; 64 КБ — принимается."""
    await setup_entry(hass, webhook_entry)
    big = _payload("test", pad="x" * (64 * 1024))
    resp = await _post(hass_client_no_auth, big)
    assert resp.status == 413
    assert not ir.async_get(hass).issues

    head = _payload("test", pad="")
    exact = head.replace(
        b'"pad": ""', b'"pad": "' + b"x" * (64 * 1024 - len(head)) + b'"'
    )
    assert len(exact) == 64 * 1024
    resp = await _post(hass_client_no_auth, exact)
    assert resp.status == 200


async def test_body_too_large_chunked(
    hass: HomeAssistant, hass_client_no_auth, webhook_entry: MockConfigEntry
) -> None:
    """Без Content-Length (chunked) лимит тоже работает."""
    await setup_entry(hass, webhook_entry)
    client = await hass_client_no_auth()

    async def chunks():
        for _ in range(20):
            yield b"x" * 8192

    resp = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        data=chunks(),
        headers={"X-Tracker-Signature": "sha256=" + "0" * 64},
    )
    assert resp.status == 413


async def test_refresh_only_api_entries_with_url(
    hass: HomeAssistant,
    hass_client_no_auth,
    aioclient_mock: AiohttpClientMocker,
    webhook_entry: MockConfigEntry,
    api_entry: MockConfigEntry,
) -> None:
    """url_id есть только в одной API-entry → refresh только у неё."""
    mock_api(aioclient_mock, urls=[url_resource(5)])
    await setup_entry(hass, api_entry)
    other = MockConfigEntry(
        domain=DOMAIN,
        title="Tracker.ru API 2",
        unique_id="99",
        data={CONF_KIND: KIND_API, "api_token": "99|" + "q" * 40},
        options={"scan_interval": 60},
    )
    await setup_entry(hass, other)
    other.runtime_data.data.urls.clear()
    await setup_entry(hass, webhook_entry)

    with (
        patch.object(
            api_entry.runtime_data, "async_request_refresh", AsyncMock()
        ) as first,
        patch.object(
            other.runtime_data, "async_request_refresh", AsyncMock()
        ) as second,
    ):
        await _post(hass_client_no_auth, _payload("url.down", url_id=5))
        await hass.async_block_till_done()
        first.assert_awaited_once()
        second.assert_not_awaited()

        first.reset_mock()
        await _post(hass_client_no_auth, _payload("url.recovery", url_id=6))
        await _post(hass_client_no_auth, _payload("test", url_id=None))
        await hass.async_block_till_done()
        first.assert_not_awaited()
        second.assert_not_awaited()


async def test_unload_unregisters_webhook(
    hass: HomeAssistant, hass_client_no_auth, webhook_entry: MockConfigEntry
) -> None:
    """Выгрузка снимает регистрацию: POST на старый id не обрабатывается."""
    await setup_entry(hass, webhook_entry)
    assert WEBHOOK_ID in hass.data["webhook"]
    assert await hass.config_entries.async_unload(webhook_entry.entry_id)
    assert WEBHOOK_ID not in hass.data["webhook"]

    bus_events = async_capture_events(hass, "tracker_ru_event")
    resp = await _post(hass_client_no_auth, _payload())
    await hass.async_block_till_done()
    assert resp.status == 200
    assert not bus_events


async def _cloud_post(hass: HomeAssistant, body: bytes, signature: str):
    """Запрос так, как его передаёт cloudhook Nabu Casa."""
    return await ha_webhook.async_handle_webhook(
        hass,
        WEBHOOK_ID,
        MockRequest(
            content=body,
            mock_source="cloud",
            method="POST",
            headers={"X-Tracker-Signature": signature},
        ),
    )


async def test_cloudhook_request(
    hass: HomeAssistant, webhook_entry: MockConfigEntry
) -> None:
    """MockRequest облака: без content_length, content — новый ридер на вызов."""
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    body = _payload("url.down", url_id=5, pad="x" * 20000)

    resp = await _cloud_post(hass, body, _sign(body))
    await hass.async_block_till_done()
    assert resp.status == 200
    assert len(bus_events) == 1
    state = hass.states.get(
        entity_id(hass, "event", f"{webhook_entry.entry_id}_events")
    )
    assert state.attributes["event_type"] == "url.down"

    resp = await _cloud_post(hass, body, "sha256=" + "0" * 64)
    await hass.async_block_till_done()
    assert resp.status == 401
    assert len(bus_events) == 1


@pytest.mark.parametrize(
    ("timestamp", "accepted"),
    [
        ("2026-11-30T11:46:00Z", True),  # ретрай Tracker.ru — 14 минут назад
        ("2026-11-30T12:14:00+00:00", True),  # формат Laravel, часы впереди
        ("2026-11-30T11:44:59Z", False),  # повтор старше 15 минут
        ("2026-11-30T12:15:01Z", False),
        ("2026-11-30T12:00:00", False),  # без часового пояса
        ("not a date", False),
        (None, False),
    ],
)
async def test_replay_rejected(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
    timestamp: str | None,
    *,
    accepted: bool,
) -> None:
    """Подписанное тело с timestamp дальше 15 минут → 200 без обработки."""
    freezer.move_to("2026-11-30T12:00:00Z")
    await setup_entry(hass, webhook_entry)
    bus_events = async_capture_events(hass, "tracker_ru_event")
    resp = await _post(hass_client_no_auth, _payload("test", timestamp=timestamp))
    await hass.async_block_till_done()
    # 200 в обоих случаях: на не-2xx Tracker.ru повторяет отправку.
    assert resp.status == 200
    assert len(bus_events) == int(accepted)


async def test_unsigned_request_no_issue(
    hass: HomeAssistant,
    hass_client_no_auth,
    webhook_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Без заголовка подписи — 401, но без repair и warning."""
    await setup_entry(hass, webhook_entry)
    resp = await _post(hass_client_no_auth, _payload(), signed=False)
    assert resp.status == 401
    assert not ir.async_get(hass).issues
    assert "подпись" not in caplog.text


async def test_bad_signature_warning_rate_limited(
    hass: HomeAssistant,
    hass_client_no_auth,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Warning о неверной подписи — не чаще раза в 10 минут."""
    await setup_entry(hass, webhook_entry)

    def warnings() -> int:
        return sum(
            r.levelname == "WARNING" and "подпись не сходится" in r.getMessage()
            for r in caplog.records
        )

    bad = "sha256=" + "0" * 64
    for _ in range(3):
        await _post(hass_client_no_auth, _payload(), bad)
    assert warnings() == 1

    freezer.tick(timedelta(minutes=9))
    await _post(hass_client_no_auth, _payload(), bad)
    assert warnings() == 1

    freezer.tick(timedelta(minutes=1))
    await _post(hass_client_no_auth, _payload(), bad)
    assert warnings() == 2


async def test_abandoned_flow_deletes_cloudhook(
    hass: HomeAssistant, fake_cloud: ModuleType
) -> None:
    """Flow брошен на шаге вебхука → cloudhook удалён."""
    hass.config.components.add("cloud")
    result = await _start_webhook_flow(hass)
    webhook_id = fake_cloud.async_get_or_create_cloudhook.await_args.args[1]
    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()
    fake_cloud.async_delete_cloudhook.assert_awaited_once_with(hass, webhook_id)


async def test_abandoned_flow_without_cloudhook(
    hass: HomeAssistant, fake_cloud: ModuleType
) -> None:
    """Брошенный flow со своим доменом — удалять в облаке нечего."""
    hass.config.external_url = EXTERNAL_URL
    result = await _start_webhook_flow(hass)
    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()
    fake_cloud.async_delete_cloudhook.assert_not_awaited()


async def test_dedup_expiry_and_size_limit(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    webhook_entry: MockConfigEntry,
) -> None:
    """Отпечаток живёт до конца окна свежести; кэш не растёт сверх лимита."""
    receiver = WebhookReceiver(hass, webhook_entry)
    until = dt_util.utcnow() + timedelta(minutes=15)
    assert not receiver._is_duplicate("a", until)
    assert receiver._is_duplicate("a", until)

    # После окна свежести отпечаток забыт.
    freezer.tick(timedelta(minutes=15, seconds=1))
    assert not receiver._is_duplicate("a", dt_util.utcnow() + timedelta(minutes=15))

    # Переполнение вытесняет самый старый отпечаток.
    until = dt_util.utcnow() + timedelta(minutes=15)
    for i in range(DEDUP_MAX_SIZE):
        receiver._is_duplicate(f"k{i}", until)
    assert len(receiver._seen) == DEDUP_MAX_SIZE
    assert "a" not in receiver._seen
    assert receiver._is_duplicate(f"k{DEDUP_MAX_SIZE - 1}", until)
