"""Настройки облачного сервиса (лабораторная 4).

Все значения читаются из переменных окружения, чтобы ни один секрет не лежал в
репозитории. Полный список — в ``.env.example``. Файл ``.env`` (если есть)
подхватывается автоматически при локальном запуске, но в git он не коммитится.
"""

from __future__ import annotations

import os
from pathlib import Path


def _load_dotenv() -> None:
    """Подхватить корневой .env при локальном запуске; тихо пропустить, если нет."""
    try:
        from dotenv import load_dotenv
    except ImportError:  # python-dotenv не установлен — обходимся только env
        return

    root = Path(__file__).resolve().parents[2]
    for candidate in (root / ".env", root / ".env.local"):
        if candidate.exists():
            load_dotenv(candidate, override=False)


_load_dotenv()


def _csv(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


class Settings:
    """Снимок переменных окружения (читается один раз при импорте)."""

    def __init__(self) -> None:
        # --- Postgres / Supabase ---
        self.database_url = os.environ.get("DATABASE_URL", "")
        self.jobs_table = os.environ.get("JOBS_TABLE", "jobs")

        # --- очередь pgmq ---
        self.queue_name = os.environ.get("QUEUE_NAME", "scrape_jobs")

        # --- воркер ---
        # Сколько секунд сообщение невидимо другим потребителям, пока обрабатывается.
        self.visibility_timeout = int(os.environ.get("VISIBILITY_TIMEOUT", "60"))
        # После стольки доставок задача помечается failed и уходит в архив (DLQ).
        self.max_attempts = int(os.environ.get("MAX_ATTEMPTS", "3"))
        # Сколько сообщений воркер разгребает за один вызов /tick.
        self.tick_batch = int(os.environ.get("TICK_BATCH", "5"))

        # --- API ---
        # По какому адресу API «будит» воркер после постановки задачи.
        self.worker_url = os.environ.get("WORKER_URL", "").rstrip("/")
        # Разрешённые origin для CORS (список через запятую).
        self.frontend_origins = _csv("FRONTEND_ORIGINS") or ["*"]
        # Таймаут HTTP-запроса «побудки» воркера (у Render cold start ~1 мин).
        self.poke_timeout = float(os.environ.get("POKE_TIMEOUT", "120"))
        # Если задача висит в queued/running дольше — при GET статуса API снова будит воркер.
        self.stale_running_seconds = int(os.environ.get("STALE_RUNNING_SECONDS", "45"))

        # --- Наблюдаемость (лабораторная 5) ---
        # DSN GlitchTip/Sentry. Пустая строка => события просто не отправляются.
        self.sentry_dsn = os.environ.get("SENTRY_DSN", "")
        # Окружение каждого события: local | staging | production.
        self.sentry_environment = os.environ.get("SENTRY_ENVIRONMENT", "local")
        # release/commit. На Render RENDER_GIT_COMMIT задаётся автоматически.
        self.sentry_release = os.environ.get("SENTRY_RELEASE", "") or os.environ.get(
            "RENDER_GIT_COMMIT", ""
        )
        # Sampling трейсов: 1.0 на стенде (нужна полная цепочка задачи),
        # ~0.1 в прод-профиле (performance-события дороги по объёму).
        self.sentry_traces_sample_rate = float(
            os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "1.0")
        )
        # Отправлять ли персональные данные (headers/cookies/body). Никогда.
        self.sentry_send_default_pii = (
            os.environ.get("SENTRY_SEND_DEFAULT_PII", "false").lower() == "true"
        )
        # Учебные эндпоинты для демонстрации ошибок (/debug/*). По умолчанию выключены.
        self.enable_debug_endpoints = (
            os.environ.get("ENABLE_DEBUG_ENDPOINTS", "false").lower() == "true"
        )
        # Алиас хоста для контейнеров. GlitchTip показывает DSN и heartbeat-URL с
        # хостом из GLITCHTIP_DOMAIN (по умолчанию localhost:8080), а внутри
        # контейнера localhost — это сам контейнер. Если задано (например,
        # host.docker.internal:8080), у localhost-адресов подменяется только хост.
        self.glitchtip_host_alias = os.environ.get("GLITCHTIP_HOST_ALIAS", "")

        # --- Worker: локальный цикл разбора очереди (лабораторная 5) ---
        # Если > 0, worker сам опрашивает очередь каждые N секунд: в локальном
        # docker compose нет внешнего триггера, который бы его «будил».
        self.tick_loop_seconds = float(os.environ.get("WORKER_TICK_INTERVAL", "0"))

        # --- Worker: heartbeat-uptime-монитор (лабораторная 5) ---
        # URL heartbeat-монитора worker'а в GlitchTip (пусто => heartbeat выключен).
        self.heartbeat_url = os.environ.get("HEARTBEAT_URL", "")
        # Как часто отправлять heartbeat, секунды.
        self.heartbeat_interval_seconds = float(
            os.environ.get("HEARTBEAT_INTERVAL_SECONDS", "60")
        )


settings = Settings()
