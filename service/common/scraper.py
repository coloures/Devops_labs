"""Скрапер, который запускает воркер.

Два режима (``SCRAPER_MODE``):

``http`` (по умолчанию)
    Обычный HTTP-запрос (httpx) + разбор HTML (BeautifulSoup). Не тянет браузер,
    поэтому спокойно живёт на бесплатном инстансе Render (512 MB RAM).

``playwright``
    Переиспользует существующий скрапер лабораторной 3 — ``src/scrape.py``
    (:func:`scrape_quotes`). Тяжелее: поднимает Chromium. Требует
    ``playwright install --with-deps chromium`` (см. ``requirements-playwright.txt``).

Разбор HTML вынесен в :func:`parse_html`, чтобы его можно было тестировать без сети.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urljoin

DEFAULT_USER_AGENT = "async-quotes-scraper-lab4/1.0 (+https://github.com/)"
MAX_LINKS = 100
MAX_HEADINGS = 50
TEXT_EXCERPT = 1000


def parse_html(html: str, base_url: str, status_code: int = 200) -> dict[str, Any]:
    """Превратить HTML в структурированный результат (без сетевых запросов)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")

    title = soup.title.get_text(strip=True) if soup.title else None

    meta = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"}
    )
    description = None
    if meta and meta.get("content"):
        description = meta["content"].strip()

    headings = [
        heading.get_text(strip=True)
        for heading in soup.select("h1, h2, h3")
        if heading.get_text(strip=True)
    ][:MAX_HEADINGS]

    links: list[dict[str, str]] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = urljoin(base_url, anchor["href"])
        if not href.startswith(("http://", "https://")) or href in seen:
            continue
        seen.add(href)
        links.append({"text": anchor.get_text(strip=True)[:200], "href": href})
        if len(links) >= MAX_LINKS:
            break

    text = " ".join(soup.get_text(separator=" ").split())

    result: dict[str, Any] = {
        "url": base_url,
        "status_code": status_code,
        "title": title,
        "description": description,
        "headings": headings,
        "links": links,
        "links_count": len(links),
        "text_length": len(text),
        "text_excerpt": text[:TEXT_EXCERPT],
    }

    quotes = _extract_quotes(soup)
    if quotes:
        result["quotes"] = quotes
        result["quotes_count"] = len(quotes)

    return result


def _extract_quotes(soup: Any) -> list[dict[str, Any]]:
    """Если страница похожа на quotes.toscrape.com — вытащить цитаты."""
    quotes: list[dict[str, Any]] = []
    for block in soup.select(".quote"):
        text_el = block.select_one(".text")
        if text_el is None:
            continue
        author_el = block.select_one(".author")
        quotes.append(
            {
                "text": text_el.get_text(strip=True),
                "author": author_el.get_text(strip=True) if author_el else None,
                "tags": [tag.get_text(strip=True) for tag in block.select(".tag")],
            }
        )
    return quotes


def scrape(url: str, mode: str | None = None) -> dict[str, Any]:
    """Запустить скрапер в выбранном режиме."""
    mode = (mode or os.environ.get("SCRAPER_MODE", "http")).lower()
    if mode == "playwright":
        return _scrape_playwright(url)
    return _scrape_http(url)


def _scrape_http(url: str) -> dict[str, Any]:
    """Забрать страницу по HTTP и, если она постраничная, обойти все страницы.

    Многие сайты (например ``quotes.toscrape.com``) отдают по 10 записей на
    страницу и прячут остальные за ссылкой «Next». Обычный GET видит только
    первую страницу, поэтому здесь мы последовательно переходим по «Next» с
    паузой (``PAGINATION_DELAY``), пока не соберём всё (не более ``MAX_PAGES``).
    """
    import time

    import httpx
    from bs4 import BeautifulSoup

    timeout = float(os.environ.get("SCRAPER_TIMEOUT", "30"))
    delay = float(os.environ.get("PAGINATION_DELAY", "1"))
    max_pages = int(os.environ.get("MAX_PAGES", "10"))
    headers = {"User-Agent": DEFAULT_USER_AGENT}

    with httpx.Client(follow_redirects=True, timeout=timeout, headers=headers) as client:
        response = client.get(url)
        response.raise_for_status()

        result = parse_html(response.text, str(response.url), response.status_code)

        quotes = list(result.get("quotes", []))
        base = str(response.url)
        html = response.text
        visited = {base}
        pages = 1

        while pages < max_pages:
            next_href = _next_page_href(html)
            if not next_href:
                break
            next_url = urljoin(base, next_href)
            if next_url in visited:
                break
            time.sleep(delay)  # пауза между запросами страниц
            page = client.get(next_url)
            page.raise_for_status()
            visited.add(next_url)
            html = page.text
            base = str(page.url)
            quotes.extend(_extract_quotes(BeautifulSoup(html, "html.parser")))
            pages += 1

    if quotes:
        result["quotes"] = quotes
        result["quotes_count"] = len(quotes)
        result["pages_scraped"] = pages

    result["engine"] = "http"
    return result


def _next_page_href(html: str) -> str | None:
    """Найти ссылку на следующую страницу (для постраничных сайтов)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for selector in ("li.next a", "a.next", ".pager .next a", "a[rel=next]"):
        link = soup.select_one(selector)
        if link and link.get("href"):
            return link["href"]
    return None


def _scrape_playwright(url: str) -> dict[str, Any]:
    try:
        from src.scrape import scrape_quotes
    except ImportError:  # запуск не из корня репозитория
        import pathlib
        import sys

        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
        from src.scrape import scrape_quotes

    quotes = scrape_quotes(url)
    return {
        "url": url,
        "title": None,
        "engine": "playwright",
        "quotes": quotes,
        "quotes_count": len(quotes),
    }
