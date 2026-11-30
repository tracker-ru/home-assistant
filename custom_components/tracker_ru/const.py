"""Константы интеграции Tracker.ru."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "tracker_ru"

HEARTBEAT_BASE_URL: Final = "https://hb.tracker.ru"
API_BASE_URL: Final = "https://tracker.ru"

CONF_KIND: Final = "kind"
KIND_HEARTBEAT: Final = "heartbeat"
KIND_API: Final = "api"
KIND_WEBHOOK: Final = "webhook"

CONF_PING_TOKEN: Final = "ping_token"
CONF_PING_URL: Final = "ping_url"
CONF_INTERVAL: Final = "interval"
CONF_MESSAGE: Final = "message"

CONF_API_TOKEN: Final = "api_token"
CONF_SCAN_INTERVAL: Final = "scan_interval"

CONF_WEBHOOK_ID: Final = "webhook_id"
CONF_WEBHOOK_SECRET: Final = "webhook_secret"
CONF_CLOUDHOOK: Final = "cloudhook"

WEBHOOK_MAX_BODY: Final = 64 * 1024
# Устройство монитора удаляется, если монитора нет в стольких опросах подряд.
STALE_DEVICE_POLLS: Final = 2
# Подписанное тело старше — повтор: ретраи Tracker.ru укладываются в минуту.
WEBHOOK_MAX_AGE: Final = timedelta(minutes=15)
EVENT_TRACKER_RU: Final = "tracker_ru_event"
WEBHOOK_EVENT_TYPES: Final = (
    "url.down",
    "url.recovery",
    "ssl.expiring",
    "ssl.renewed",
    "apdex.degraded",
    "apdex.recovered",
    "test",
)

DEFAULT_PING_INTERVAL: Final = 60
MIN_PING_INTERVAL: Final = 30
MAX_PING_INTERVAL: Final = 86400

DEFAULT_SCAN_INTERVAL: Final = 60
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 3600

API_TIMEOUT: Final = 15
API_PER_PAGE: Final = 100

# Таймаут HTTP всегда меньше минимального интервала пинга.
PING_TIMEOUT: Final = 10
PING_RETRY_DELAY: Final = 10
MESSAGE_MAX_LENGTH: Final = 64

SERVICE_PING: Final = "ping"
SERVICE_PAUSE_MONITOR: Final = "pause_monitor"
SERVICE_RESUME_MONITOR: Final = "resume_monitor"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_MESSAGE: Final = "message"
