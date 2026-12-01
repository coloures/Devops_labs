"""Тесты скрапера воркера (Playwright подменяем заглушкой, сеть не нужна)."""

from __future__ import annotations

import sys
import types

from service.common import scraper


def _install_fake_scrape(monkeypatch, quotes: list[dict]) -> None:
    fake = types.ModuleType("src.scrape")
    fake.scrape_quotes = lambda url: quotes  # noqa: ARG005
    monkeypatch.setitem(sys.modules, "src.scrape", fake)


def test_scrape_returns_quotes(monkeypatch):
    _install_fake_scrape(monkeypatch, [{"text": "To be", "author": "W.S.", "tags": ["life"]}])

    result = scraper.scrape("https://quotes.toscrape.com/scroll")

    assert result["engine"] == "playwright"
    assert result["url"] == "https://quotes.toscrape.com/scroll"
    assert result["quotes_count"] == 1
    assert result["quotes"][0]["author"] == "W.S."


def test_scrape_returns_empty_when_no_quotes(monkeypatch):
    _install_fake_scrape(monkeypatch, [])

    result = scraper.scrape("https://quotes.toscrape.com/scroll")

    assert result["quotes"] == []
    assert result["quotes_count"] == 0
