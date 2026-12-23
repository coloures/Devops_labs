"""Heartbeat worker'а для uptime-монитора GlitchTip (лабораторная 5).

GlitchTip в режиме Heartbeat ждёт, что приложение само периодически стучится по
выданному URL. Heartbeat отправляется только когда worker действительно способен
работать: процесс жив И очередь/база доступны. Поэтому:

* ``docker compose stop worker`` (или падение контейнера) — запросы прекращаются,
  GlitchTip помечает монитор Down и шлёт алерт;
* недоступность очереди/БД — то же самое, хотя процесс формально жив.

Запускается фоновым потоком из ``service.worker`` (см. lifespan).
"""

from __future__ import annotations

import logging
import threading

import httpx

from service.common import db, queue
from service.common.config import settings
from service.common.sentry import apply_host_alias

log = logging.getLogger("service.heartbeat")

_shutdown = threading.Event()


def _healthy() -> bool:
    """Worker считает себя живым, только если видит базу и очередь."""
    try:
        with db.connection() as conn:
            conn.execute("select 1")
        queue.metrics()
    except Exception:  # noqa: BLE001 - любая проблема => heartbeat не отправляем
        return False
    return True


def send_once() -> bool:
    """Отправить один heartbeat. True — GlitchTip подтвердил приём."""
    url = apply_host_alias(settings.heartbeat_url)
    if not url:
        return False
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            response = client.post(url)
            if response.status_code == 405:  # эндпоинт ждёт GET
                response = client.get(url)
    except httpx.HTTPError as exc:
        log.warning("heartbeat не доставлен: %s", exc)
        return False
    if response.status_code >= 400:
        log.warning("heartbeat вернул HTTP %s (%s)", response.status_code, url)
        return False
    return True


def _loop() -> None:
    interval = max(5.0, settings.heartbeat_interval_seconds)
    log.info("heartbeat включён: каждые %.0f с -> %s", interval, settings.heartbeat_url)
    while True:
        if _healthy():
            if send_once():
                log.debug("heartbeat отправлен")
            else:
                log.info("heartbeat не доставлен, повторим через %.0f с", interval)
        else:
            # Пропуск heartbeat — это и есть сигнал «worker недоступен».
            log.warning("heartbeat пропущен: worker не видит базу/очередь")
        if _shutdown.wait(interval):
            return


def start() -> threading.Thread | None:
    """Запустить фоновый поток heartbeat (если HEARTBEAT_URL задан)."""
    if not settings.heartbeat_url:
        log.info("HEARTBEAT_URL не задан — heartbeat выключен")
        return None
    thread = threading.Thread(target=_loop, name="heartbeat", daemon=True)
    thread.start()
    return thread


def stop() -> None:
    """Остановить поток (используется в тестах и при graceful shutdown)."""
    _shutdown.set()
