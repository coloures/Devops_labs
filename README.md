# Облачный асинхронный сервис — лабораторная 4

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
make deploy    # backend (Render hooks) + frontend (GitHub Pages)
make smoke     # сквозная проверка (POST -> polling -> result)
make logs      # логи сервиса из Render API
make clean     # удалить venv/node_modules/dist/кэши
```

## Запуск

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