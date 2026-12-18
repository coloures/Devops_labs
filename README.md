# Асинхронный сервис — лабораторные 4–5

> **Для лабораторной 5 основной сценарий — локальный.** Команды запуска,
> GlitchTip/Mailpit, инцидент и runbook — в разделе
> «Наблюдаемость — лабораторная 5» ниже. Раздел про Render/GitHub Pages
> оставлен как облачный профиль Л4 и для Л5 не требуется.

Пользователь открывает публичный веб-интерфейс, вводит URL и нажимает кнопку —
backend ставит задачу в очередь, отдельный воркер запускает скрапер, а frontend
опрашивает API и без перезагрузки показывает результат.

Стек — бесплатные managed-сервисы, **без банковской карты**:

| Слой | Сервис |
|------|--------|
| Frontend (Vue 3 + Vite) | GitHub Pages |
| API (FastAPI) | Render Web Service #1 |
| Воркер (FastAPI, `POST /tick`) | Render Web Service #2 |
| Очередь | Supabase Queues (`pgmq`) |
| Хранилище статусов/результатов | Supabase Postgres |

Обоснование выбора платформ (ADR: сравнение + схема
`frontend → API → queue → worker → storage`) — `docs/adr/0001-cloud-platform.md`.

## Публичные адреса

- Frontend: `https://<user>.github.io/<repo>/`
- API: `https://scrape-api.onrender.com`
- Worker: `https://scrape-worker.onrender.com`

## API

- `POST /jobs` — тело `{"url": "https://example.com"}` → `202 {"job_id": "..."}`
- `GET /jobs/{job_id}` — `{"status": "queued|running|done|failed", ...}`
- `GET /jobs/{job_id}/result` — JSON-результат скрапера (когда `done`)

API **не** запускает скрапер синхронно: он пишет задачу в очередь `pgmq` и сразу
возвращает управление; скрапит отдельный воркер.

## Команды (Makefile)

```bash
make install   # venv (backend) + npm (frontend)
make dev       # локально: API :8000, воркер :8100, frontend :5173
make migrate   # применить схему и создать очередь в Supabase
make lint      # ruff + tsc
make test      # pytest + vitest
make deploy    # Л5: локальные api + worker + frontend в Docker
make smoke     # сквозная проверка (POST -> polling -> result)
make logs      # (облако Л4) логи сервиса из Render API
make clean     # удалить venv/node_modules/dist/кэши
```

## Запуск (лабораторная 4, облачный профиль)

> Для Л5 этот раздел не нужен: используйте `make observability-up` → `make deploy`.

### 1. Supabase (БД + очередь)
1. Создать бесплатный проект.
2. Взять connection string (Pooler, transaction mode).
3. Расширение `pgmq` включится само при `make migrate` или старте сервисов
   (либо включите вручную: Dashboard → Integrations → Queues).

### 2. Backend на Render
1. New → Blueprint, подключить репозиторий (файл `render.yaml`).
2. Задать секреты: `DATABASE_URL`, `WORKER_URL`, `FRONTEND_ORIGINS`.
3. Сохранить публичные URL API и воркера.

### 3. Frontend на GitHub Pages
```bash
cd frontend
printf 'VITE_API_BASE=https://scrape-api.onrender.com\nVITE_BASE=/<repo>/\n' > .env.local
npm run build && npm run deploy
```
Затем включить Pages → Deploy from branch → `gh-pages`.

### 4. Проверка
```bash
set -a; . ./.env; set +a
make smoke API_URL=https://scrape-api.onrender.com
```

## Секреты

В репозитории не хранятся. Полный список переменных — `.env.example` и
`frontend/.env.example`. Секреты живут в Render Environment и локальном `.env`.

## Устойчивость

- статусы и результаты — в Postgres: переживают перезапуск API и воркера;
- повторная доставка безопасна (guard `status <> 'done'`, `unique(job_id)`);
- ошибка скрапера → `failed` после `MAX_ATTEMPTS`, сообщение уходит в архив `pgmq` (DLQ);
- падение воркера посередине обработки → сообщение вернётся по visibility timeout.

---

# Наблюдаемость — лабораторная 5

Ошибки, производительность, трассировка асинхронной задачи, uptime-мониторинг и
алерты. Полный разбор инцидента — `docs/runbook.md`, обоснование решений —
`docs/adr/0002-observability.md`.

Стенд **локальный**: GlitchTip, Mailpit, api, worker и frontend поднимаются в
Docker. Облачной остаётся только БД с очередью (Supabase) — она уже используется с
лабораторной 4.

| Компонент | Где | Адрес |
|---|---|---|
| GlitchTip + Mailpit | `deploy/observability/compose.yaml` | :8080 и :8025 |
| api + worker + frontend | `deploy/app/compose.yaml` | :8000, :8100, :4173 |
| Postgres + `pgmq` | Supabase (облако) | по `DATABASE_URL` |

## Что добавлено

| Слой | Наблюдаемость |
|---|---|
| frontend | `@sentry/vue`: ошибки + спаны `ui.submit_job` и `ui.poll_result` в одном `trace_id` |
| api | `sentry-sdk[fastapi]`: ошибки + спаны `api.create_job`, `queue.publish` |
| worker | ошибки с `job_id` и причиной + спаны `worker.consume`, `scraper.fetch`, `result.store` + heartbeat |
| GlitchTip + Mailpit | self-hosted через Docker Compose, постоянный volume, SMTP-приёмник алертов |
| uptime | GET-монитор API `/health`, heartbeat-монитор worker'а, алерты письмом |
| release | `make deploy` подставляет git commit SHA в `SENTRY_RELEASE` и `VITE_SENTRY_RELEASE` |

Каждое событие несёт теги `component` (`frontend`/`api`/`worker`), `job_id`,
`operation_type`, `job_status`, а также `environment` и `release`. Контекст
трассировки едет из frontend в api заголовками `sentry-trace`/`baggage`, а из api в
worker — внутри сообщения `pgmq`. `ui.submit_job` и `ui.poll_result` связаны одним
`trace_id`: контекст снимается с submit-спана и продолжается в polling.

## Команды

```bash
cp .env.example .env          # заполнить только DATABASE_URL (Supabase)
make install

make observability-up      # GlitchTip + Mailpit + автопровижининг DSN/мониторов/алерта
make deploy                # собрать и поднять api + worker + frontend
make observability-status  # стек, health api/worker, длина очереди

make smoke                 # успешная задача: полная цепочка спанов в GlitchTip
make incident              # инцидент: worker остановлен, задача ждёт в очереди
make recover               # вернуть worker
make verify-recovery       # доказать: обработано один раз, результат доступен
make incident-scraper      # ошибка скрапера: задача → failed, событие в GlitchTip

make app-down              # погасить стек приложения
make observability-down    # погасить наблюдаемость (данные в volume сохраняются)
make clean
```

`make observability-up` сам создаёт в GlitchTip организацию/проект, DSN,
GET-монитор API `/health`, heartbeat-монитор worker и правило алертов на email в
Mailpit, после чего записывает `SENTRY_DSN`, `HEARTBEAT_URL` в `.env`, а
`VITE_SENTRY_DSN` — в `frontend/.env.local`. Локальный пользователь GlitchTip для
защиты: `test@example.com` / `admin_pass`. Повторный провижининг без перезапуска:
`make observability-init`.

## Sampling

`SENTRY_TRACES_SAMPLE_RATE` = `1.0` на стенде (нужна полная цепочка каждой
демонстрационной задачи) и `0.1` в прод-профиле (performance-события — основная
статья расхода квоты GlitchTip). Ошибки не сэмплируются. Health-check'и
исключены из трейсов. Подробнее — `docs/adr/0002-observability.md`.

## Секреты

В репозитории не хранятся: `.env` (Supabase, DSN, heartbeat),
`deploy/observability/.env.observability` (секрет GlitchTip и пароль его Postgres) и
`frontend/.env.local` — все три в `.gitignore`, примеры лежат рядом (`.env.example`).

## Облачный деплой (лабораторная 4)

Цели `make deploy-cloud` / `deploy-backend` / `deploy-frontend` и файл `render.yaml`
не тронуты: сервис по-прежнему можно раскатать на Render + GitHub Pages. Для этого в
окружении Render достаточно задать `SENTRY_DSN` (публичный адрес GlitchTip) — код
инструментации один и тот же.
