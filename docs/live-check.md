# Живая проверка на Home Assistant в venv

Для разработчика и QA: поднять настоящий Home Assistant 2026.10.x рядом с репо, без Docker, и подключить интеграцию из рабочей копии.

Нужны Python 3.14 (`/opt/homebrew/bin/python3.14`), `uv`, свободный порт 8123 и интернет: при первом старте HA докачивает фронтенд и зависимости `default_config`.

## Поднять

Всё живёт вне репо, в каталоге `$L`. Например, в scratchpad сессии:

```bash
L=/private/tmp/claude-501/-Users-oleg-Projects-tracker-host-tracker/87550582-1530-4e91-b7e2-15b9a489ce0b/scratchpad/ha-live
REPO=/Users/oleg/Projects/tracker/home-assistant

mkdir -p "$L/config/custom_components"
uv venv -p /opt/homebrew/bin/python3.14 "$L/venv"
VIRTUAL_ENV="$L/venv" uv pip install homeassistant==2026.10.4
ln -sfn "$REPO/custom_components/tracker_ru" "$L/config/custom_components/tracker_ru"

"$L/venv/bin/hass" -c "$L/config"
```

Первый старт занимает несколько минут. HA готов, когда `curl -s -o /dev/null -w '%{http_code}' http://localhost:8123/` отвечает `302`. В `$L/config/home-assistant.log` должна быть строка `We found a custom integration tracker_ru`.

Интеграция подключена симлинком: правки в репо видны после перезапуска HA (Ctrl+C и снова `hass -c "$L/config"`).

## Проверить без входа в UI

```bash
"$L/venv/bin/python" -I "$REPO/scripts/check_add_dialog.py" "$L/config"
```

Ожидается `in_add_dialog=True` и `flow_handler_registered=True`, код выхода 0. Скрипт смотрит тот же список, по которому UI строит диалог «Добавить интеграцию».

## Открыть UI

1. http://localhost:8123 — при первом входе HA попросит создать владельца. Это локальная учётка тестового HA, к Tracker.ru не относится.
2. «Настройки» → «Устройства и службы» → «Добавить интеграцию» → Tracker.ru.

Подробные логи интеграции — добавить в `$L/config/configuration.yaml` и перезапустить HA:

```yaml
logger:
  default: warning
  logs:
    custom_components.tracker_ru: debug
```

## Ограничения

- Вебхук: Tracker.ru не доставляет на `localhost` и `http://`. Без внешнего HTTPS (Nabu Casa, свой домен, Tailscale Funnel) шаг вебхука закончится отказом «Нужен внешний HTTPS-адрес». Это ожидаемое поведение, а не ошибка стенда.
- Токены и секреты вводятся только через UI. HA хранит их в `$L/config/.storage`, в репо они не попадают.

## Убрать

Остановить HA (Ctrl+C) и удалить `$L` целиком: вместе с ним уйдут введённые токены.
