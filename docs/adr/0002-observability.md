# ADR 0002. Наблюдаемость: self-hosted GlitchTip, автопровижининг и sampling

- **Статус:** принято
- **Дата:** 2026-12-16
- **Контекст:** лабораторная 5 — добавить наблюдаемость в облачный сервис из Л4:
  ошибки, производительность, трассировку асинхронной задачи, uptime-мониторинг
  и алерты; затем воспроизвести инцидент, найти причину через GlitchTip и
  восстановить систему без потери задачи.

## Требования, которые повлияли на решение

1. GlitchTip разворачивается **самостоятельно** через Docker Compose; hosted-версия
   не используется.
2. Данные GlitchTip живут в PostgreSQL с постоянным volume и переживают перезапуск.
3. Секреты и DSN передаются только переменными окружения; `.env` не в Git.
4. Во время защиты GlitchTip **принимает события от приложения**.
5. Нужен живой инцидент с доставленным алертом и воспроизводимым восстановлением.
6. Приложение и наблюдаемость разворачиваются локально; облачной остаётся только
   БД с очередью (Supabase) — она уже используется с лабораторной 4.

## Решения

### 1. Всё локально, кроме БД с очередью (Supabase)

GlitchTip и Mailpit поднимаются в `deploy/observability/compose.yaml`, приложение
(api, worker, frontend) — в `deploy/app/compose.yaml`. Облачной остаётся только БД с
очередью (Supabase): это единственное, что нельзя поднять «в контейнере на ноутбуке»
без потери смысла Л4 — устойчивости статусов и очереди к перезапуску процессов.

Почему не «облако + туннель к локальному GlitchTip»: туннель — лишняя точка отказа
(URL меняется при каждом запуске, при обрыве события api/worker теряются), а остановка
облачного воркера требовала бы Render API. Локальный стенд воспроизводится одной
командой и не зависит от внешних сервисов.

Почему не hosted GlitchTip: требование лабораторной, плюс FAQ GlitchTip прямо
указывает, что сервисы не предоставляются резидентам РФ.

### 1a. Контейнеры и `localhost`

GlitchTip публикуется на `localhost:8080`, поэтому:

- браузер (frontend) обращается к нему напрямую — localhost считается secure origin,
  mixed content не блокируется;
- контейнеры api/worker ходят через `host.docker.internal`, а чтобы не править URL
  руками, `GLITCHTIP_HOST_ALIAS=host.docker.internal:8080` заставляет код подменять
  хост у `localhost`-адресов — и в DSN, и в heartbeat-URL.

### 2. Один проект GlitchTip на все три компонента

DSN выдаётся на проект. Чтобы трейс одной задачи (`trace_id`) склеивался в одну
цепочку, все три компонента используют **один** DSN, а различаются тегом
`component` (`frontend` | `api` | `worker`). Отдельные проекты на компонент
разбили бы цепочку.

### 3. Постоянное хранилище

- Postgres GlitchTip — named volume `glitchtip-pg`;
- Valkey — `glitchtip-valkey`;
- загрузки/scope maps — `glitchtip-uploads`;
- письма Mailpit — `mailpit-data`.

У `postgres:18` `PGDATA=/var/lib/postgresql/18/docker`, поэтому volume монтируется
в родительский `/var/lib/postgresql`. Монтирование старого
`/var/lib/postgresql/data` создало бы иллюзию постоянства: данные писались бы в
другой каталог (или в анонимный volume) и могли исчезнуть при пересоздании.

`make observability-down` гасит контейнеры, но не удаляет volumes: принятые
события, проекты и DSN остаются на месте после `make observability-up`.

### 3a. Автопровижининг проекта, мониторов и алертов

Ручной клик «organization → team → project → DSN → monitors → alerts» плохо
воспроизводим и легко забывается на защите. Поэтому `make observability-up`
использует штатный `bootstrap_dev` GlitchTip (создаёт локального пользователя
`test@example.com`, организацию и проект), а затем идемпотентно создаёт через
Django ORM:

- GET-монитор `lab5-api-health` на `http://host.docker.internal:8000/health`;
- heartbeat-монитор `lab5-worker-heartbeat`;
- правило `lab5-all-alerts` (quantity=1, timespan=1, uptime=true, email).

DSN и heartbeat-URL записываются в `.env` и `frontend/.env.local`. Мониторы
ссылаются на проект, поэтому email-алерты уходят участникам команды проекта
(локально — в Mailpit).

Uptime-монитор запускается **из контейнера GlitchTip**, поэтому `localhost:8000`
для него — сам GlitchTip, а не API. Используется `host.docker.internal:8000`, а
`GLITCHTIP_UPTIME_ALLOW_PRIVATE_IPS=true` снимает SSRF-запрет на приватные адреса
(по умолчанию GlitchTip такие URL отклоняет).

### 4. Версии SDK

- backend: `sentry-sdk[fastapi]>=2.19,<3` — линия 2.x с классическим API
  (`start_transaction`/`start_span`/`continue_trace`), совместимость которой с
  GlitchTip проверена;
- frontend: `@sentry/vue@^8` — в этой линии есть `startSpan`,
  `browserTracingIntegration` и `tracePropagationTargets`, а формат транзакций
  (envelope + `spans[]`) GlitchTip разбирает без сюрпризов.

### 5. Проброс контекста трассировки

- **frontend → api**: автоматически, штатным механизмом Sentry —
  `tracePropagationTargets: [API_BASE]` + `browserTracingIntegration()`.
  SDK сам добавляет `sentry-trace`/`baggage` к запросам `POST /jobs`
  (видно в DevTools → Network → Headers). В API эти заголовки подхватывает
  Starlette-интеграция, поэтому `api.create_job` продолжает тот же трейс.
- **api → worker**: явно. `queue.enqueue()` кладёт заголовки в поле `trace`
  сообщения `pgmq`, а worker вызывает `sentry_sdk.continue_trace(...)` и
  оборачивает обработку в `worker.consume`. Без этого worker начал бы новый трейс
  и цепочка `api → worker` рассыпалась бы.
- **submit → poll на frontend**: `captureJobTrace()` снимает `sentry-trace` и
  `baggage` с активного `ui.submit_job`; `ui.poll_result` стартует через
  `Sentry.continueTrace(...)` и получает тот же `trace_id` (родитель —
  сохранённый submit-спан). Так успешная задача видна одной цепочкой от формы до
  отображения результата, хотя между операциями проходит минуты.

Собственные спаны (требование лабораторной): `ui.submit_job`, `api.create_job`,
`queue.publish`, `worker.consume`, `scraper.fetch`, `result.store`,
`ui.poll_result`.

### 5a. release

`make deploy` вычисляет `git rev-parse --short HEAD` и передаёт его как
`SENTRY_RELEASE` в compose (api/worker) и как `VITE_SENTRY_RELEASE` в
`frontend/.env.local` (Vite вшивает значение в бандл при сборке). В контейнерах
`.git` нет, поэтому SHA вычисляется на хосте; в облаке используется переменная
CI (`RENDER_GIT_COMMIT`). Один и тот же release у трёх компонентов позволяет в
GlitchTip отфильтровать события конкретной сборки.

### 6. Sampling: `traces_sample_rate = 1.0` на стенде, `0.1` в прод-профиле

- **На стенде — 1.0.** Трафик мизерный, а каждая демонстрационная задача должна
  иметь полный трейс: если трейс не сэмплируется, пропадает цепочка, которую
  требует лабораторная, и инцидент нечем диагностировать.
- **В прод-профиле — 0.1.** Performance-события — основная статья расхода квоты
  GlitchTip (см. FAQ проекта): хранить все трейсы смысла нет, 10% достаточно для
  статистики по латентности этапов (`scraper.fetch` против `queue.publish`).
- **Ошибки не сэмплируются** (`sample_rate = 1.0`): их нужно видеть все.
- Health-check'и (`/health`) исключены из трейсов через `traces_sampler`, иначе
  uptime-монитор (раз в 60 c) забивал бы трейс-лист мусором.

Значение задаётся переменной `SENTRY_TRACES_SAMPLE_RATE` (backend) и
`VITE_SENTRY_TRACES_SAMPLE_RATE` (frontend), поэтому переключение профиля — это
изменение env, а не кода.

### 7. Приватность

`send_default_pii = false` и `before_send`/`beforeSend`, вырезающие cookies,
`Authorization`/`Cookie`/`Set-Cookie`, тела запросов, query-string и полный HTML
(строки с `<html` заменяются на `[Filtered: HTML]`, длинные — обрезаются).

### 8. Инцидент — остановкой контейнера воркера

`make incident` останавливает **именно worker** (`docker compose stop worker`), а не
имитирует сбой флагом: задача при этом остаётся в `pgmq` и не теряется, heartbeat
пропадает и GlitchTip шлёт реальный алерт (монитор создан автопровижинингом).
`make recover` возвращает контейнер (`docker compose start worker`) и сразу дёргает
`POST /tick`, чтобы не ждать следующей итерации tick-цикла.

В облачном варианте это был бы `POST /v1/services/{id}/suspend` — меняется только
сам вызов, логика и проверки те же.

## Следствия и ограничения

- **Нужен Docker**: весь стек (GlitchTip, Mailpit, api, worker, frontend) живёт в
  контейнерах; в WSL требуется включённая интеграция Docker Desktop.
- **Точка отказа — Supabase**: очередь и статусы облачные, поэтому без интернета
  задачи не ставятся и не обрабатываются (сама наблюдаемость при этом работает).
- **Локальный воркер сам опрашивает очередь** (`WORKER_TICK_INTERVAL=5`), потому что
  в compose его никто не «будит»; в облаке эту роль выполняет API через `POST /tick`.
- **Прод-профиль**: `SENTRY_TRACES_SAMPLE_RATE=0.1`, `ENABLE_DEBUG_ENDPOINTS=false`,
  api/worker возвращаются в облако (Render), а GlitchTip — на публичный адрес с TLS.
