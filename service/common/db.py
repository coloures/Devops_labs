"""Доступ к Postgres (Supabase) — таблица ``jobs`` со статусами и результатами.

Слой намеренно тонкий: пул соединений ``psycopg`` + набор функций, которые
используют и API, и воркер. Статусы и результаты живут только в базе, поэтому
перезапуск API или воркера ничего не теряет.

``prepare_threshold=None`` отключает prepared statements — это обязательно для
Supabase pooler'а (PgBouncer в transaction mode).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import settings

log = logging.getLogger("service.db")

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    """Лениво создать пул соединений к Supabase."""
    global _pool
    if _pool is None:
        if not settings.database_url:
            raise RuntimeError(
                "DATABASE_URL не задан. Скопируйте .env.example в .env и укажите строку "
                "подключения Supabase (Project Settings -> Database -> Connection string)."
            )
        _pool = ConnectionPool(
            conninfo=settings.database_url,
            min_size=0,
            max_size=4,
            open=True,
            kwargs={
                "autocommit": True,
                "row_factory": dict_row,
                "prepare_threshold": None,
            },
        )
    return _pool


@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    """Взять соединение из пула (авто-commit)."""
    with pool().connection() as conn:
        yield conn


def ensure_schema() -> None:
    """Применить ``migrations/0001_init.sql`` (идемпотентно)."""
    sql = (MIGRATIONS_DIR / "0001_init.sql").read_text(encoding="utf-8")
    with connection() as conn:
        conn.execute(sql)
    log.info("schema applied from %s", MIGRATIONS_DIR / "0001_init.sql")


# --------------------------------------------------------------------------- #
# CRUD по заданиям
# --------------------------------------------------------------------------- #
def create_job(job_id: str, url: str) -> None:
    with connection() as conn:
        conn.execute(
            "insert into public.jobs (job_id, url, status) values (%s, %s, 'queued')",
            (job_id, url),
        )


def get_job(job_id: str) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute(
            """
            select job_id, url, status, attempts, error, result,
                   created_at, updated_at, started_at, finished_at
            from public.jobs
            where job_id = %s
            """,
            (job_id,),
        ).fetchone()
    return row


def mark_running(job_id: str, attempts: int) -> None:
    with connection() as conn:
        conn.execute(
            """
            update public.jobs
               set status = 'running',
                   attempts = greatest(attempts, %s),
                   error = null,
                   started_at = coalesce(started_at, now()),
                   updated_at = now()
             where job_id = %s
               and status <> 'done'
            """,
            (attempts, job_id),
        )


def mark_done(job_id: str, result: dict[str, Any]) -> None:
    """Зафиксировать успех. Guard ``status <> 'done'`` делает повторную доставку безопасной."""
    with connection() as conn:
        conn.execute(
            """
            update public.jobs
               set status = 'done',
                   result = %s,
                   error = null,
                   finished_at = now(),
                   updated_at = now()
             where job_id = %s
               and status <> 'done'
            """,
            (psycopg.types.json.Jsonb(result), job_id),
        )


def mark_failed(job_id: str, error: str) -> None:
    with connection() as conn:
        conn.execute(
            """
            update public.jobs
               set status = 'failed',
                   error = %s,
                   finished_at = now(),
                   updated_at = now()
             where job_id = %s
            """,
            (error[:2000], job_id),
        )


def requeue(job_id: str, error: str) -> None:
    """Вернуть задачу в очередь для повтора (сообщение в pgmq пере-доставится)."""
    with connection() as conn:
        conn.execute(
            """
            update public.jobs
               set status = 'queued',
                   error = %s,
                   updated_at = now()
             where job_id = %s
               and status <> 'done'
            """,
            (error[:2000], job_id),
        )
