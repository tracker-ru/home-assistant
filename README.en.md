# Tracker.ru for Home Assistant

[Русская версия](README.md)

The integration connects Home Assistant to the [Tracker.ru](https://tracker.ru) monitoring service:

- Tracker.ru alerts you via Telegram, MAX or email when Home Assistant itself stops responding: the internet or power is down, the server hangs;
- the statuses of the websites and heartbeat monitors in your account become Home Assistant entities;
- Tracker.ru events ("site is down", "site is back up", "SSL expires soon") trigger automations.

Requires Home Assistant 2026.3.0 or newer.

## Installation

### Via HACS

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=tracker-ru&repository=home-assistant&category=integration)

1. Press the button above, or open HACS → ⋮ menu → "Custom repositories".
2. Add `https://github.com/tracker-ru/home-assistant` with the type "Integration".
3. Find Tracker.ru in HACS, install it and restart Home Assistant.

### Manually

1. Download the repository and copy the `custom_components/tracker_ru` folder into `custom_components/` of your Home Assistant configuration directory (where `configuration.yaml` lives).
2. Restart Home Assistant.

### Adding the integration

Settings → Devices & services → Add integration → Tracker.ru. The integration asks which mode to add. The modes are independent: you can combine them, and add heartbeat and webhook entries several times.

## Modes

| Mode | Tracker.ru plan | What you get |
|---|---|---|
| Heartbeat (Ping URL) | any | Home Assistant pings a heartbeat monitor. When the pings stop, Tracker.ru sends an alert |
| Monitor statuses (API) | Pro | A device with sensors for every monitor of the account, pausing URL monitors from Home Assistant |
| Webhook | Basic and above | Tracker.ru events arrive in Home Assistant immediately, without polling, for automations |

### Heartbeat

1. Create a heartbeat monitor in your Tracker.ru account and copy its Ping URL.
2. In Home Assistant choose "Heartbeat (Ping URL)" and paste the Ping URL or just its 32-character token.
3. Set the ping interval: 30 to 86400 seconds, 60 by default. It must not exceed the monitor period in your account; half of the period is optimal.
4. Optional: a message template. The message shows up in the ping history in your account. The template can use sensor states, for example `UPS: {{ states('sensor.ups_battery') }} %`. Up to 64 characters; the characters `< > & " '` are removed. If the template fails to render or a sensor in it is `unavailable`/`unknown`, the ping is still sent, just without a message.

When you add the entry, the integration sends a test ping. The monitor in your account moves from "new" to "up" — this is expected.

Entities:

- "Ping delivered" (`binary_sensor`) — Tracker.ru accepted the last ping;
- "Last ping" (`sensor`) — the time of the last accepted ping, kept across restarts.

If Tracker.ru answers "too many pings", the integration skips the next ping. On a network error or a Tracker.ru failure it retries once after 10 seconds, then keeps to the schedule.

The `tracker_ru.ping` action sends an unscheduled ping, for example when the power comes back after an outage:

```yaml
action: tracker_ru.ping
data:
  config_entry_id: 0123456789abcdef0123456789abcdef  # pick the entry in the editor
  message: "Power is back"
```

Without `message`, the message template from the entry settings is used. While a scheduled ping is in flight, or the integration is waiting to retry after a failure (up to 10 seconds), the action answers "A ping is already in progress" and sends nothing — call it again in a few seconds. The interval and the template can be changed in the entry's "Configure".

### Monitor statuses (API)

Requires the Pro plan and a Tracker.ru API token with these permissions:

- `urls:read` and `heartbeats:read` — required;
- `urls:write` — if you want to pause URL monitors from Home Assistant.

Create the token in your account: [Settings](https://tracker.ru/my/settings) → "API tokens" → "Create token". Tick the `urls:read` and `heartbeats:read` permissions, and `urls:write` for pausing. The token is shown only once: copy it right away.

No other permissions are needed. Create a dedicated token for Home Assistant: Home Assistant stores it in plain text in `.storage` and in backups. A dedicated token is easy to revoke without touching your other integrations.

Every monitor of the account, including those shared with you, gets a device with a link to the monitor page in your account.

URL monitors (HTTP and TCP):

- "Availability" (`binary_sensor`, connectivity). On — the monitor is up, off — it is down, and the "Error" attribute holds the error text. While the monitor is paused or not checked yet, the entity is unavailable;
- "Response code" — TCP monitors have no response code, so for them this sensor is disabled by default;
- "Response time", ms;
- "Uptime 7 days", %;
- "SSL expires" — only for `https://` monitors.

Heartbeat monitors:

- "Status" (`binary_sensor`) — on while pings arrive on time, off when the monitor is down. While the monitor is new or paused, the entity is unavailable;
- "Last ping" and "Next ping expected".

The integration polls the API every 60 seconds; change the interval in "Configure" (30 to 3600 seconds). Each poll makes two API requests. New monitors appear in Home Assistant without a restart. When a monitor is missing from two polls in a row (deleted, or no longer shared with you), its device is removed. After a single miss its entities only become unavailable.

The `tracker_ru.pause_monitor` and `tracker_ru.resume_monitor` actions pause and resume a URL monitor. They need the `urls:write` permission, and only a Home Assistant administrator can call them. Heartbeat monitors can only be paused in your Tracker.ru account: the action returns an error and leaves the monitor alone.

```yaml
action: tracker_ru.pause_monitor
data:
  device_id: 0123456789abcdef0123456789abcdef  # pick the monitor device in the editor
```

**One account — one API entry.** Home Assistant tells entries apart by the token number and cannot know that two tokens belong to the same account. Two entries with different tokens of one account create duplicate devices. When the token is revoked, Home Assistant asks for a new one itself (re-authentication). To replace a token in advance, use "Reconfigure", see "Changing the Ping URL, token or secret". Do not add a second entry instead.

### Webhook

Tracker.ru sends events to a Home Assistant address. Requires the Basic plan or above and an **external HTTPS address** of Home Assistant reachable from the internet:

- **Home Assistant Cloud (Nabu Casa)** — the integration creates a cloud address itself;
- **your own domain with HTTPS** — set it as the external URL in Settings → System → Network;
- **Tailscale Funnel** — the public HTTPS address of the Funnel, set as the external URL.

Local addresses (`192.168.*`, `homeassistant.local`), `http://` and Tailscale without Funnel will not work: Tracker.ru does not deliver webhooks to internal networks or without HTTPS.

Steps:

1. In Home Assistant choose "Webhook". The integration shows the webhook URL.
2. In your Tracker.ru account open Channels (`/my/channels`) and create a webhook with this URL and all events. The integration does not create the webhook in your account by itself.
3. Tracker.ru shows the secret once. Copy it and paste it into Home Assistant.
4. Press "Test" on the webhook in your account right away. The "Webhook received" sensor in Home Assistant updates.

**A wrong secret burns the delivery limit.** When the signature does not match, Home Assistant rejects the request and Tracker.ru retries three more times: four attempts per event. The limit is 30 attempts per hour per webhook. So right after adding the webhook, and after every secret change, check it with "Test".

If the secret was regenerated in your account, replace it via "Reconfigure", see below.

Entities:

- "Events" (`event`) — the last Tracker.ru event, with its data in the attributes;
- "Webhook received" (`sensor`) — the time of the last event with a valid signature.

Event types: `url.down`, `url.recovery`, `ssl.expiring`, `ssl.renewed`, `apdex.degraded`, `apdex.recovered`, and `test` from the "Test" button. The integration ignores unknown events. A repeated delivery of the same event fires once. This happens when Tracker.ru did not get a response and sent the event again, or when someone replays an intercepted request. Events sent more than 15 minutes ago are ignored, so the Home Assistant clock must be synchronized (NTP). The integration remembers received events until Home Assistant restarts or the entry is reloaded: a repeat that arrives right after that and within 15 minutes of sending fires again.

Every event is also fired on the Home Assistant bus as `tracker_ru_event`: the Tracker.ru data plus `entry_id`. Example automation:

```yaml
triggers:
  - trigger: event
    event_type: tracker_ru_event
    event_data:
      event: url.down
actions:
  - action: persistent_notification.create
    data:
      title: "Site is down"
      message: "{{ trigger.event.data.url }}: {{ trigger.event.data.status_text }}"
```

If Home Assistant also has an API entry, an event about a monitor refreshes its sensors right away instead of waiting for the next poll.

After removing a webhook entry, delete the webhook in your Tracker.ru account too.

## Changing the Ping URL, token or secret

Open Settings → Devices & services → Tracker.ru, press "⋮" on the entry → "Reconfigure". The entry, its devices, entities and history stay the same.

- **Heartbeat** — paste the new Ping URL or token, for example after the link was regenerated in your account. The integration sends a test ping, as when adding, and saves the link only if the ping is accepted.
- **API** — paste the new token. This is how to rotate a token on schedule without waiting for the old one to be revoked: create a new token in your account, replace it in Home Assistant, then revoke the old one. The token is checked as when adding. A token of another account is accepted too: the entry switches to that account, and the devices of the previous one are removed by the regular cleanup. Another account is better added as a separate entry.
- **Webhook** — paste the new secret and press "Test" on the webhook in your account right away.

The ping interval, message template and API polling interval are changed in "Configure", not here.

## Setup errors

| Message | What to do |
|---|---|
| Paste the Ping URL from the monitor page or its 32-character token. | Copy the whole Ping URL from the heartbeat monitor page in your account. |
| Monitor not found or disabled. Check the link in your Tracker.ru account. | The monitor was deleted, disabled, or its link was regenerated. Enable the monitor or take the current Ping URL. |
| The monitor requires a secret. This version of the integration does not support it. | Monitors with a secret header are not supported yet. |
| Too many requests to Tracker.ru. Try again in a minute. | Tracker.ru limited the request rate. Wait a minute and try again. |
| Tracker.ru is unavailable. Try again later. | No connection to Tracker.ru or a temporary failure. Check the internet connection of Home Assistant and try again. |
| This does not look like a Tracker.ru API token. | A token looks like `number\|string`. Paste it whole, including the number and the vertical bar. |
| The token is invalid or revoked. | Create a new token in your account. |
| The API is available on the Pro plan. | The API mode works on the Pro plan only. On other plans use heartbeat and webhook. |
| The token lacks permissions: urls:read and heartbeats:read are required. | Create a token with the `urls:read` and `heartbeats:read` permissions. |
| Tracker.ru denied access with this token. | Tracker.ru refused without a reason. Create a new token; if that does not help, contact support. |
| The secret must be 64 characters (0–9, a–f). | Paste the whole webhook secret. |
| This monitor is already added. | This heartbeat monitor, or a token with this number, is already set up in Home Assistant. Change the Ping URL or token via "Reconfigure" on the existing entry. |
| Home Assistant needs an external HTTPS address (Nabu Casa or your own domain): Tracker.ru does not deliver webhooks to local or http addresses. | Set up an external HTTPS address, see "Webhook". |
| Home Assistant Cloud is not connected. Connect it and try again. | You have a Nabu Casa subscription, but the cloud is offline. Connect it in Settings → Home Assistant Cloud. |

## Repairs

The integration raises issues in Settings → System → Repairs and clears them once the problem is gone:

- **heartbeat monitor not found** — Tracker.ru answers "not found" to the pings. The integration keeps pinging; the issue disappears after the first accepted ping. If the link was regenerated, paste the new one via "Reconfigure";
- **monitor requires a secret** — see the table above;
- **API requires the Pro plan** — the account moved from Pro to another plan. Monitor sensors are unavailable; heartbeat entries keep pinging;
- **webhook signature mismatch** — the secret in Home Assistant differs from the one in your account. Update it via "Reconfigure" and press "Test".

## Security

- The ping token, the API token, the webhook URL and the webhook secret are not written to the Home Assistant log. When a log line needs the ping token, only its first four characters are shown.
- Diagnostics ("Download diagnostics" on the entry) hide the tokens, the webhook URL and secret, and the basic auth logins, headers, error texts and keywords of monitors. Monitor addresses are reduced to the scheme and host.
- The webhook accepts only POST requests with a valid HMAC-SHA256 signature and a body of up to 64 KB.

## Support

Bugs and suggestions go to [issues](https://github.com/tracker-ru/home-assistant/issues). Attach the entry diagnostics to a bug report.

## License

[MIT](LICENSE)
