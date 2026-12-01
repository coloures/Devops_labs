"""Скрапер воркера: Playwright + Chromium (переиспользует ``src/scrape.py``, лаба 3).

Воркер собирается в Docker-образе с браузером (см. ``service/Dockerfile``),
поэтому скрапер всегда работает через Playwright: открывает страницу цитат
(например ``https://quotes.toscrape.com/scroll``), скроллит её до конца и
собирает все цитаты.
"""

from __future__ import annotations

from typing import Any


def scrape(url: str) -> dict[str, Any]:
    """Скрапить страницу через Chromium и вернуть структурированный результат."""
    quotes = _scrape_quotes(url)
    return {
        "url": url,
        "engine": "playwright",
        "quotes": quotes,
        "quotes_count": len(quotes),
    }


def _scrape_quotes(url: str) -> list[dict]:
    """Импортировать и вызвать скрапер из ``src/scrape.py``.

    Импорт ленивый: ``src.scrape`` тянет за собой ``playwright``, который нужен
    только во время работы воркера (в простом импорте модуля его не трогаем).
    """
    try:
        from src.scrape import scrape_quotes
    except ImportError:  # запуск не из корня репозитория
        import pathlib
        import sys

        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
        from src.scrape import scrape_quotes

    return scrape_quotes(url)
