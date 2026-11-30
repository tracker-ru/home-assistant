"""Общие фикстуры тестов."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tracker_ru.const import (
    CONF_INTERVAL,
    CONF_KIND,
    CONF_MESSAGE,
    CONF_PING_TOKEN,
    DOMAIN,
    KIND_HEARTBEAT,
)

# Фиктивный токен в реальном формате (32 hex).
PING_TOKEN = "0123456789abcdef0123456789abcdef"
PING_URL = f"https://hb.tracker.ru/ping/{PING_TOKEN}"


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
