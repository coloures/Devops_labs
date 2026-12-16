"""HTTP API асинхронного сервиса скрапинга (Render Web Service #1).

API НЕ запускает скрапер. Он только:

* валидирует URL и создаёт задачу (``queued``);
* кладёт сообщение в очередь pgmq;
* «будит» воркер (best-effort HTTP-запрос), чтобы не ждать холодного старта;
* отдаёт статус и результат из Postgres.

Эндпоинты:

``POST /jobs``               -> 202 ``{job_id}``
``GET  /jobs/{job_id}``      -> статус ``queued|running|done|failed``
``GET  /jobs/{job_id}/result`` -> JSON-результат скрапера (когда ``done``)
``GET  /health``             -> health-check для Render
"""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, field_validator

from service.common import db, queue
from service.common.config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("service.api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Создать таблицу и очередь при старте (идемпотентно)."""
    try:
        db.ensure_schema()
        queue.ensure_queue()
    except Exception:  # noqa: BLE001 - сервис должен подняться и показать /health
        log.exception("bootstrap при старте не удался (проверьте DATABASE_URL)")
    yield


app = FastAPI(title="Async Scrape Service (lab 4)", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.frontend_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


class JobRequest(BaseModel):
    url: str

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        value = (value or "").strip()
        if not value.startswith(("http://", "https://")):
            raise ValueError("url должен начинаться с http:// или https://")
        return value


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    return str(value)


def _job_public(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "job_id": str(job["job_id"]),
        "url": job["url"],
        "status": job["status"],
        "attempts": job["attempts"],
        "error": job.get("error"),
        "created_at": _iso(job.get("created_at")),
        "updated_at": _iso(job.get("updated_at")),
        "started_at": _iso(job.get("started_at")),
        "finished_at": _iso(job.get("finished_at")),
    }


def _poke_worker() -> None:
    """Разбудить воркер (best-effort). Первый запрос на Render идёт ~минуту."""
    if not settings.worker_url:
        log.warning("WORKER_URL не задан — воркер не будет разбужен по событию")
        return
    try:
        with httpx.Client(timeout=settings.poke_timeout) as client:
            client.post(f"{settings.worker_url}/tick")
    except Exception as exc:  # noqa: BLE001 - побудка не должна ломать API
        log.warning("не удалось разбудить воркер %s: %s", settings.worker_url, exc)


def _is_stale(job: dict[str, Any]) -> bool:
    updated = job.get("updated_at")
    if not isinstance(updated, datetime):
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    age = (datetime.now(UTC) - updated).total_seconds()
    return age >= settings.stale_running_seconds


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/jobs", status_code=202)
def create_job(payload: JobRequest, background: BackgroundTasks) -> dict[str, str]:
    job_id = str(uuid.uuid4())
    db.create_job(job_id, payload.url)
    queue.enqueue({"job_id": job_id, "url": payload.url})
    background.add_task(_poke_worker)
    log.info("job %s queued for %s", job_id, payload.url)
    return {"job_id": job_id, "status": "queued", "url": payload.url}


@app.get("/jobs/{job_id}")
def get_job(job_id: str, background: BackgroundTasks) -> dict[str, Any]:
    job = db.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    # Ленивая побудка: пока фронтенд опрашивает, не даём задаче застрять в очереди.
    if job["status"] in ("queued", "running") and _is_stale(job):
        background.add_task(_poke_worker)
    return _job_public(job)


@app.get("/jobs/{job_id}/result")
def get_result(job_id: str) -> dict[str, Any]:
    job = db.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    if job["status"] == "done":
        return {"job_id": job_id, "status": "done", "result": job["result"]}
    raise HTTPException(
        status_code=409,
        detail={"status": job["status"], "error": job.get("error")},
    )
