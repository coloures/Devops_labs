#!/usr/bin/env python3
"""``make smoke`` — сквозная проверка облачного сервиса.

Сценарий:

1. ``POST /jobs`` с URL;
2. получить ``job_id``;
3. опрашивать ``GET /jobs/{job_id}`` до финального статуса (с общим таймаутом);
4. при ``done`` получить ``GET /jobs/{job_id}/result``;
5. завершиться с ненулевым кодом при любой ошибке.

Коды возврата: 0 — успех, 1 — failed/ошибка API, 2 — таймаут, 3 — сеть.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

import httpx


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Smoke test for the async scrape service")
    env = os.environ.get
    parser.add_argument("--api-url", default=env("API_URL", "http://localhost:8000"))
    parser.add_argument("--url", default=env("SMOKE_URL", "https://quotes.toscrape.com/scroll"))
    parser.add_argument("--timeout", type=float, default=float(env("SMOKE_TIMEOUT", "600")))
    parser.add_argument("--interval", type=float, default=float(env("SMOKE_INTERVAL", "3")))
    parser.add_argument(
        "--request-timeout", type=float, default=float(env("SMOKE_REQUEST_TIMEOUT", "60"))
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    api = args.api_url.rstrip("/")
    print(f"[smoke] API={api} url={args.url} timeout={args.timeout}s interval={args.interval}s")

    client = httpx.Client(timeout=args.request_timeout)

    # 1-2. Поставить задачу.
    try:
        response = client.post(f"{api}/jobs", json={"url": args.url})
    except httpx.HTTPError as exc:
        print(f"[smoke] НЕ УДАЛОСЬ достучаться до API: {exc}", file=sys.stderr)
        return 3

    if response.status_code != 202:
        print(f"[smoke] POST /jobs вернул {response.status_code}: {response.text}", file=sys.stderr)
        return 1

    job_id = response.json().get("job_id")
    if not job_id:
        print(f"[smoke] в ответе нет job_id: {response.text}", file=sys.stderr)
        return 1
    print(f"[smoke] job_id={job_id}")

    # 3. Ожидание финального статуса.
    deadline = time.monotonic() + args.timeout
    last_status = None
    status = None
    while time.monotonic() < deadline:
        try:
            status_response = client.get(f"{api}/jobs/{job_id}")
            status_response.raise_for_status()
        except httpx.HTTPError as exc:
            print(f"[smoke] ошибка при опросе статуса: {exc}", file=sys.stderr)
            time.sleep(args.interval)
            continue

        status = status_response.json().get("status")
        if status != last_status:
            print(f"[smoke] status={status}")
            last_status = status

        if status in ("done", "failed"):
            break
        time.sleep(args.interval)
    else:
        print(
            f"[smoke] ТАЙМАУТ: статус так и не стал финальным (последний={status})",
            file=sys.stderr,
        )
        return 2

    if status == "failed":
        detail = client.get(f"{api}/jobs/{job_id}").json().get("error")
        print(f"[smoke] задача упала: {detail}", file=sys.stderr)
        return 1

    # 4. Результат.
    try:
        result_response = client.get(f"{api}/jobs/{job_id}/result")
    except httpx.HTTPError as exc:
        print(f"[smoke] не удалось получить результат: {exc}", file=sys.stderr)
        return 3

    if result_response.status_code != 200:
        print(
            f"[smoke] GET result вернул {result_response.status_code}: {result_response.text}",
            file=sys.stderr,
        )
        return 1

    result = result_response.json().get("result") or {}
    summary = result.get("quotes_count") or result.get("links_count") or result.get("text_length")
    print(f"[smoke] OK: получен результат для {job_id} (сводка={summary})")
    print(f"[smoke] title={result.get('title')!r} engine={result.get('engine')!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
