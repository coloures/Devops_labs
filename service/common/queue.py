"""Очередь на основе расширения pgmq (в Supabase это «Supabase Queues»).

pgmq — это настоящая очередь в Postgres: сообщение хранится в таблице
``pgmq.q_<queue>`` и удаляется только явным ``delete``/``archive``. При
``read`` сообщение становится невидимым на ``vt`` секунд; если воркер упал и не
успел подтвердить, по истечении ``vt`` сообщение доставляется снова. Архив
``pgmq.a_<queue>`` играет роль dead letter queue.

API и воркер ходят напрямую в ``pgmq``-схему под привилегированной ролью.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import psycopg

from .config import settings
from .db import connection

log = logging.getLogger("service.queue")

_SAFE_NAME = re.compile(r"^[a-z0-9_]+$")

# Поле сообщения, в котором едет контекст трассировки Sentry. Он нужен, чтобы
# worker продолжил трейс, начатый во frontend/api, а не начал новый.
TRACE_FIELD = "trace"


def _queue() -> str:
    name = settings.queue_name
    if not _SAFE_NAME.match(name):
        raise ValueError(
            f"Недопустимое имя очереди {name!r}: разрешены только [a-z0-9_] "
            "(pgmq требует lowercase)."
        )
    return name


def ensure_queue() -> None:
    """Создать расширение и очередь, если ещё нет (идемпотентно)."""
    name = _queue()
    with connection() as conn:
        conn.execute("create extension if not exists pgmq")
        conn.execute(
            f"""
            do $$
            begin
              if to_regclass('pgmq.q_{name}') is null then
                perform pgmq.create('{name}');
              end if;
            end $$;
            """
        )
    log.info("pgmq queue %s is ready", name)


def enqueue(payload: dict[str, Any], trace: dict[str, str] | None = None) -> int | None:
    """Положить JSON-задачу в очередь, вернуть msg_id.

    ``trace`` — заголовки Sentry (``sentry-trace``/``baggage``). Они кладутся
    внутрь сообщения, чтобы worker продолжил тот же трейс (лабораторная 5).
    """
    name = _queue()
    message = dict(payload)
    if trace:
        message[TRACE_FIELD] = {str(key): str(value) for key, value in trace.items()}
    with connection() as conn:
        row = conn.execute(
            "select pgmq.send(%s, %s::jsonb) as msg_id",
            (name, json.dumps(message)),
        ).fetchone()
    return int(row["msg_id"]) if row and row.get("msg_id") is not None else None


def read(vt: int | None = None, qty: int = 1) -> list[dict[str, Any]]:
    """Забрать до ``qty`` сообщений, скрыв их на ``vt`` секунд."""
    name = _queue()
    vt = settings.visibility_timeout if vt is None else vt
    with connection() as conn:
        rows = conn.execute(
            """
            select msg_id, read_ct, enqueued_at, vt, message
            from pgmq.read(%s, %s, %s)
            """,
            (name, vt, qty),
        ).fetchall()
    return rows


def delete(msg_id: int) -> None:
    name = _queue()
    with connection() as conn:
        conn.execute("select pgmq.delete(%s, %s)", (name, msg_id))


def archive(msg_id: int) -> None:
    """Переместить сообщение в архив (DLQ)."""
    name = _queue()
    with connection() as conn:
        conn.execute("select pgmq.archive(%s, %s)", (name, msg_id))


def metrics() -> dict[str, Any] | None:
    name = _queue()
    with connection() as conn:
        row = conn.execute(
            """
            select queue_name, queue_length, total_messages, oldest_msg_age_sec
            from pgmq.metrics(%s)
            """,
            (name,),
        ).fetchone()
    return row


def parse_message(row: dict[str, Any]) -> dict[str, Any]:
    """Достать payload из строки ``pgmq.read`` (колонка ``message`` — jsonb)."""
    message: Any = row.get("message")
    if isinstance(message, (bytes, bytearray)):
        message = message.decode("utf-8")
    if isinstance(message, str):
        return json.loads(message)
    if isinstance(message, dict):
        return message
    raise psycopg.DataError(f"Не удалось разобрать сообщение очереди: {message!r}")


def trace_from_message(payload: dict[str, Any]) -> dict[str, str]:
    """Достать заголовки трассировки из payload (пусто, если их там нет)."""
    trace = payload.get(TRACE_FIELD)
    if isinstance(trace, dict):
        return {str(key): str(value) for key, value in trace.items()}
    return {}


def dead_letter_count(job_id: str) -> int:
    """Сколько сообщений этой задачи лежит в архиве pgmq (DLQ).

    Используется ``make verify-recovery``: после успешного восстановления в DLQ
    по задаче не должно быть ни одного сообщения.
    """
    name = _queue()
    with connection() as conn:
        row = conn.execute(
            f"select count(*) as n from pgmq.a_{name} where message->>'job_id' = %s",
            (str(job_id),),
        ).fetchone()
    return int(row["n"]) if row and row.get("n") is not None else 0
