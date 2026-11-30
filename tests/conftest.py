"""Общие фикстуры тестов."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.tracker_ru.const import (
    CONF_API_TOKEN,
    CONF_CLOUDHOOK,
    CONF_INTERVAL,
    CONF_KIND,
    CONF_MESSAGE,
    CONF_PING_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    DOMAIN,
    KIND_API,
    KIND_HEARTBEAT,
    KIND_WEBHOOK,
)

# Фиктивный токен в реальном формате (32 hex).
PING_TOKEN = "0123456789abcdef0123456789abcdef"
PING_URL = f"https://hb.tracker.ru/ping/{PING_TOKEN}"
# Фиктивный PAT Sanctum в реальном формате: «id|40 символов».
API_TOKEN = "42|" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcd"
# Фиктивные id и секрет вебхука в реальных форматах (64 hex).
WEBHOOK_ID = "1a" * 32
WEBHOOK_SECRET = "5e" * 32
API_URLS = "https://tracker.ru/api/urls"
API_HEARTBEATS = "https://tracker.ru/api/heartbeats"


def url_resource(url_id: int = 1, **overrides) -> dict:
    """UrlResource из index: онлайн HTTPS-монитор."""
    return {
        "id": url_id,
        "url": f"https://site{url_id}.example",
        "display_name": None,
        "monitor_type": "http",
        "port": None,
        "period": 60,
        "active": True,
        "http_status": 200,
        "uptime": "99.95",  # DECIMAL без cast — строка, как на проде
        "error_status": None,
        "status_at": "2026-11-30T10:00:00+00:00",
        "error_at": None,
        "ssl_expired_at": "2027-02-01T00:00:00+00:00",
        "last_response_ms": 123,
        "is_shared": False,
        "basic_auth_user": "admin",
        "custom_headers": [{"name": "X-Key", "has_value": True}],
    } | overrides


def heartbeat_resource(hb_id: int = 7, **overrides) -> dict:
    """HeartbeatResource для read-токена (после W1 — без token/ping_url)."""
    return {
        "id": hb_id,
        "name": f"Бэкап {hb_id}",
        "slug": f"backup-{hb_id}",
        "period": 300,
        "grace_period": 60,
        "status": "up",
        "active": True,
        "last_ping_at": "2026-11-30T10:00:00+00:00",
        "next_expected_at": "2026-11-30T10:05:00+00:00",
        "uptime": "100.00",
        "created_at": "2026-11-01T00:00:00+00:00",
    } | overrides


def page(items: list[dict], current: int = 1, last: int = 1) -> dict:
    """Ответ пагинированного index Laravel."""
    return {
        "data": items,
        "links": {},
        "meta": {"current_page": current, "last_page": last, "per_page": 100},
    }


def mock_api(
    aioclient_mock,
    urls: list[dict] | None = None,
    heartbeats: list[dict] | None = None,
) -> None:
    """Зарегистрировать ответы index для urls и heartbeats."""
    aioclient_mock.get(API_URLS, json=page([url_resource()] if urls is None else urls))
    aioclient_mock.get(
        API_HEARTBEATS,
        json=page([heartbeat_resource()] if heartbeats is None else heartbeats),
    )


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Разрешить загрузку custom_components во всех тестах."""
    return


@pytest.fixture
def heartbeat_options() -> dict:
    """Опции heartbeat-entry по умолчанию."""
    return {CONF_INTERVAL: 60, CONF_MESSAGE: ""}


@pytest.fixture
def heartbeat_entry(heartbeat_options: dict) -> MockConfigEntry:
    """Heartbeat-entry (ещё не добавлена в hass)."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Heartbeat 0123…",
        unique_id="hb-unique",
        data={CONF_KIND: KIND_HEARTBEAT, CONF_PING_TOKEN: PING_TOKEN},
        options=heartbeat_options,
    )


@pytest.fixture
def api_entry() -> MockConfigEntry:
    """API-entry (ещё не добавлена в hass)."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Tracker.ru API",
        unique_id="42",
        data={CONF_KIND: KIND_API, CONF_API_TOKEN: API_TOKEN},
        options={CONF_SCAN_INTERVAL: 60},
    )


def entity_id(hass, platform: str, unique_id: str) -> str | None:
    """entity_id по unique_id из реестра."""
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)


async def setup_entry(hass, entry: MockConfigEntry) -> None:
    """Добавить entry в hass и дождаться setup."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def find_device(hass, identifier: str) -> dr.DeviceEntry | None:
    """Устройство по идентификатору домена (совместимо с HA 2026.3 и новее)."""
    registry = dr.async_get(hass)
    return next(
        (
            device
            for entry in hass.config_entries.async_entries(DOMAIN)
            for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
            if (DOMAIN, identifier) in device.identifiers
        ),
        None,
    )


@pytest.fixture
def webhook_entry() -> MockConfigEntry:
    """Вебхук-entry (ещё не добавлена в hass)."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Tracker.ru Webhook",
        data={
            CONF_KIND: KIND_WEBHOOK,
            CONF_WEBHOOK_ID: WEBHOOK_ID,
            CONF_WEBHOOK_SECRET: WEBHOOK_SECRET,
            CONF_CLOUDHOOK: False,
        },
    )
