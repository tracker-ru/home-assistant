# Тест-план интеграции Tracker.ru для Home Assistant

Задача: tracker-ru/web#1718, шаг S8. Источники: технический дизайн `docs/plans/1718-home-assistant-architecture.md` (далее ARCH) и план `docs/plans/1718-home-assistant.md` в репозитории web.

Тесты: `pytest` + `pytest-homeassistant-custom-component`, прогон на HA 2026.3.1 (0.13.317) и 2026.10.4 (0.13.375). Живая проверка L1–L8 (план §7) идёт отдельно, на стенде; здесь только автотесты.

В колонке «Тест» указано `файл::тест` без префикса `tests/`. Тесты `test_edge_*` добавлены на шаге S8. Пометка «баг Bn, исправлен» ведёт на дефект из раздела «Найденные дефекты»: тест его воспроизводил и после фикса зелёный.

## 1. Config flow

### 1.1 Меню и heartbeat

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| CF1 | Меню: три режима | heartbeat, api, webhook | test_config_flow::test_heartbeat_flow_creates_entry, test_api::test_api_flow_creates_entry, test_webhook::test_flow_creates_entry |
| CF2 | Ping URL, голый токен, верхний регистр, пробелы, `/` в конце, http | токен извлечён, entry создана, `unique_id` — хеш, не токен | test_config_flow::test_heartbeat_flow_creates_entry |
| CF3 | Тестовый пинг: POST без тела, наш User-Agent | так и уходит | test_config_flow::test_heartbeat_flow_creates_entry |
| CF4 | Тестовый пинг 404 / 401 / 429 / 5xx / сеть / таймаут | `monitor_not_found` / `needs_secret` / `rate_limited` / `cannot_connect` | test_config_flow::test_heartbeat_flow_ping_errors |
| CF5 | Тестовый пинг 3xx (редирект не выполняется) | `cannot_connect`, entry нет | test_edge_heartbeat::test_flow_redirect_is_not_success |
| CF6 | Невалидный Ping URL: пусто, мусор, 16 hex, чужой домен, не-hex | `invalid_ping_url` | test_config_flow::test_heartbeat_flow_invalid_ping_url |
| CF7 | Синтаксически неверный шаблон | форма не проходит | test_config_flow::test_heartbeat_flow_invalid_template |
| CF8 | Повтор того же Ping URL | `already_configured` | test_config_flow::test_heartbeat_flow_already_configured |
| CF9 | Интервал 29 / 30 / 86400 / 86401 | границы включительно, вне — отказ без пинга | test_edge_heartbeat::test_flow_interval_boundaries |

### 1.2 API (Pro)

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| CA1 | Пробой `urls?per_page=1` + `heartbeats?per_page=1`, `Accept` и Bearer в каждом запросе | entry, `unique_id` = token_id | test_api::test_api_flow_creates_entry |
| CA2 | Ответ heartbeats с `token`/`ping_url` (manage) и без них (read после W1) | оба проходят | test_api::test_api_flow_creates_entry |
| CA3 | 403 `requires_pro` / `missing_ability` / без code; 401; 429; 500; 302 на `/login`; таймаут | свои ключи ошибок, без трейса | test_api::test_api_flow_errors |
| CA4 | Нет права `heartbeats:read` (вторая проба 403) | `missing_ability` | test_api::test_api_flow_missing_heartbeats_ability |
| CA5 | Токен не в формате PAT | `invalid_token`, запросов нет | test_api::test_api_flow_invalid_token_format |
| CA6 | Тот же токен или токен, уже поставленный ротацией в другую entry | `already_configured` | test_api::test_api_flow_already_configured, test_reconfigure::test_api_flow_rotated_token_already_configured |

### 1.3 Webhook

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| CW1 | Нет внешнего URL или он http | abort `no_external_https` | test_webhook::test_flow_requires_external_https |
| CW2 | Внешний HTTPS: адрес в форме, не меняется между показами; неверный секрет отклонён | entry с id из показанного адреса | test_webhook::test_flow_creates_entry |
| CW3 | Формат секрета: регистр, пробелы и табы по краям; 63 и 65 символов, не-hex, с префиксом `sha256=` | 64 hex принимаются, остальное — `invalid_secret` | test_edge_webhook::test_secret_format |
| CW4 | Nabu Casa: cloudhook; облако не на связи | cloudhook в адресе / abort `cloud_not_connected` | test_webhook::test_flow_cloudhook, test_webhook::test_flow_cloud_not_connected |
| CW5 | Cloudhook при неверном, затем верном секрете | создан один раз, совпадает с entry, после создания entry не удалён | test_edge_webhook::test_cloudhook_created_once_and_kept |
| CW6 | Flow брошен на шаге вебхука | cloudhook удалён; свой домен — удалять нечего | test_webhook::test_abandoned_flow_deletes_cloudhook, test_webhook::test_abandoned_flow_without_cloudhook |

## 2. Options, reconfigure, reauth

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| O1 | Options heartbeat: неверный шаблон, интервал 29 — отказ; верные — reload и сразу пинг | так | test_config_flow::test_heartbeat_options_flow |
| O2 | Новый интервал после reload действует | 60 → 120 с | test_edge_heartbeat::test_options_new_interval_applied |
| O3 | Options API: интервал опроса применяется | так | test_coordinator::test_api_options_flow |
| O4 | Options API: 29 / 30 / 3600 / 3601 | границы включительно | test_edge_api::test_scan_interval_boundaries |
| O5 | У вебхука нет options, только reconfigure | `supports_options` false | test_webhook::test_flow_creates_entry |
| R1 | Reconfigure heartbeat: ошибки формы, тестовый пинг, замена токена и `unique_id`, заголовок по маске | так | test_reconfigure::test_heartbeat_reconfigure |
| R2 | Своё имя записи сохраняется; чужой Ping URL — `already_configured`; тот же URL — успех | так | test_reconfigure::test_heartbeat_reconfigure_keeps_custom_title, ::test_heartbeat_reconfigure_already_configured, ::test_heartbeat_reconfigure_same_url |
| R3 | Reconfigure API: ротация токена, `unique_id` прежний; ошибки пробы; токен другой entry | так | test_reconfigure::test_api_reconfigure_rotates_token, ::test_api_reconfigure_errors, ::test_api_reconfigure_token_of_other_entry |
| R4 | Токен другого аккаунта при reauth/reconfigure | принимается, аккаунт не сверяется (решение лида) | test_reconfigure::test_api_token_of_other_account_accepted |
| R5 | Reconfigure вебхука: только секрет, адрес прежний; без внешнего адреса или облака — abort | так | test_webhook::test_reconfigure_updates_secret, test_webhook::test_reconfigure_aborts |
| R6 | Новый секрет действует сразу: старый даёт 401, новый — 200 | так | test_edge_webhook::test_reconfigured_secret_applies_immediately |
| RA1 | 401 в работе → reauth; мусор и 401 в форме; успех меняет data, не `unique_id` | так | test_coordinator::test_unauthorized_starts_reauth |
| RA2 | 401 уже при старте HA (токен отозван, пока HA был выключен) | `SETUP_ERROR` и сразу reauth | test_edge_api::test_unauthorized_at_startup_starts_reauth |

## 3. Heartbeat в работе

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| H1 | Первый пинг сразу при setup (и после рестарта), дальше по интервалу | так | test_heartbeat::test_first_ping_immediately_then_by_interval |
| H2 | Unload останавливает пинги | так | test_heartbeat::test_unload_stops_pings |
| H3 | Сообщение: POST-форма, без `<>&"'`, ≤ 64 символов | так | test_heartbeat::test_message_sanitized, ::test_sanitize_message_edges |
| H4 | Ошибка шаблона или сущность unavailable/unknown → пинг без message, один warning на серию | так | test_heartbeat::test_bad_template_pings_without_message, ::test_template_recovers |
| H5 | Шаблон рендерится в число или bool (`{{ states('sensor.temp') }}` = 21.5) | пинг уходит с текстом «21.5» | test_edge_heartbeat::test_template_with_non_string_result — баг B1, исправлен |
| H6 | Шаблон из одних экранируемых символов | POST без тела | test_edge_heartbeat::test_template_only_forbidden_chars_pings_without_body |
| H7 | 429 → тик пропущен, без повтора | так | test_heartbeat::test_rate_limited_skips_tick_without_retry |
| H8 | Таймаут HTTP ≤ 10 с, редиректы не выполняются | так | test_heartbeat::test_send_ping_timeout_is_at_most_10s |
| H9 | Медленный ответ: тики не накладываются | один запрос | test_heartbeat::test_no_overlap_with_slow_response |
| H10 | 5xx/сеть → ровно один повтор через 10 с; плановый тик во время ожидания пропущен; успешный повтор | так | test_heartbeat::test_server_error_single_retry, ::test_retry_success |
| H11 | 404 → entry жив, off, repair-issue; снимается первым 200 | так | test_heartbeat::test_not_found_keeps_entry_and_repairs |
| H12 | 401 → repair-issue «нужен секрет», удаление entry его снимает | так | test_heartbeat::test_unauthorized_creates_secret_issue |
| H13 | Прочий 4xx → off, без повтора и repair | так | test_heartbeat::test_other_client_error_no_retry |
| H14 | 3xx в работе → off, без повтора и repair | так | test_edge_heartbeat::test_redirect_in_work_marks_off_without_retry |
| H15 | «Последний пинг» восстанавливается после рестарта до первого пинга | так | test_heartbeat::test_last_ping_restored_before_first_ping |
| H16 | В логах нет Ping URL и токена ни на одном уровне | так | test_heartbeat::test_logs_never_contain_ping_url |
| H17 | Ответ планового пинга или пинга из сервиса пришёл после unload | repair-issue не создаётся | test_heartbeat::test_response_after_unload_ignored, test_edge_heartbeat::test_service_ping_answer_after_unload_no_issue |

## 4. Координатор API

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| A1 | Цикл опроса — 2 запроса, по интервалу | так | test_coordinator::test_poll_two_requests_per_cycle |
| A2 | Обход `meta.last_page` (2 страницы) | все мониторы | test_api::test_list_walks_all_pages |
| A3 | Сбой на 2-й странице | опрос неудачен целиком, мониторы 2-й страницы не считаются пропавшими, устройства на месте | test_edge_api::test_second_page_failure_is_not_partial_data |
| A4 | 429 с `Retry-After: 150` → следующий опрос не раньше | так | test_coordinator::test_rate_limited_honors_retry_after |
| A5 | 429 с `Retry-After` в формате HTTP-date | `rate_limited`, опрос возвращается к обычному интервалу | test_edge_api::test_retry_after_http_date_falls_back_to_interval |
| A6 | 403 `requires_pro` → repair-issue, entry LOADED; успешный опрос снимает issue | так | test_coordinator::test_requires_pro_creates_issue |
| A7 | 403 `missing_ability` / 403 без code / 500 | `UpdateFailed` с переводом, без reauth и repair | test_coordinator::test_other_errors_update_failed |
| A8 | Таймаут, сеть, 200 не-JSON, 200 со списком, 302 | `api_error`, сущности unavailable, устройства живы даже после двух сбоев, без reauth; затем восстановление | test_edge_api::test_poll_failure_keeps_devices |
| A9 | Нет Pro при старте | `SETUP_RETRY` + repair-issue | test_coordinator::test_first_refresh_failure_retries_setup |
| A10 | Текст ошибок клиента без URL и токена | так | test_api::test_errors_have_no_url_or_token |

## 5. Сущности и их жизненный цикл

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| E1 | Доступность URL по правилу SPA: paused / pending (-1, null) / offline / online / tcp | таблица ARCH §2.2 | test_binary_sensor::test_url_availability |
| E2 | Атрибут `error` обрезан до 255 | так | test_binary_sensor::test_url_error_attribute_truncated |
| E3 | Статус heartbeat-монитора: up / down / new / paused | on / off / unavailable | test_binary_sensor::test_heartbeat_status |
| E4 | Сенсоры URL: код, время ответа, uptime-строка | значения | test_sensor::test_url_sensors, ::test_number |
| E5 | SSL-сенсор только у https; у TCP «Код ответа» выключен по умолчанию; pending → unknown | так | test_sensor::test_ssl_sensor_only_for_https, ::test_tcp_http_status_disabled, ::test_pending_http_status_unknown |
| E6 | Сенсоры heartbeat-монитора: последний и следующий пинг | timestamp | test_sensor::test_heartbeat_sensors |
| E7 | Новый монитор → сущности без reload; пропал в двух опросах → устройства нет; вернулся → сущности снова | так | test_binary_sensor::test_monitor_lifecycle |
| E8 | Пропал на один опрос и вернулся | то же устройство, без дублей сущностей | test_binary_sensor::test_monitor_back_after_one_missing_poll |
| E9 | Неудачный опрос | устройства на месте, сущности unavailable | test_binary_sensor::test_failed_poll_keeps_devices_and_marks_unavailable |
| E10 | Две API-entry с одинаковым id монитора: пропажа в одной | устройство другой entry не тронуто | test_edge_api::test_stale_removal_isolated_between_entries |
| E11 | Устройство entry с не-мониторным идентификатором | чистка его не удаляет | test_edge_api::test_foreign_device_identifier_kept |
| E12 | «Вебхук получен» после рестарта HA | значение восстановлено | test_edge_webhook::test_webhook_received_restored_after_restart |

## 6. Сервисы

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| S1 | `ping`: своё сообщение санитизируется, без него — шаблон, пустое — без тела | так | test_services::test_ping_service |
| S2 | `ping`: 404 / 429 / 503 | `ping_not_found` / `ping_rate_limited` / `ping_unavailable`, один запрос | test_services::test_ping_service_errors |
| S3 | `ping`: 401 / 400 | `ping_unauthorized` / `ping_failed` | test_edge_heartbeat::test_ping_service_other_errors |
| S4 | `ping` во время планового пинга или ожидания повтора | `ping_in_progress`, второго запроса нет | test_services::test_ping_service_in_progress |
| S5 | `ping`: неизвестный entry_id / выгруженная entry | `ServiceValidationError`, запроса нет | test_services::test_ping_service_unknown_entry, test_edge_heartbeat::test_ping_service_unloaded_entry |
| S6 | `ping` для API- и вебхук-entry | `not_heartbeat_entry` | test_coordinator::test_ping_service_rejects_api_entry, test_edge_heartbeat::test_ping_service_rejects_webhook_entry |
| S7 | `ping` с сообщением только из `<>&"'` | POST без тела | test_edge_heartbeat::test_ping_service_message_only_forbidden_chars |
| P1 | pause/resume: свежий GET, toggle только при отличии | 4 комбинации | test_services::test_pause_resume_url |
| P2 | pause/resume на heartbeat-мониторе | `heartbeat_pause_unsupported`, запросов нет | test_services::test_pause_heartbeat_monitor_rejected |
| P3 | toggle: 403 `missing_ability` / 403 без code / 422 `plan_limit_reached` / 401 / 500 | свои ключи, `message` у лимита | test_services::test_toggle_errors |
| P4 | toggle: 429 / таймаут / сеть | `api_error`, ровно одна попытка toggle | test_edge_services::test_toggle_transport_errors |
| P5 | Ошибка свежего GET: 403, таймаут, 404 (монитор удалён), 401 | `HomeAssistantError`, toggle не вызван | test_services::test_get_errors_before_toggle, test_edge_services::test_get_failure_never_toggles |
| P6 | Не устройство монитора: нет такого, heartbeat-entry, чужая интеграция; API-entry выгружена | `not_monitor_device` / `api_entry_not_loaded` | test_services::test_pause_requires_monitor_device, test_edge_services::test_pause_rejects_device_of_other_integration |
| P7 | Не-админ HA | `Unauthorized`, запросов нет | test_services::test_pause_admin_only |
| P8 | Два `pause_monitor` одновременно | toggle один раз, монитор на паузе | test_edge_services::test_concurrent_pause_toggles_once — баг B3, исправлен |
| P9 | Lock: первый вызов упал на GET; одновременные pause и resume; два разных монитора | lock отпущен, второй вызов ставит паузу; вызовы идут как последовательные, побеждает последний; разные мониторы параллельно | test_edge_services::test_lock_released_after_get_error, ::test_concurrent_pause_then_resume_last_wins, ::test_lock_is_per_monitor |

## 7. Вебхук

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| W1 | Валидная подпись `test` → 200, event-сущность, шина, «Вебхук получен» | так | test_webhook::test_valid_test_event |
| W2 | `url.down` с полями payload в атрибутах | так | test_webhook::test_url_down_event |
| W3 | Неверная подпись (нули, пустая, чужой секрет) → 401 без тела, repair; верная снимает repair | так | test_webhook::test_bad_signature |
| W4 | Без заголовка подписи → 401 без repair и warning | так | test_webhook::test_unsigned_request_no_issue |
| W5 | Warning о подписи не чаще раза в 10 минут | так | test_webhook::test_bad_signature_warning_rate_limited |
| W6 | Неизвестное событие, не-объект JSON | 200, игнор | test_webhook::test_unknown_event_ignored |
| W7 | Подписанный не-JSON / пустое тело | 400 | test_webhook::test_invalid_json, test_edge_webhook::test_empty_body_with_valid_signature |
| W8 | Тело > 64 КБ (с Content-Length, chunked, cloudhook); ровно 64 КБ | 413 до проверки подписи / 200 | test_webhook::test_body_too_large, ::test_body_too_large_chunked, test_edge_webhook::test_cloudhook_body_too_large |
| W9 | Окно свежести 15 мин: 14 мин, часы впереди, старше, без пояса, мусор, нет поля | в окне — событие, иначе 200 без обработки | test_webhook::test_replay_rejected |
| W10 | Граница ровно 15 мин, время в МСК, unix-время строкой и числом | граница включительно, пояс учитывается, unix — отказ | test_edge_webhook::test_freshness_window_boundaries, ::test_numeric_timestamp_rejected |
| W11 | Повтор того же подписанного тела в окне (ретрай Tracker.ru, перехват) | автоматизация срабатывает один раз | test_edge_webhook::test_duplicate_delivery_processed_once — баг B2, исправлен |
| W11a | Отпечаток живёт до `timestamp` + 15 мин: повтор на границе окна, часы Tracker.ru впереди на 10 мин (повтор через 20 и 25 мин); лимит 256 с вытеснением старого | повтор не срабатывает, пока тело проходит проверку свежести | test_edge_webhook::test_dedup_lives_until_body_window_ends, test_webhook::test_dedup_expiry_and_size_limit |
| W11b | Три одинаковых запроса параллельно | одно событие | test_edge_webhook::test_concurrent_duplicates_processed_once |
| W11c | Тело сначала с неверной подписью, затем с верной | верная доставка проходит: отвергнутое тело не запоминается | test_edge_webhook::test_rejected_body_does_not_poison_dedup |
| W11d | Повтор не трогает «Вебхук получен» и event-сущность | состояния прежние | test_edge_webhook::test_duplicate_does_not_touch_received_sensor |
| W12 | Два разных события подряд (разный timestamp) | оба доходят | test_edge_webhook::test_same_event_new_timestamp_processed_twice |
| W13 | `entry_id` в payload | на шине всегда настоящий | test_edge_webhook::test_entry_id_in_payload_cannot_be_spoofed |
| W14 | GET на адрес вебхука | до обработчика не доходит | test_edge_webhook::test_get_request_not_processed |
| W15 | Cloudhook-запрос (MockRequest без content_length) | обрабатывается, подпись проверяется | test_webhook::test_cloudhook_request |
| W16 | `url_id` есть в одной из двух API-entry → refresh только у неё; нет ни в одной / `test` → без refresh | так | test_webhook::test_refresh_only_api_entries_with_url |
| W17 | Unload снимает регистрацию | POST на старый id не обрабатывается | test_webhook::test_unload_unregisters_webhook |
| W18 | Удаление cloudhook-entry, когда облако уже не загружено | без ошибки | test_edge_webhook::test_remove_cloudhook_entry_without_cloud |

## 8. Diagnostics, redaction, удаление entry, переводы

| # | Сценарий | Ожидаемо | Тест |
|---|---|---|---|
| D1 | Heartbeat: `ping_token` и имя записи (в нём начало токена) скрыты | так | test_diagnostics::test_heartbeat_diagnostics |
| D2 | API: PAT, `token`/`ping_url` heartbeat, `basic_auth_user`, `custom_headers`, `error_status`, `expected_keyword` скрыты, `url` — только схема и хост | так | test_diagnostics::test_api_diagnostics, ::test_host_only |
| D3 | Вебхук: `webhook_id` и секрет скрыты | так | test_diagnostics::test_webhook_diagnostics |
| D4 | После сетевой ошибки, текст которой содержит URL с токеном | в diagnostics нет токена, `/api/urls`, `Bearer` | test_edge_api::test_diagnostics_after_network_error_has_no_secrets |
| D5 | Удаление entry каждого типа снимает её repair-issues | так | test_edge_webhook::test_remove_entries_clears_repair_issues |
| T1 | ru/en совпадают со strings.json по ключам и плейсхолдерам | так | test_edge_translations::test_translation_matches_strings |
| T2 | Для каждого исхода пинга есть `ping_<result>`; каждый ключ ошибки из кода есть в strings.json | так | test_edge_translations::test_every_ping_result_has_service_error, ::test_translation_keys_used_in_code_exist |
| I1 | Интеграция загружается | так | test_init::test_integration_loads |

## 9. Найденные дефекты

| # | Где | Суть | Тест | Статус |
|---|---|---|---|---|
| B1 | `heartbeat.py`, `_render_message` | `Template.async_render_to_info` по умолчанию разбирает результат (`parse_result=True`): шаблон `{{ states('sensor.temp') }}` при состоянии `21.5` возвращает float. `sanitize_message` падает с `AttributeError`, исключение вылетает в тике до запроса, пинг не уходит ни разу. Монитор в кабинете уходит в down при живом HA, пользователь получает ложную тревогу. Нарушает S2: «ошибка шаблона → пинг без message, пинг не пропускается» | test_edge_heartbeat::test_template_with_non_string_result | исправлен в 51b9501, тест зелёный |
| B2 | `webhook.py`, `_async_handle` | Дедупликации не было. Tracker.ru повторяет то же тело байт в байт (`sendWithRetry` переиспользует `payloadBytes`), а повтор подписанного тела внутри 15 минут обрабатывается второй раз. Автоматизация срабатывает дважды, если ответ 200 потерялся в сети. README при этом обещает, что «повтор перехваченного запроса не запустит автоматизацию»; это верно только после 15 минут | test_edge_webhook::test_duplicate_delivery_processed_once | исправлен в 51cbf63: sha256 тела до `timestamp` + 15 мин, не больше 256 |
| B3 | `services.py`, `_async_set_active` | Между свежим GET и toggle не было блокировки. Два одновременных `pause_monitor` на один монитор (две автоматизации на одно событие) оба видят `active=true` и оба вызывают toggle, поэтому монитор остаётся в работе | test_edge_services::test_concurrent_pause_toggles_once | исправлен в 51cbf63: `asyncio.Lock` на (entry_id, url_id) |

Ограничение после фикса B2: отпечатки живут в памяти и сбрасываются при перезапуске HA и reload записи (в том числе после смены секрета). Повтор, пришедший сразу после этого и не позже 15 минут от отправки, сработает ещё раз. Это описано в README.

## 10. Не покрыто автотестами

| Что | Почему |
|---|---|
| Реальный сервер: коды `hb.tracker.ru` и API, `heartbeats:read` после W1, лимит 60/мин, письма о down | Только живая проверка L1–L5 (план §7) |
| Реальный Nabu Casa cloudhook | Модуль `cloud` в тестах подменяется; его зависимостей нет в тестовом окружении |
| Доставка вебхука из Tracker.ru (SSRF-фильтры, TLS, ретраи Go) | ARCH §8 п. 6: вживую не проверяем, только ручной подписанный POST (L6) |
| hassfest и HACS validation | Не pytest; ручной прогон `validate.yml` на S9 |
| Тексты переводов по смыслу | Проверяются только ключи и плейсхолдеры; формулировки — ревью README и UI |
| Смена `url` монитора с http на https (или типа на tcp) без перезапуска | Сущности монитора создаются один раз: SSL-сенсор появится только после reload entry. Тест не писал: ARCH такого требования не ставит, это ограничение, а не дефект |
| Повтор вебхука после перезапуска HA или reload записи | Ограничение B2, описано в README; тест закрепил бы ограничение, а не требование |
| Ветки `binary_sensor.py:38->exit`, `sensor.py:145->exit` | Недостижимы: платформы не подключаются для вебхук-entry и неизвестного типа |
