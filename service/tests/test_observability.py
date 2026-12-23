"""Тесты наблюдаемости (лабораторная 5): trace-контекст и очистка событий."""

from __future__ import annotations

import sentry_sdk

from service.common import queue, sentry


def test_trace_from_message_reads_headers():
    payload = {"job_id": "j1", "trace": {"sentry-trace": "abc", "baggage": "def"}}

    assert queue.trace_from_message(payload) == {"sentry-trace": "abc", "baggage": "def"}


def test_trace_from_message_without_trace_is_empty():
    assert queue.trace_from_message({"job_id": "j1"}) == {}


def test_scrub_event_filters_headers_and_drops_cookies():
    event = {
        "request": {
            "headers": {"Authorization": "Bearer secret", "User-Agent": "pytest"},
            "cookies": {"session": "secret"},
            "data": "password=secret",
        }
    }

    cleaned = sentry.scrub_event(event)

    assert cleaned["request"]["headers"]["Authorization"] == "[Filtered]"
    assert cleaned["request"]["headers"]["User-Agent"] == "pytest"
    assert "cookies" not in cleaned["request"]
    assert "data" not in cleaned["request"]


def test_scrub_event_drops_html_and_truncates_long_values():
    event = {"extra": {"html": "<html><body>secret</body></html>", "note": "x" * 5000}}

    cleaned = sentry.scrub_event(event)

    assert cleaned["extra"]["html"] == "[Filtered]"
    assert len(cleaned["extra"]["note"]) < 5000
    assert cleaned["extra"]["note"].endswith("[truncated]")


def test_init_sentry_without_dsn_is_disabled(monkeypatch):
    monkeypatch.setattr(sentry.settings, "sentry_dsn", "")
    monkeypatch.setattr(sentry_sdk, "is_initialized", lambda: False)

    assert sentry.init_sentry("api") is False


def test_job_tags_are_safe_without_client():
    # Без инициализированного клиента теги просто некуда отправлять — но падать нельзя.
    sentry.set_job_tags("j1", status="queued", operation="api.create_job")
