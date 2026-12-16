"""Воркер (Render Web Service #2).

Отдельный сервис от API. Воркер вызывается эндпоинтом ``POST /tick``: API
«будит» его после постановки задачи, а также его можно дёргать по расписанию.
За один вызов воркер разгребает до ``TICK_BATCH`` сообщений очереди pgmq.

Почему web service, а не background worker: на бесплатном тарифе Render
background workers недоступны, а web service спит 15 минут и просыпается на
первый HTTP-запрос — это и есть наш триггер.

Гарантии:

* сообщение удаляется из очереди только после успешной записи результата;
* повторная доставка безопасна (идемпотентность по статусу ``done``);
* после ``MAX_ATTEMPTS`` ошибок задача помечается ``failed`` и уходит в архив
  pgmq (DLQ) — «вечного running» не бывает;
* при падении воркера посередине обработки сообщение вернётся по истечении
  visibility timeout и будет обработано снова.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from service.common import db, queue
from service.common.scraper import scrape

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("service.worker")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        db.ensure_schema()
        queue.ensure_queue()
    except Exception:  # noqa: BLE001
        log.exception("bootstrap при старте не удался (проверьте DATABASE_URL)")
    yield


app = FastAPI(title="Async Scrape Worker (lab 4)", version="1.0.0", lifespan=lifespan)


def process_message(row: dict[str, Any]) -> dict[str, Any]:
    """Обработать одно доставленное сообщение очереди. Никогда не бросает наружу."""
    from service.common.config import settings

    msg_id = int(row["msg_id"])
    read_ct = int(row.get("read_ct") or 1)

    try:
        payload = queue.parse_message(row)
    except Exception as exc:  # noqa: BLE001 - битое сообщение не должно висеть вечно
        log.error("сообщение %s не разобралось, отправляю в архив: %s", msg_id, exc)
        queue.archive(msg_id)
        return {"msg_id": msg_id, "outcome": "bad-message"}

    job_id = payload.get("job_id")
    url = payload.get("url")

    job = db.get_job(job_id) if job_id else None
    if job is None:
        log.error("задание %s отсутствует в базе, сообщение %s в архив", job_id, msg_id)
        queue.archive(msg_id)
        return {"job_id": job_id, "outcome": "missing"}

    if job["status"] == "done":
        # Идемпотентность: результат уже есть — просто подтверждаем сообщение.
        log.info("job %s уже done, подтверждаю повторную доставку", job_id)
        queue.delete(msg_id)
        return {"job_id": job_id, "outcome": "already-done"}

    db.mark_running(job_id, read_ct)
    log.info("job %s: попытка %d, скраплю %s", job_id, read_ct, url)

    try:
        result = scrape(url)
    except Exception as exc:  # noqa: BLE001 - любая ошибка скрапера = failed/повтор
        log.exception("job %s: скрапер упал", job_id)
        if read_ct >= settings.max_attempts:
            db.mark_failed(job_id, f"{type(exc).__name__}: {exc}")
            queue.archive(msg_id)
            log.error("job %s помечен failed после %d попыток (в архиве/DLQ)", job_id, read_ct)
            return {"job_id": job_id, "outcome": "failed", "error": str(exc)}
        db.requeue(job_id, f"{type(exc).__name__}: {exc}")
        # Сообщение намеренно НЕ удаляем: по истечении vt оно доставится снова.
        return {"job_id": job_id, "outcome": "retry", "error": str(exc)}

    try:
        db.mark_done(job_id, result)
    except Exception as exc:  # noqa: BLE001 - не смогли записать результат => повтор
        log.exception("job %s: не удалось сохранить результат", job_id)
        db.requeue(job_id, f"save failed: {exc}")
        return {"job_id": job_id, "outcome": "retry", "error": str(exc)}

    # Удаляем сообщение ТОЛЬКО после того, как результат лёг в базу.
    queue.delete(msg_id)
    log.info("job %s: done, сообщение %s подтверждено", job_id, msg_id)
    return {"job_id": job_id, "outcome": "done"}


@app.get("/")
def root() -> dict[str, str]:
    return {"service": "scrape-worker", "endpoints": "POST /tick, GET /health"}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/tick")
def tick(limit: int | None = None) -> dict[str, Any]:
    """Разгрести очередь. Возвращает отчёт по обработанным сообщениям."""
    from service.common.config import settings

    batch = limit or settings.tick_batch
    processed: list[dict[str, Any]] = []
    for _ in range(batch):
        rows = queue.read(qty=1)
        if not rows:
            break
        processed.append(process_message(rows[0]))
    return {"processed": len(processed), "results": processed}
