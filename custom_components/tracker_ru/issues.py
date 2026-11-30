"""Repair-issues интеграции (без fix-flow, только уведомление)."""

from __future__ import annotations

from typing import Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

MONITOR_NOT_FOUND: Final = "monitor_not_found"
NEEDS_SECRET: Final = "needs_secret"  # noqa: S105 — ключ issue

REQUIRES_PRO: Final = "requires_pro"
BAD_SIGNATURE: Final = "bad_signature"

ALL_ISSUES: Final = (MONITOR_NOT_FOUND, NEEDS_SECRET, REQUIRES_PRO, BAD_SIGNATURE)


def _issue_id(issue: str, entry: ConfigEntry) -> str:
    return f"{issue}_{entry.entry_id}"


@callback
def async_create(hass: HomeAssistant, issue: str, entry: ConfigEntry) -> None:
    """Создать (или обновить) repair-issue для entry."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue_id(issue, entry),
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=issue,
        translation_placeholders={"title": entry.title},
    )


@callback
def async_delete(hass: HomeAssistant, issue: str, entry: ConfigEntry) -> None:
    """Снять repair-issue entry, если он есть."""
    ir.async_delete_issue(hass, DOMAIN, _issue_id(issue, entry))


@callback
def async_delete_all(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Снять все repair-issues entry (при удалении entry)."""
    for issue in ALL_ISSUES:
        async_delete(hass, issue, entry)
