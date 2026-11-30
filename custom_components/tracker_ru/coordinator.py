"""Координатор опроса API Tracker.ru."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import issues
from .api import (
    TrackerApiClient,
    TrackerApiError,
    TrackerAuthError,
    TrackerForbiddenError,
    TrackerRateLimitError,
)
from .const import CONF_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)


@dataclass
class TrackerData:
    """Снимок мониторов аккаунта: id → ресурс API."""

    urls: dict[int, dict[str, Any]] = field(default_factory=dict)
    heartbeats: dict[int, dict[str, Any]] = field(default_factory=dict)


class TrackerCoordinator(DataUpdateCoordinator[TrackerData]):
    """Опрос: `GET /api/urls` + `GET /api/heartbeats` за цикл."""

    config_entry: ConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: TrackerApiClient
    ) -> None:
        """Интервал опроса — из опций entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=entry.options[CONF_SCAN_INTERVAL]),
        )
        self.client = client

    async def _async_update_data(self) -> TrackerData:
        try:
            urls = await self.client.async_list("urls")
            heartbeats = await self.client.async_list("heartbeats")
        except TrackerAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except TrackerForbiddenError as err:
            if err.code == "requires_pro":
                issues.async_create(self.hass, issues.REQUIRES_PRO, self.config_entry)
                key = "requires_pro"
            elif err.code == "missing_ability":
                key = "missing_ability"
            else:
                key = "forbidden"
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=key) from err
        except TrackerRateLimitError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="rate_limited",
                retry_after=err.retry_after,
            ) from err
        except TrackerApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="api_error",
                translation_placeholders={"error": str(err)},
            ) from err
        issues.async_delete(self.hass, issues.REQUIRES_PRO, self.config_entry)
        return TrackerData(
            urls={item["id"]: item for item in urls},
            heartbeats={item["id"]: item for item in heartbeats},
        )
