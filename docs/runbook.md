# Runbook: наблюдаемость асинхронного скрапера (лабораторная 5)

Как разобрать инцидент и доказать, что ни одна задача не потерялась.

## 0. Что где живёт

Всё, кроме БД с очередью, работает локально в Docker.

| Компонент | Где исполняется | Наблюдаемость |
|---|---|---|
| frontend (Vue + nginx) | `deploy/app/compose.yaml`, http://localhost:4173 | DSN на `http://localhost:8080` (браузер) |
| api (FastAPI) | там же, http://localhost:8000 | DSN на `http://localhost:8080` |
| worker (FastAPI + Playwright) | там же, http://localhost:8100 | тот же DSN + heartbeat |
| очередь и хранилище | **Supabase** (`pgmq` + Postgres) | `jobs`, `pgmq.q_scrape_jobs`, DLQ `pgmq.a_scrape_jobs` |
| GlitchTip + Mailpit | `deploy/observability/compose.yaml` | UI :8080, письма :8025 |

Контейнеры api/worker обращаются к GlitchTip по `host.docker.internal` (это делает
`GLITCHTIP_HOST_ALIAS`), браузер — по `localhost`. Uptime-монитор API тоже ходит из
контейнера GlitchTip на `http://host.docker.internal:8000/health` (не на localhost:
там был бы сам контейнер GlitchTip).

`make observability-up` автоматически создаёт в GlitchTip пользователя
`test@example.com` / `admin_pass`, проект, DSN, оба монитора и правило алертов, а
также записывает DSN/heartbeat в `.env` и `frontend/.env.local`. Если автопровижининг
не сработал (нет `.venv`), шаги ручной настройки — в §9.

Один `job_id` проходит путь:
`frontend → api → очередь(pgmq) → worker → скрапер → хранилище(jobs) → frontend`.

## 1. Симптомы инцидента

- Задача подолгу висит в `queued` (в UI бесконечно «Опрашиваем сервер…»).
- Задача подолгу висит в `running`.
- Письмо от GlitchTip: монитор `is down` (uptime или heartbeat) либо новая ошибка.
- В GlitchTip есть issue с тегами `component=worker` и `job_status=failed`.

## 2. Что проверить первым

```bash
make observability-status
```

Команда печатает: адрес GlitchTip и Mailpit, наличие DSN (backend/frontend) и
heartbeat, `health` компонентов, длину очереди `pgmq`. Дальше — по таблице:

| Что видно | Диагноз |
|---|---|
| `api: FAIL` | Сбой API: контейнер не поднялся или упал — `docker compose -f deploy/app/compose.yaml logs api` |
| `api: ok`, `worker: FAIL` | Сбой worker: контейнер остановлен (в том числе нашим `make incident`) |
| оба `ok`, задача долго `running` | Зависла обработка: смотрите трейс и `scraper.fetch` в GlitchTip |
| `очередь: сообщений=N`, статус `queued` | Сообщения лежат в `pgmq` — потерять их нельзя, worker их заберёт после запуска |
| health `ok`, очередь пуста, задача `queued` | Рассинхрон: сообщение потеряно, разбор в §6 |

## 3. Найти задачу по `job_id`

`job_id` печатает frontend и `make smoke` / `make incident`.

1. **GlitchTip → Issues → поиск** по тегу: `job_id:<uuid>` (теги `component`,
   `operation_type`, `job_status` помогают сузить круг). Логин локального стенда:
   `test@example.com` / `admin_pass`.
2. **Трейс:** в issue или в Performance → Trace по `trace_id`. Ищите спаны:
   `ui.submit_job` → `api.create_job` → `queue.publish` → `worker.consume` →
   `scraper.fetch` → `result.store`, а в том же `trace_id` — `ui.poll_result`.
3. **Состояние задачи в базе** (истина в последней инстанции):

```bash
.venv/bin/python -c "from service.common import db; print(db.get_job('<job_id>'))"
```

4. **Где именно в очереди**: сообщение в `pgmq.q_scrape_jobs` (ещё не обработано)
   или в `pgmq.a_scrape_jobs` (уехало в DLQ как безнадёжное).

```bash
.venv/bin/python -c "from service.common import queue; print(queue.metrics()); print(queue.dead_letter_count('<job_id>'))"
```

## 4. Как читать trace и stack trace

**Trace (Performance → Traces).** Смотрите длительность каждого спана:

| Спан | Что означает |
|---|---|
| `ui.submit_job` | форма отправлена, идёт `POST /jobs` |
| `api.create_job` | API принял задачу и создал строку `jobs(status='queued')` |
| `queue.publish` | сообщение легло в `pgmq` |
| `worker.consume` | worker забрал сообщение (`read_ct` = номер попытки) |
| `scraper.fetch` | Playwright открывает страницу: тут же видно сетевые ошибки |
| `result.store` | результат записан в `jobs(status='done', result=…)` |
| `ui.poll_result` | frontend опрашивал статус до финального состояния (тот же `trace_id`) |

Если цепочка обрывается после `queue.publish` — задача ждала worker'а
(он был недоступен). Если обрывается после `worker.consume` — упал скрапер.
`ui.poll_result` — отдельная транзакция фронтенда, но с тем же `trace_id`:
её родитель — сохранённый `ui.submit_job`, поэтому поиск по `trace_id`/`job_id`
показывает всю задачу целиком.

**Stack trace (GlitchTip → Issue → Stack Trace).** В событии worker'а есть тег
`job_id`, тег `operation_type=scraper.fetch` и контекст `job` с `url`,
`attempt` и `reason` — по ним видно, что именно сломалось и на какой попытке.

Приватность: SDK сконфигурирован без `send_default_pii`, а `before_send`/
`beforeSend` вырезают cookies, `Authorization`, тела запросов и полный HTML.
Если в событии видно HTML — это баг скраббера, а не норма.

## 5. Как отличить сбой API, очереди и worker

| Признак | Компонент | Что делать |
|---|---|---|
| `POST /jobs` не отвечает / 5xx, `/health` не отвечает | **API** | Контейнер api не работает: `docker compose -f deploy/app/compose.yaml up -d api` и смотреть логи |
| GET-монитор `lab5-api-health` в GlitchTip Down, `api: FAIL` | **API** | Проверить `http://localhost:8000/health`; монитор ходит на `host.docker.internal:8000/health` |
| `POST /jobs` вернул 202, но задача не появляется в `jobs` | **API + БД** | Проблема с `DATABASE_URL`/Supabase: смотреть логи api |
| Задача `queued`, в `pgmq` сообщений 0 | **Очередь** | Сообщение потеряно: `queue.publish` не отработал или сообщение удалено/архивировано. Проверьте `queue.dead_letter_count` |
| Задача `running` дольше `VISIBILITY_TIMEOUT` (60 c) и попытки растут | **Worker** | Worker падает на середине: сообщение возвращается по visibility timeout и обрабатывается снова (это ожидаемо и безопасно) |
| Задача `queued`, `api: ok`, `worker: FAIL`, heartbeat-монитор Down | **Worker** | Контейнер остановлен. `make recover` |
| heartbeat-монитор Down, но worker `ok` | **Worker → БД/очередь** | Worker жив, но не видит Supabase: heartbeat отправляется только при доступных базе и очереди. Смотреть логи worker |
| `component=worker`, `job_status=failed`, в `error` — сеть/таймаут | **Скрапер внутри worker** | Сайт недоступен или селекторы сломались. Разбор стека в GlitchTip |

## 6. Команды восстановления

```bash
make recover           # вернуть контейнер worker и сразу разгрести очередь
make verify-recovery   # доказать, что исходная задача обработана и результат доступен
```

Если виноват не worker, а API или стек целиком:

```bash
# Логи конкретного сервиса
docker compose -f deploy/app/compose.yaml logs --tail 100 api
docker compose -f deploy/app/compose.yaml logs --tail 100 worker

# Пересобрать и поднять стек заново
make app-down && make deploy
```

Если задача ушла в DLQ (`pgmq.a_scrape_jobs`) — она уже помечена `failed`;
это не потеря, а осознанный отказ после `MAX_ATTEMPTS` попыток. Повторный
прогон — новая задача (`POST /jobs`), а не «оживление» старой.

## 7. Проверка отсутствия потерянных задач

```bash
.venv/bin/python -c "from service.common import queue; print(queue.metrics())"
```

`queue_length` должен быть `0` после восстановления. Затем:

```bash
make verify-recovery
```

Скрипт проверяет по исходному `job_id`:

1. статус `done`;
2. `attempts == 1` — задача обработана **ровно один раз** (без дублей);
3. `GET /jobs/{id}/result` доступен и при повторном чтении даёт **тот же** payload;
4. `finished_at` не менялся — повторной обработки не было;
5. в DLQ `pgmq.a_scrape_jobs` нет сообщений по этой задаче;
6. очередь пуста.

Любая невыполненная проверка — ненулевой код возврата и `[FAIL]` в выводе.

## 8. Критерий завершения инцидента

Инцидент закрыт, когда одновременно выполнено:

- `make observability-status` показывает `api: ok` и `worker: ok`, длина очереди `0`;
- `make verify-recovery` завершился с кодом `0` и все шесть проверок `[OK]`;
- в Mailpit пришёл алерт (письмо от GlitchTip), а в GlitchTip видно восстановление
  монитора (статус снова Up) — то есть алерт не «потерялся», а инцидент отработан;
- ошибка (если была) зафиксирована в GlitchTip с `job_id` и понятным stack trace.

## 9. Полный сценарий (что показываем на защите)

### 0) Один раз — окружение

```bash
cp .env.example .env          # заполнить только DATABASE_URL (Supabase)
make install
make observability-up         # GlitchTip + Mailpit + проект/DSN/мониторы/алерт
make deploy
make observability-status     # GlitchTip ok, Mailpit ok, api ok, worker ok
```

`observability-up` сам создаёт пользователя `test@example.com` / `admin_pass`,
проект, DSN, GET-монитор `lab5-api-health`, heartbeat-монитор
`lab5-worker-heartbeat` и правило `lab5-all-alerts` (email → Mailpit), после чего
дописывает DSN и `HEARTBEAT_URL` в `.env`, а `VITE_SENTRY_DSN` — в
`frontend/.env.local`. `make deploy` подставляет git commit SHA в release обоих
компонентов и фронтенда.

Если автопровижининг не сработал (например, не было `.venv`), выполните
`make install && make observability-init`; мониторы/алерт можно создать и руками
в UI — DSN берётся из Project → Client Keys.

### 1) Три компонента и успешный trace

```bash
curl -i http://localhost:8000/debug/boom        # 500 со stack trace (component=api)
make smoke                                      # запомнить job_id
```

- фронтенд: откройте http://localhost:4173, отправьте форму; при желании вызовите
  в DevTools Console `setTimeout(() => { throw new Error("lab5 frontend"); }, 0)`
  — необработанная ошибка уйдёт в GlitchTip с `component=frontend`;
- worker: `make incident-scraper` (ниже) даёт событие с `component=worker`.

В GlitchTip → Performance → Trace по `job_id`/`trace_id`:

`ui.submit_job → api.create_job → queue.publish → worker.consume →
scraper.fetch → result.store`, и `ui.poll_result` в том же `trace_id`
(родитель — сохранённый `ui.submit_job`). Видны environment и release.

### 2) Инцидент с worker и heartbeat-алертом

Откройте Mailpit (http://localhost:8025) в соседней вкладке. Затем:

```bash
make incident
```

Скрипт: остановит worker → создаст задачу → дождётся **нового** письма от
GlitchTip (heartbeat down) → напечатает `job_id`. Задача останется `queued` в
`pgmq` — без потери.

Зафиксируйте для отчёта:

- `job_id`;
- письмо в Mailpit (тема про `lab5-worker-heartbeat` … down);
- `make observability-status`: `worker: FAIL`, очередь ≥ 1;
- GlitchTip: GET-монитор `lab5-api-health` остаётся up — значит API жив.

### 3) Диагностика по job_id

```bash
export JOB_ID=<job_id>
curl -s http://localhost:8000/jobs/$JOB_ID | python3 -m json.tool
```

Ожидается `"status": "queued"`, `attempts=0`. В GlitchTip найдите trace по
`job_id`: последний span — `queue.publish`, дальше `worker.consume` нет. Это
доказывает: **API и очередь живы, задача ждёт worker'а**. Стектрейса ошибки нет —
это не ошибка кода, а недоступность компонента. Смотрите heartbeat-монитор и
логи worker:

```bash
make app-logs            # последние строки api/worker/frontend
```

### 4) Восстановление

```bash
make recover
make verify-recovery
```

`recover` поднимает worker и делает `POST /tick`; задача из очереди выполняется.
`verify-recovery` проверяет, что:

- исходный `job_id` в статусе `done`;
- результат доступен через `GET /jobs/{id}/result`;
- `attempts == 1` — повторной обработки не было;
- повторное чтение даёт тот же результат, `finished_at` не перезаписан;
- в DLQ по задаче 0 сообщений, очередь пуста.

В GlitchTip после восстановления приходит письмо heartbeat **up**, а в trace
появляются `worker.consume → scraper.fetch → result.store`.

### 5) Ошибка скрапера → failed (а не вечный running)

```bash
make incident-scraper
```

Скрипт создаёт задачу с несуществующим хостом, ждёт `failed` и печатает
`job_id`. В GlitchTip:

- Issues → ошибка Playwright/`ERR_NAME_NOT_RESOLVED` с `component=worker`,
  `job_status=failed`, `operation_type=scraper.fetch`, контекстом `job`;
- stack trace указывает на `src/scrape.py` (навигация Playwright);
- задача в `jobs` — `failed`, `error` заполнен, в `pgmq` сообщения нет,
  в DLQ (`pgmq.a_scrape_jobs`) — одна запись;
- письмо о новой ошибке приходит в Mailpit (правило `lab5-all-alerts`).

`http://localhost:8000/jobs/<job_id>` показывает `failed`, а не `running`.

### 6) Перезапуск GlitchTip без потери событий

```bash
make observability-down
make observability-up
make observability-status
```

Ранее отправленные issues/traces остаются на месте: данные лежат в volume
`glitchtip-pg`. После `up` worker продолжает heartbeat, мониторы снова up.

### 7) Завершение

```bash
make app-down
make observability-down
```

## 10. Известные ограничения стенда

- **Нужен Docker**: GlitchTip, Mailpit и всё приложение живут в контейнерах. В WSL
  должна быть включена интеграция Docker Desktop (Settings → Resources → WSL
  integration), иначе `make deploy` не найдёт `docker`.
- **Worker в локальном режиме сам опрашивает очередь** (`WORKER_TICK_INTERVAL=5`,
  см. `deploy/app/compose.yaml`), потому что в compose его никто не «будит».
  В облаке эту роль выполняет API через `POST /tick`.
- **Адрес GlitchTip из UI — `localhost`**: в контейнерах хост подменяется на
  `host.docker.internal` автоматически (`GLITCHTIP_HOST_ALIAS`), поэтому DSN и
  heartbeat-URL можно вставлять как есть. Uptime-монитор API, наоборот, создаётся
  сразу на `host.docker.internal:8000/health`; `GLITCHTIP_UPTIME_ALLOW_PRIVATE_IPS=true`
  разрешает такие проверки в локальном стенде.
- **Postgres GlitchTip 18**: постоянный volume монтируется в
  `/var/lib/postgresql` (у 18-го образа `PGDATA=/var/lib/postgresql/18/docker`).
  Монтирование старого `/var/lib/postgresql/data` данные бы не сохраняло.
- **`make incident-scraper` идёт долго**: задача честно проходит все
  `MAX_ATTEMPTS` попыток с паузой `VISIBILITY_TIMEOUT` (60 c). Для быстрого показа
  поставьте `MAX_ATTEMPTS=1` в `.env`.
- **`make incident` требует heartbeat-монитора**: автопровижининг его создаёт. Если
  монитор не настроен, алерт не придёт и сценарий завершится с ошибкой (честный
  провал, а не «тихий»).
- **`ENABLE_DEBUG_ENDPOINTS=true`** включает учебный `GET /debug/boom`; в
  обычной эксплуатации его держат выключенным.
- **Автопровижининг использует `bootstrap_dev` GlitchTip** с известным локальным
  паролем. Это допустимо только для стенда; для production создайте отдельного
  пользователя и смените секреты.
