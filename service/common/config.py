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

        # --- скрапер ---
        # ``http`` (по умолчанию, для слабого бесплатного инстанса) или ``playwright``.
        self.scraper_mode = os.environ.get("SCRAPER_MODE", "http").lower()
        self.scraper_timeout = float(os.environ.get("SCRAPER_TIMEOUT", "30"))

        # --- API ---
        # По какому адресу API «будит» воркер после постановки задачи.
        self.worker_url = os.environ.get("WORKER_URL", "").rstrip("/")
        # Разрешённые origin для CORS (список через запятую).
        self.frontend_origins = _csv("FRONTEND_ORIGINS") or ["*"]
        # Таймаут HTTP-запроса «побудки» воркера (у Render cold start ~1 мин).
        self.poke_timeout = float(os.environ.get("POKE_TIMEOUT", "120"))
        # Если задача висит в queued/running дольше — при GET статуса API снова будит воркер.
        self.stale_running_seconds = int(os.environ.get("STALE_RUNNING_SECONDS", "45"))


settings = Settings()
