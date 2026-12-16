"""Идемпотентная инициализация схемы и очереди.

Запуск локально и в CI:  ``python -m service.bootstrap``  (цель ``make migrate``).
То же самое API и воркер делают при старте, поэтому облако поднимается нулевой
конфигурацией — достаточно прописать DATABASE_URL.
"""

from __future__ import annotations

import logging

from service.common import db, queue

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def main() -> None:
    db.ensure_schema()
    queue.ensure_queue()
    print("schema и очередь pgmq готовы")


if __name__ == "__main__":
    main()
