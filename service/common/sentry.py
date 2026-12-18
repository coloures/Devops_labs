"""Доставка событий и трейсов в GlitchTip через Sentry SDK (лабораторная 5).

Модуль намеренно маленький: в нём собрано всё, что нужно api и worker'у —
инициализация SDK, единые теги, проброс контекста трассировки и очистка
событий от того, что отправлять нельзя (cookies, authorization headers, тела
запросов, полный HTML страниц).

Никаких секретов в коде: DSN, environment, release и sampling читаются из
переменных окружения (см. ``config.py`` и ``.env.example``).
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import sentry_sdk

from .config import settings

if TYPE_CHECKING:  # pragma: no cover - импорт только для аннотаций
    from collections.abc import Mapping

log = logging.getLogger("service.sentry")

# Заголовки, которые не уходят в GlitchTip никогда.
_SENSITIVE_HEADERS = {
    "authorization",
    "cookie",
    "proxy-authorization",
    "x-api-key",
    "x-auth-token",
}

# Ключи, значение которых не относится к диагностике (тела и полный HTML).
_SENSITIVE_KEYS = {
    "body",
    "content",
    "html",
    "html_content",
    "page_source",
    "raw_html",
    "request_body",
}

_MAX_STRING = 2000


def apply_host_alias(url: str) -> str:
    """Подменить хост у ``localhost``-адреса на доступный из контейнера.

    GlitchTip показывает DSN и heartbeat-URL с хостом из ``GLITCHTIP_DOMAIN``
    (по умолчанию ``localhost:8080``). Внутри контейнера ``localhost`` — это сам
    контейнер, поэтому docker compose задаёт ``GLITCHTIP_HOST_ALIAS`` (например,
    ``host.docker.internal:8080``), а мы подменяем только хост, сохраняя схему,
    путь и userinfo (публичный ключ в DSN).
    """
    alias = settings.glitchtip_host_alias
    if not alias:
        return url
    parsed = urlsplit(url)
    if parsed.hostname not in {"localhost", "127.0.0.1"}:
        return url
    userinfo = ""
    if parsed.username:
        userinfo = parsed.username
        if parsed.password:
            userinfo += f":{parsed.password}"
        userinfo += "@"
    return urlunsplit(
        (parsed.scheme, f"{userinfo}{alias}", parsed.path, parsed.query, parsed.fragment)
    )


def _release() -> str | None:
    """Коммит/версия работающего кода. На Render есть ``RENDER_GIT_COMMIT``."""
    for name in ("SENTRY_RELEASE", "RENDER_GIT_COMMIT", "GIT_COMMIT", "GITHUB_SHA"):
        value = os.environ.get(name, "").strip()
        if value:
            return value[:64]
    return None


def _scrub_string(value: str) -> str:
    head = value[:200].lower()
    if "<html" in head or "<!doctype html" in head:
        return "[Filtered: HTML]"
    if len(value) > _MAX_STRING:
        return value[:_MAX_STRING] + "…[truncated]"
    return value


def _scrub(value: Any, key: str | None = None) -> Any:
    if key is not None and key.lower() in _SENSITIVE_KEYS:
        return "[Filtered]"
    if isinstance(value, str):
        return _scrub_string(value)
    if isinstance(value, dict):
        return {item_key: _scrub(item, item_key) for item_key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    return value


def _scrub_request(event: dict[str, Any]) -> None:
    request = event.get("request")
    if not isinstance(request, dict):
        return
    headers = request.get("headers")
    if isinstance(headers, dict):
        request["headers"] = {
            key: ("[Filtered]" if key.lower() in _SENSITIVE_HEADERS else _scrub_string(str(value)))
            for key, value in headers.items()
        }
    # Cookies, тело запроса и query-string для диагностики не нужны.
    for field in ("cookies", "data", "query_string"):
        request.pop(field, None)


def scrub_event(event: dict[str, Any], _hint: Any = None) -> dict[str, Any]:
    """``before_send`` / ``before_send_transaction``: убрать приватное и лишнее."""
    _scrub_request(event)
    if "extra" in event:
        event["extra"] = _scrub(event["extra"])
    if "contexts" in event:
        event["contexts"] = _scrub(event["contexts"])
    if isinstance(event.get("message"), str):
        event["message"] = _scrub_string(event["message"])
    return event


def _traces_sampler(context: dict[str, Any]) -> float:
    """Sampling: health-check'и не нужны, остальное — по настройке."""
    transaction = context.get("transaction_context") or {}
    name = str(transaction.get("name") or "") if isinstance(transaction, dict) else ""
    if "/health" in name:
        return 0.0
    return settings.sentry_traces_sample_rate


def init_sentry(component: str, *, with_fastapi: bool = True) -> bool:
    """Инициализировать SDK. Идемпотентно; без DSN отправка просто выключена.

    ``component`` — имя компонента (``frontend``/``api``/``worker``); попадает
    в тег каждого события, чтобы в GlitchTip было видно, кто его прислал.
    """
    if sentry_sdk.is_initialized():
        sentry_sdk.set_tag("component", component)
        return True

    dsn = apply_host_alias(settings.sentry_dsn.strip())
    if not dsn:
        log.warning(
            "SENTRY_DSN не задан — события в GlitchTip не отправляются (component=%s)",
            component,
        )
        return False

    integrations: list[Any] = []
    if with_fastapi:
        try:
            from sentry_sdk.integrations.fastapi import FastApiIntegration
            from sentry_sdk.integrations.starlette import StarletteIntegration

            integrations = [StarletteIntegration(), FastApiIntegration()]
        except ImportError:  # pragma: no cover - SDK без этих интеграций
            log.warning("интеграции FastAPI недоступны, продолжаем без них")

    sentry_sdk.init(
        dsn=dsn,
        environment=settings.sentry_environment,
        release=_release(),
        send_default_pii=settings.sentry_send_default_pii,
        traces_sampler=_traces_sampler,
        integrations=integrations,
        before_send=scrub_event,
        before_send_transaction=scrub_event,
    )
    sentry_sdk.set_tag("component", component)
    log.info(
        "GlitchTip включён: component=%s environment=%s release=%s rate=%s",
        component,
        settings.sentry_environment,
        settings.sentry_release or "—",
        settings.sentry_traces_sample_rate,
    )
    return True


def set_job_tags(
    job_id: str | None = None,
    *,
    status: str | None = None,
    operation: str | None = None,
) -> None:
    """Единый набор тегов, по которым задача ищется в GlitchTip."""
    if job_id:
        sentry_sdk.set_tag("job_id", str(job_id))
    if operation:
        sentry_sdk.set_tag("operation_type", operation)
    if status:
        sentry_sdk.set_tag("job_status", status)


def trace_headers() -> dict[str, str]:
    """``sentry-trace``/``baggage`` — для HTTP-заголовков и для сообщения очереди."""
    headers: dict[str, str] = {}
    get_traceparent = getattr(sentry_sdk, "get_traceparent", None)
    get_baggage = getattr(sentry_sdk, "get_baggage", None)
    if callable(get_traceparent):
        traceparent = get_traceparent()
        if traceparent:
            headers["sentry-trace"] = traceparent
    if callable(get_baggage):
        baggage = get_baggage()
        if baggage:
            headers["baggage"] = baggage
    return headers


def continue_trace(headers: Mapping[str, str], *, op: str, name: str) -> Any:
    """Продолжить входящий трейс: из HTTP-заголовков или из сообщения очереди."""
    return sentry_sdk.continue_trace(dict(headers), op=op, name=name)
