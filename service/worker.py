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
import threading
from contextlib import asynccontextmanager
from typing import Any

import sentry_sdk
from fastapi import FastAPI

from service import heartbeat
from service.common import db, queue, sentry
from service.common.scraper import scrape

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("service.worker")

# Лабораторная 5: события и трейсы компонента worker уходят в GlitchTip.
sentry.init_sentry("worker")

# Локальный цикл разбора очереди. В облаке воркер «будит» API (POST /tick),
# а в docker compose его никто не дёргает, поэтому при WORKER_TICK_INTERVAL > 0
# он сам опрашивает очередь.
_ticker_stop = threading.Event()


def _ticker_loop(interval: float) -> None:
    log.info("tick-цикл включён: каждые %.0f с", interval)
    while True:
        try:
            tick()
        except Exception:  # noqa: BLE001 - одна ошибка не должна убивать цикл
            log.exception("tick завершился ошибкой")
        if _ticker_stop.wait(interval):
            return


def _start_ticker() -> None:
    from service.common.config import settings

    if settings.tick_loop_seconds <= 0:
        return
    threading.Thread(
        target=_ticker_loop,
        args=(settings.tick_loop_seconds,),
        name="ticker",
        daemon=True,
    ).start()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        db.ensure_schema()
        queue.ensure_queue()
    except Exception:  # noqa: BLE001
        log.exception("bootstrap при старте не удался (проверьте DATABASE_URL)")
    # Heartbeat для uptime-монитора: пока процесс жив и видит базу/очередь,
    # GlitchTip получает сигнал. При остановке worker'а сигнал пропадает и
    # монитор помечается Down — это и есть алерт «worker недоступен».
    heartbeat.start()
    _start_ticker()
    yield
    _ticker_stop.set()
    heartbeat.stop()


app = FastAPI(title="Async Scrape Worker (lab 4)", version="1.0.0", lifespan=lifespan)


def process_message(row: dict[str, Any]) -> dict[str, Any]:
    """Обработать одно доставленное сообщение очереди. Никогда не бросает наружу."""
    msg_id = int(row["msg_id"])
    read_ct = int(row.get("read_ct") or 1)

    try:
        payload = queue.parse_message(row)
    except Exception as exc:  # noqa: BLE001 - битое сообщение не должно висеть вечно
        log.error("сообщение %s не разобралось, отправляю в архив: %s", msg_id, exc)
        sentry_sdk.capture_exception(exc)
        queue.archive(msg_id)
        return {"msg_id": msg_id, "outcome": "bad-message"}

    job_id = payload.get("job_id")
    url = payload.get("url")

    # Продолжаем трейс, начатый во frontend/api: контекст приехал в сообщении.
    with sentry.continue_trace(
        queue.trace_from_message(payload), op="worker", name="worker.consume"
    ):
        # Контекст задания для каждого события worker'а (не только для ошибок):
        # в GlitchTip видно job_id/url/attempt даже у performance-событий.
        sentry_sdk.set_context(
            "job", {"job_id": str(job_id), "url": url, "attempt": read_ct}
        )
        sentry.set_job_tags(job_id, operation="worker.consume")
        return _consume(job_id, url, msg_id, read_ct)


def _consume(job_id: Any, url: Any, msg_id: int, read_ct: int) -> dict[str, Any]:
    """Тело обработки одного задания: статусы, скрапер, сохранение результата."""
    from service.common.config import settings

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
    sentry.set_job_tags(job_id, status="running")
    log.info("job %s: попытка %d, скраплю %s", job_id, read_ct, url)

    try:
        with sentry_sdk.start_span(op="scraper", name="scraper.fetch") as span:
            span.set_tag("job_id", job_id)
            span.set_data("url", url)
            result = scrape(url)
    except Exception as exc:  # noqa: BLE001 - любая ошибка скрапера = failed/повтор
        log.exception("job %s: скрапер упал", job_id)
        final = read_ct >= settings.max_attempts
        if final:
            db.mark_failed(job_id, f"{type(exc).__name__}: {exc}")
            queue.archive(msg_id)
            sentry.set_job_tags(job_id, status="failed")
            log.error("job %s помечен failed после %d попыток (в архиве/DLQ)", job_id, read_ct)
            _capture_scraper_error(exc, job_id, url, read_ct, final=True)
            return {"job_id": job_id, "outcome": "failed", "error": str(exc)}
        db.requeue(job_id, f"{type(exc).__name__}: {exc}")
        sentry.set_job_tags(job_id, status="queued")
        # Сообщение намеренно НЕ удаляем: по истечении vt оно доставится снова.
        _capture_scraper_error(exc, job_id, url, read_ct, final=False)
        return {"job_id": job_id, "outcome": "retry", "error": str(exc)}

    try:
        with sentry_sdk.start_span(op="db", name="result.store") as span:
            span.set_tag("job_id", job_id)
            db.mark_done(job_id, result)
    except Exception as exc:  # noqa: BLE001 - не смогли записать результат => повтор
        log.exception("job %s: не удалось сохранить результат", job_id)
        sentry.set_job_tags(job_id, operation="result.store")
        sentry_sdk.capture_exception(exc)
        if read_ct >= settings.max_attempts:
            db.mark_failed(job_id, f"save failed: {exc}")
            queue.archive(msg_id)
            sentry.set_job_tags(job_id, status="failed", operation="result.store")
            return {"job_id": job_id, "outcome": "failed", "error": str(exc)}
        db.requeue(job_id, f"save failed: {exc}")
        sentry.set_job_tags(job_id, status="queued", operation="result.store")
        return {"job_id": job_id, "outcome": "retry", "error": str(exc)}

    # Удаляем сообщение ТОЛЬКО после того, как результат лёг в базу.
    queue.delete(msg_id)
    sentry.set_job_tags(job_id, status="done")
    log.info("job %s: done, сообщение %s подтверждено", job_id, msg_id)
    return {"job_id": job_id, "outcome": "done"}


def _capture_scraper_error(
    exc: BaseException, job_id: Any, url: Any, read_ct: int, *, final: bool
) -> None:
    """Ошибка скрапера в GlitchTip: с job_id, причиной и контекстом задания.

    ``job_status`` отражает реальное состояние задачи: ``failed`` — попытки
    исчерпаны и сообщение ушло в DLQ, ``queued`` — будет повторная доставка.
    """
    sentry.set_job_tags(
        job_id,
        status="failed" if final else "queued",
        operation="scraper.fetch",
    )
    sentry_sdk.set_context(
        "job",
        {
            "job_id": str(job_id),
            "url": url,
            "attempt": read_ct,
            "final_attempt": final,
            "reason": str(exc),
        },
    )
    sentry_sdk.capture_exception(exc)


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
