"""Видна ли tracker_ru в диалоге «Добавить интеграцию» и грузится ли её config flow.

Запуск: <venv>/bin/python -I scripts/check_add_dialog.py <каталог конфигурации HA>.
Код выхода 0 — интеграция в списке добавления. См. docs/live-check.md.
"""

import asyncio
import sys

from homeassistant import config_entries, loader
from homeassistant.core import HomeAssistant


async def main(config_dir: str) -> int:
    """Проверить tracker_ru в конфигурации HA без запуска и без входа в UI."""
    hass = HomeAssistant(config_dir)
    loader.async_setup(hass)
    # Диалог «Добавить интеграцию» строится по integration/descriptions.
    descriptions = await loader.async_get_integration_descriptions(hass)
    item = descriptions["custom"]["integration"].get("tracker_ru")
    integration = await loader.async_get_integration(hass, "tracker_ru")
    await integration.async_get_platform("config_flow")
    print(f"in_add_dialog={item is not None} description={item}")
    print(f"version={integration.version}")
    print(f"flow_handler_registered={'tracker_ru' in config_entries.HANDLERS}")
    await hass.async_stop(force=True)
    return 0 if item and item["config_flow"] else 1


sys.exit(asyncio.run(main(sys.argv[1])))
