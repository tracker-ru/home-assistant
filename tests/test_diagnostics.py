"""Тесты diagnostics: ни одного секрета в выдаче."""

from __future__ import annotations

import json

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from homeassistant.core import HomeAssistant

from custom_components.tracker_ru.diagnostics import _host_only

from .conftest import (
    API_TOKEN,
    PING_TOKEN,
    PING_URL,
    WEBHOOK_ID,
    WEBHOOK_SECRET,
    heartbeat_resource,
    mock_api,
    setup_entry,
    url_resource,
)

# Ping-токен чужого монитора, если сервер всё же его отдал (токен с manage).
LEAKED_HB_TOKEN = "fe" * 16
SECRETS = (
    PING_TOKEN,
    API_TOKEN,
    API_TOKEN.split("|", 1)[1],
    WEBHOOK_ID,
    WEBHOOK_SECRET,
    LEAKED_HB_TOKEN,
    "admin",  # basic_auth_user
    "X-Key",  # имя кастомного заголовка
    # Части адреса монитора, кроме scheme+host.
    "user:pass",
    "url-secret",
    "/private/path",
    "секрет-страницы",  # текст ошибки и ключевое слово
)
MONITOR_URL = "https://user:pass@site1.example/private/path?token=url-secret#frag"


def _assert_no_secrets(diagnostics: dict) -> str:
    dump = json.dumps(diagnostics, default=str)
    for secret in SECRETS:
        assert secret not in dump
    assert "/ping/" not in dump
    return dump


async def test_heartbeat_diagnostics(
    hass: HomeAssistant,
    hass_client,
    aioclient_mock: AiohttpClientMocker,
    heartbeat_entry: MockConfigEntry,
) -> None:
    """Heartbeat: ping_token и имя записи (в нём начало токена) скрыты."""
    aioclient_mock.post(PING_URL, status=200)
    await setup_entry(hass, heartbeat_entry)
    result = await get_diagnostics_for_config_entry(hass, hass_client, heartbeat_entry)
    dump = _assert_no_secrets(result)
    assert result["entry"]["data"]["ping_token"] == "**REDACTED**"
    assert result["entry"]["title"] == "**REDACTED**"
    assert heartbeat_entry.title not in dump
    assert result["heartbeat"]["reachable"] is True
    assert result["heartbeat"]["last_result"] == "ok"


async def test_api_diagnostics(
    hass: HomeAssistant,
    hass_client,
    aioclient_mock: AiohttpClientMocker,
    api_entry: MockConfigEntry,
) -> None:
    """API: PAT, token/ping_url heartbeat и креды URL скрыты."""
    mock_api(
        aioclient_mock,
        urls=[
            url_resource(
                1,
                url=MONITOR_URL,
                error_status="Ключевое слово «секрет-страницы» не найдено",
                expected_keyword="секрет-страницы",
            )
        ],
        heartbeats=[
            heartbeat_resource(
                7,
                token=LEAKED_HB_TOKEN,
                ping_url=f"https://hb.tracker.ru/ping/{LEAKED_HB_TOKEN}",
            )
        ],
    )
    await setup_entry(hass, api_entry)
    result = await get_diagnostics_for_config_entry(hass, hass_client, api_entry)
    _assert_no_secrets(result)
    assert result["entry"]["data"]["api_token"] == "**REDACTED**"
    assert result["api"]["urls"][0]["url"] == "https://site1.example"
    assert result["api"]["urls"][0]["display_name"] is None
    assert result["api"]["urls"][0]["error_status"] == "**REDACTED**"
    assert result["api"]["urls"][0]["basic_auth_user"] == "**REDACTED**"
    assert result["api"]["heartbeats"][0]["token"] == "**REDACTED**"
    assert result["api"]["last_update_success"] is True


async def test_webhook_diagnostics(
    hass: HomeAssistant,
    hass_client,
    webhook_entry: MockConfigEntry,
) -> None:
    """Вебхук: webhook_id и секрет скрыты."""
    await setup_entry(hass, webhook_entry)
    result = await get_diagnostics_for_config_entry(hass, hass_client, webhook_entry)
    _assert_no_secrets(result)
    assert result["entry"]["data"]["webhook_id"] == "**REDACTED**"
    assert result["entry"]["data"]["webhook_secret"] == "**REDACTED**"
    assert result["webhook"] == {"cloudhook": False, "last_received": None}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (MONITOR_URL, "https://site1.example"),
        ("http://site.example:8080/a?b=c", "http://site.example"),
        ("db.example", "db.example"),  # TCP-монитор: голый хост
        ("10.0.0.1", "10.0.0.1"),
        ("http://[::1", None),  # невалидный адрес
        (None, None),
    ],
)
def test_host_only(value: object, expected: str | None) -> None:
    """В адресе остаются только scheme+host."""
    assert _host_only(value) == expected
