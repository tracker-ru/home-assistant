"""Config flow интеграции Tracker.ru."""

from __future__ import annotations

from homeassistant.config_entries import ConfigFlow

from .const import DOMAIN


class TrackerRuConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow Tracker.ru."""

    VERSION = 1
