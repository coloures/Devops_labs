#!/usr/bin/env python3
"""Сценарии наблюдаемости (лабораторная 5): статус, инцидент и восстановление.

Один CLI, чтобы Makefile оставался читаемым:

    status            состояние стека: GlitchTip, Mailpit, health api/worker
    provision         создать проект/DSN/мониторы/алерт и записать env-файлы
    incident          учебный инцидент: остановить worker, задача ждёт в очереди
    incident-scraper  ошибка скрапера: задача уходит в failed
    recover           вернуть worker и разгрести очередь
    verify-recovery   доказать, что задача обработана ровно один раз

Всё приложение локально, поэтому инцидент воспроизводится остановкой контейнера
(``docker compose stop worker``), а не через Render API. Облачной остаётся только
БД с очередью (Supabase).

Переменные окружения берутся из ``.env`` (как у сервиса) и
``deploy/observability/.env.observability``. Секретов в коде нет.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # запуск как `python scripts/observability.py`
    sys.path.insert(0, str(ROOT))

STATE_DIR = ROOT / ".observability"
INCIDENT_FILE = STATE_DIR / "incident.json"
PROVISION_FILE = STATE_DIR / "provisioned.json"

# Локальный стек приложения (api + worker + frontend).
COMPOSE_FILE = ROOT / "deploy/app/compose.yaml"
ENV_FILE = ROOT / ".env"

# Стек наблюдаемости (GlitchTip + Mailpit).
OBS_COMPOSE_FILE = ROOT / "deploy/observability/compose.yaml"
OBS_ENV_FILE = ROOT / "deploy/observability/.env.observability"

# Сборка frontend читает DSN из этого файла (Vite).
FRONTEND_ENV_FILE = ROOT / "frontend/.env.local"

# URL, который гарантированно не резолвится: нужен для ошибки скрапера.
FAIL_URL = "https://no-such-host.invalid/"

# Uptime-монитор ходит из контейнера GlitchTip, поэтому localhost ему не подходит:
# это сам контейнер. host.docker.internal указывает на хост, где опубликован API.
API_MONITOR_URL = "http://host.docker.internal:8000/health"


def load_env() -> None:
    """Подхватить .env и .env.observability (если есть). Без них — тихий no-op."""
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover - python-dotenv есть в requirements
        return
    for candidate in (ROOT / ".env", ROOT / "deploy/observability/.env.observability"):
        if candidate.exists():
            load_dotenv(candidate, override=False)


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _compose_cmd(compose_file: Path, env_file: Path | None, *args: str) -> list[str]:
    """Собрать команду docker compose с нужными файлами."""
    command = ["docker", "compose"]
    if env_file is not None and env_file.exists():
        command += ["--env-file", str(env_file)]
    command += ["-f", str(compose_file), *args]
    return command


def _run(command: list[str], *, stdin: str | None = None, timeout: float = 600.0) -> str:
    """Выполнить команду и вернуть stdout. Ошибка — исключение с деталями."""
    result = subprocess.run(
        command,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"{' '.join(command)}: код {result.returncode}. {detail}")
    return result.stdout


def _compose(*args: str) -> None:
    """Выполнить docker compose для локального стека приложения."""
    _run(_compose_cmd(COMPOSE_FILE, ENV_FILE, *args))


def _obs_compose(*args: str, stdin: str | None = None, timeout: float = 600.0) -> str:
    """Выполнить docker compose для стека наблюдаемости."""
    return _run(
        _compose_cmd(OBS_COMPOSE_FILE, OBS_ENV_FILE, *args),
        stdin=stdin,
        timeout=timeout,
    )


def save_state(path: Path, payload: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def read_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def read_env_value(path: Path, key: str) -> str:
    """Прочитать значение KEY=... из env-файла (без ``source`` и без секретов в shell)."""
    if not path.exists():
        return ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.startswith(f"{key}=") and not stripped.startswith("#"):
            return stripped.split("=", 1)[1].strip()
    return ""


def update_env_file(
    path: Path,
    values: dict[str, str],
    *,
    only_missing: bool = False,
    header: str | None = None,
) -> None:
    """Обновить KEY=VALUE в env-файле, сохранив остальные строки и комментарии.

    ``only_missing`` не трогает уже заданное непустое значение — так defaults
    (environment, sampling) не перезаписывают ручную настройку.
    """
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
    if not lines and header:
        lines = [f"# {header}"]

    pending = dict(values)
    result: list[str] = []
    for line in lines:
        stripped = line.strip()
        has_assignment = "=" in stripped and not stripped.startswith("#")
        key = stripped.split("=", 1)[0].strip() if has_assignment else None
        if key in pending:
            current = stripped.split("=", 1)[1].strip() if "=" in stripped else ""
            if only_missing and current:
                result.append(line)
                pending.pop(key, None)
                continue
            result.append(f"{key}={pending.pop(key)}")
        else:
            result.append(line)

    if pending:
        if result and result[-1].strip():
            result.append("")
        for key, value in pending.items():
            result.append(f"{key}={value}")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(result).rstrip() + "\n", encoding="utf-8")


def _dsn_parts(dsn: str) -> tuple[str, str]:
    """Public key и project id из DSN (для записи в .env.observability)."""
    parsed = urlsplit(dsn)
    public_key = parsed.username or ""
    project_id = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    return public_key, project_id


# Скрипт выполняется внутри контейнера GlitchTip (manage.py shell -c). Он
# идемпотентен: создаёт ровно один проект (bootstrap_dev), два монитора и одно
# правило алертов; повторный запуск обновляет их, а не плодит дубликаты.
_PROVISION_CODE = r"""
from django.urls import reverse
from glitchtip.utils import absolute_url

from apps.alerts.models import AlertRecipient, ProjectAlert
from apps.organizations_ext.models import Organization
from apps.projects.models import Project, ProjectKey
from apps.uptime.constants import MonitorType
from apps.uptime.models import Monitor

org = Organization.objects.get(slug="org")
project = Project.objects.get(organization=org, slug="project")
key = ProjectKey.objects.filter(project=project).first()
if key is None:
    key = ProjectKey.objects.create(project=project)

api_monitor = Monitor.objects.filter(organization=org, name="lab5-api-health").first()
if api_monitor is None:
    api_monitor = Monitor(organization=org, name="lab5-api-health")
api_monitor.project = project
api_monitor.monitor_type = MonitorType.GET
api_monitor.url = "http://host.docker.internal:8000/health"
api_monitor.interval = 60
api_monitor.timeout = 10
api_monitor.expected_status = 200
api_monitor.expected_body = ""
api_monitor.confirmation_threshold = 1
api_monitor.save()

hb_monitor = Monitor.objects.filter(organization=org, name="lab5-worker-heartbeat").first()
if hb_monitor is None:
    hb_monitor = Monitor(organization=org, name="lab5-worker-heartbeat")
hb_monitor.project = project
hb_monitor.monitor_type = MonitorType.HEARTBEAT
hb_monitor.url = ""
hb_monitor.interval = 60
hb_monitor.expected_status = None
hb_monitor.expected_body = ""
hb_monitor.confirmation_threshold = 1
hb_monitor.save()

alert = ProjectAlert.objects.filter(project=project, name="lab5-all-alerts").first()
if alert is None:
    alert = ProjectAlert(project=project, name="lab5-all-alerts")
# quantity/timespan включают алерты по новым ошибкам, uptime — по мониторам.
alert.quantity = 1
alert.timespan_minutes = 1
alert.uptime = True
alert.environments = []
alert.save()
AlertRecipient.objects.get_or_create(
    alert=alert,
    recipient_type="email",
    url="",
    defaults={"tags_to_add": []},
)

heartbeat = absolute_url(
    reverse(
        "api:heartbeat_check",
        kwargs={"organization_slug": org.slug, "endpoint_id": hb_monitor.endpoint_id},
    )
)
print("LAB5_DSN=" + key.get_dsn())
print("LAB5_HEARTBEAT=" + heartbeat)
print("LAB5_PROJECT=" + str(key.project_id))
print("LAB5_DONE=1")
"""


def _marker(output: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}=(.+)$", output, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _wait_glitchtip(base: str, timeout: float) -> bool:
    def probe() -> bool:
        response = httpx.get(f"{base.rstrip('/')}/_health/", timeout=10.0)
        return response.status_code < 400

    return bool(wait_for("GlitchTip отвечает на /_health/", probe, timeout=timeout, interval=2.0))


def cmd_provision(args: argparse.Namespace) -> int:
    """Создать проект, DSN, uptime-мониторы и алерт; записать значения в env.

    Нужен для воспроизводимости: после `make observability-up` не требуется
    вручную кликать organization -> project -> monitors -> alerts. Bootstrap
    создаёт локального пользователя test@example.com / admin_pass.
    """
    if not OBS_ENV_FILE.exists():
        print(
            f"Нет {OBS_ENV_FILE}: сначала `make observability-up`.",
            file=sys.stderr,
        )
        return 2
    if not _wait_glitchtip(args.glitchtip_url, timeout=args.timeout):
        print("GlitchTip не поднялся — provisioning отменён.", file=sys.stderr)
        return 1

    print("создаю пользователя, организацию и проект (bootstrap_dev)…")
    try:
        output = _obs_compose(
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "-e",
            "DEBUG=True",
            "glitchtip",
            "python",
            "manage.py",
            "bootstrap_dev",
            timeout=args.timeout,
        )
    except RuntimeError as exc:
        print(f"[!] bootstrap_dev не удался: {exc}", file=sys.stderr)
        return 1
    for line in output.splitlines():
        if "DSN:" in line or "User:" in line:
            print(f"  {line.strip()}")

    print("создаю мониторы API/heartbeat и правило алертов…")
    try:
        output = _obs_compose(
            "exec",
            "-T",
            "glitchtip",
            "python",
            "manage.py",
            "shell",
            "-c",
            _PROVISION_CODE,
            timeout=args.timeout,
        )
    except RuntimeError as exc:
        print(f"[!] provisioning в GlitchTip не удался: {exc}", file=sys.stderr)
        return 1

    dsn = _marker(output, "LAB5_DSN")
    heartbeat = _marker(output, "LAB5_HEARTBEAT")
    project_id = _marker(output, "LAB5_PROJECT")
    if not dsn or not heartbeat or "LAB5_DONE" not in output:
        print("[!] не удалось получить DSN/heartbeat из GlitchTip:", file=sys.stderr)
        print(output[-2000:], file=sys.stderr)
        return 1

    public_key, _ = _dsn_parts(dsn)
    update_env_file(
        OBS_ENV_FILE,
        {
            "GLITCHTIP_PUBLIC_KEY": public_key,
            "GLITCHTIP_PROJECT_ID": project_id,
            "HEARTBEAT_URL": heartbeat,
        },
    )
    update_env_file(
        ENV_FILE,
        {
            "SENTRY_DSN": dsn,
            "HEARTBEAT_URL": heartbeat,
        },
        header="Лабораторная 5: локальная наблюдаемость (заполнено make observability-up)",
    )
    update_env_file(
        ENV_FILE,
        {
            "SENTRY_ENVIRONMENT": "local",
            "SENTRY_TRACES_SAMPLE_RATE": "1.0",
            "SENTRY_SEND_DEFAULT_PII": "false",
            "GLITCHTIP_HOST_ALIAS": "host.docker.internal:8080",
            "HEARTBEAT_INTERVAL_SECONDS": "60",
        },
        only_missing=True,
    )
    update_env_file(
        FRONTEND_ENV_FILE,
        {
            "VITE_SENTRY_DSN": dsn,
            "VITE_SENTRY_ENVIRONMENT": "local",
            "VITE_SENTRY_TRACES_SAMPLE_RATE": "1.0",
        },
        only_missing=False,
        header="Наблюдаемость: заполнено make observability-up",
    )
    # VITE_API_BASE не должен затираться, если он уже настроен иначе.
    update_env_file(
        FRONTEND_ENV_FILE,
        {"VITE_API_BASE": "http://localhost:8000"},
        only_missing=True,
    )

    save_state(
        PROVISION_FILE,
        {
            "dsn": dsn,
            "heartbeat_url": heartbeat,
            "project_id": project_id,
            "api_monitor_url": API_MONITOR_URL,
        },
    )

    print()
    print("Готово. Записано:")
    print(f"  SENTRY_DSN          -> {ENV_FILE.relative_to(ROOT)} (api и worker)")
    print(f"  HEARTBEAT_URL       -> {ENV_FILE.relative_to(ROOT)} (worker)")
    print(f"  VITE_SENTRY_DSN     -> {FRONTEND_ENV_FILE.relative_to(ROOT)} (frontend)")
    print("  мониторы            -> lab5-api-health (GET /health), lab5-worker-heartbeat")
    print("  алерт               -> lab5-all-alerts (email в Mailpit)")
    print()
    print(f"  GlitchTip UI: {args.glitchtip_url}  (test@example.com / admin_pass)")
    print("  Дальше: make deploy")
    return 0


def api_base(cli_value: str | None) -> str:
    return (cli_value or env("API_URL", "http://localhost:8000")).rstrip("/")


def worker_base() -> str:
    return env("WORKER_URL", "http://localhost:8100").rstrip("/")


def create_job(base: str, url: str) -> dict[str, Any]:
    response = httpx.post(f"{base}/jobs", json={"url": url}, timeout=60.0)
    response.raise_for_status()
    return response.json()


def get_job(base: str, job_id: str) -> dict[str, Any]:
    response = httpx.get(f"{base}/jobs/{job_id}", timeout=60.0)
    response.raise_for_status()
    return response.json()


def get_result(base: str, job_id: str) -> dict[str, Any]:
    response = httpx.get(f"{base}/jobs/{job_id}/result", timeout=60.0)
    response.raise_for_status()
    return response.json()


def wait_for(description: str, probe: Any, timeout: float, interval: float = 5.0) -> Any:
    """Ждать, пока ``probe()`` вернёт «истину». None — не дождались за timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = probe()
        except httpx.HTTPError:
            value = None
        if value:
            return value
        time.sleep(interval)
    print(f"[!] не дождались: {description} (timeout {timeout:.0f} c)")
    return None


def _health(url: str) -> tuple[bool, str]:
    try:
        response = httpx.get(url, timeout=30.0)
    except httpx.HTTPError as exc:
        return False, f"недоступен ({type(exc).__name__})"
    # 404/403 — это тоже «не здоров»: так отвечает неверный URL сервиса.
    return response.status_code < 400, f"HTTP {response.status_code}"


def cmd_set_release(args: argparse.Namespace) -> int:
    """Записать commit SHA в frontend/.env.local (Vite читает его при сборке)."""
    update_env_file(
        FRONTEND_ENV_FILE,
        {"VITE_SENTRY_RELEASE": args.release},
        only_missing=False,
    )
    print(f"VITE_SENTRY_RELEASE={args.release} -> {FRONTEND_ENV_FILE.relative_to(ROOT)}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Показать, что стек наблюдаемости и приложение на месте."""
    print("== Стек наблюдаемости ==")
    print(f"GlitchTip: {args.glitchtip_url}")
    print(f"Mailpit:   {args.mailpit_url}")

    ok, detail = _health(f"{args.glitchtip_url.rstrip('/')}/_health/")
    print(f"GlitchTip health: {'ok' if ok else 'FAIL'} ({detail})")
    ok_mail, detail_mail = _health(f"{args.mailpit_url.rstrip('/')}/api/v1/info")
    print(f"Mailpit health:   {'ok' if ok_mail else 'FAIL'} ({detail_mail})")

    dsn_backend = env("SENTRY_DSN") or read_env_value(ENV_FILE, "SENTRY_DSN")
    dsn_frontend = read_env_value(FRONTEND_ENV_FILE, "VITE_SENTRY_DSN")
    heartbeat = env("HEARTBEAT_URL") or read_env_value(ENV_FILE, "HEARTBEAT_URL")
    print(f"DSN api/worker:      {'да' if dsn_backend else 'НЕТ (make observability-up)'}")
    print(f"DSN frontend:        {'да' if dsn_frontend else 'НЕТ (make observability-up)'}")
    print(f"HEARTBEAT_URL:       {'да' if heartbeat else 'НЕТ (make observability-up)'}")

    provisioned = read_state(PROVISION_FILE)
    if provisioned:
        print(f"API-монитор:         {provisioned.get('api_monitor_url', API_MONITOR_URL)}")
    else:
        print("Автопровижининг:     не выполнялся (мониторы и алерт нужно создать в UI)")

    print("== Приложение ==")
    for name, url in (("api", f"{api_base(None)}/health"), ("worker", f"{worker_base()}/health")):
        app_ok, app_detail = _health(url)
        print(f"{name}: {'ok' if app_ok else 'FAIL'} ({url} -> {app_detail})")

    try:
        from service.common import queue

        metrics = queue.metrics() or {}
        queue_name = env("QUEUE_NAME", "scrape_jobs")
        print(f"очередь {queue_name}: сообщений={metrics.get('queue_length')}")
    except Exception as exc:  # noqa: BLE001 - статус не должен падать из-за БД
        print(f"очередь: не удалось проверить ({exc})")
    return 0


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    # Mailpit отдаёт RFC3339, иногда с наносекундами: fromisoformat понимает
    # не больше микросекунд, поэтому лишние цифры дроби отбрасываем.
    normalized = re.sub(r"(\.\d{6})\d+", r"\1", value.strip().replace("Z", "+00:00"))
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _mailpit_messages(mailpit_url: str) -> list[dict[str, Any]]:
    response = httpx.get(
        f"{mailpit_url.rstrip('/')}/api/v1/messages", params={"limit": 50}, timeout=30.0
    )
    response.raise_for_status()
    return list(response.json().get("messages") or [])


def wait_for_alert(mailpit_url: str, since: datetime, timeout: float) -> dict[str, Any] | None:
    """Ждать письмо-алерт, пришедшее в Mailpit после начала инцидента."""

    def probe() -> dict[str, Any] | None:
        for message in _mailpit_messages(mailpit_url):
            created = _parse_time(message.get("Created"))
            # Не смогли разобрать дату — не считаем письмо свежим: иначе
            # старый алерт до инцидента ложно «подтвердит» доставку.
            if created is not None and created >= since:
                return message
        return None

    return wait_for("письмо-алерт в Mailpit", probe, timeout=timeout, interval=10.0)


def cmd_incident(args: argparse.Namespace) -> int:
    """Учебный инцидент: worker остановлен, задача ждёт в очереди и не теряется."""
    from service.common import queue

    base = api_base(args.api_url)
    _compose("stop", "worker")
    print("worker остановлен (docker compose stop worker)")

    started = datetime.now(UTC)
    job = create_job(base, env("SMOKE_URL", "https://quotes.toscrape.com/scroll"))
    job_id = job["job_id"]
    save_state(INCIDENT_FILE, {"job_id": job_id, "started_at": started.isoformat()})
    print(f"job_id={job_id} поставлен в очередь — worker его не забирает")

    print(f"жду алерт о пропавшем heartbeat (до {args.timeout:.0f} c)…")
    alert = wait_for_alert(args.mailpit_url, started, timeout=args.timeout)
    if alert is None:
        print(
            "[!] алерт не пришёл: проверьте heartbeat-монитор и EMAIL_URL в GlitchTip",
            file=sys.stderr,
        )
        return 1
    print(f"алерт доставлен: {alert.get('Subject', '(без темы)')}")

    status = get_job(base, job_id)
    metrics = queue.metrics() or {}
    print(f"статус задачи: {status['status']} (ожидаем queued — задача не потеряна)")
    print(f"сообщений в очереди: {metrics.get('queue_length')}")
    if status["status"] not in ("queued", "running"):
        print("[!] задача изменила статус — worker всё ещё работает?", file=sys.stderr)
        return 1
    return 0


def cmd_incident_scraper(args: argparse.Namespace) -> int:
    """Ошибка скрапера: задача обязана стать failed (а не висеть в running)."""
    base = api_base(args.api_url)
    url = args.url or FAIL_URL
    job = create_job(base, url)
    job_id = job["job_id"]
    print(f"job_id={job_id}: задача с недоступным URL {url}")

    def probe() -> dict[str, Any] | None:
        current = get_job(base, job_id)
        return current if current["status"] in ("done", "failed") else None

    job = wait_for(f"задача {job_id} станет финальной", probe, timeout=args.timeout, interval=10.0)
    if job is None:
        return 1
    print(f"статус: {job['status']}, попыток: {job['attempts']}")
    print(f"причина: {job.get('error')}")
    if job["status"] != "failed":
        print("[!] ожидали failed", file=sys.stderr)
        return 1
    print(f"Событие ищите в GlitchTip: тег job_id={job_id}, компонент worker")
    return 0


def cmd_recover(args: argparse.Namespace) -> int:
    """Вернуть worker и сразу разгрести очередь."""
    _compose("start", "worker")
    print("worker возвращён (docker compose start worker)")

    worker = worker_base()

    def healthy() -> bool:
        return httpx.get(f"{worker}/health", timeout=30.0).status_code == 200

    ready = wait_for(f"{worker}/health отвечает", healthy, timeout=args.timeout, interval=5.0)
    if not ready:
        print("[!] worker не поднялся — смотрите: docker compose logs worker", file=sys.stderr)
        return 1
    print("worker отвечает на /health")

    # Разбудить сразу, не дожидаясь следующей итерации tick-цикла.
    try:
        httpx.post(f"{worker}/tick", timeout=300.0)
    except httpx.HTTPError as exc:
        print(f"[!] POST /tick не удался: {exc}", file=sys.stderr)
        return 1
    print("POST /tick отправлен — очередь разгребается")
    return 0


def cmd_verify_recovery(args: argparse.Namespace) -> int:
    """Доказать, что задача обработана ровно один раз и результат доступен."""
    from service.common import queue

    base = api_base(args.api_url)
    state = read_state(INCIDENT_FILE)
    job_id = args.job_id or str(state.get("job_id") or "")
    if not job_id:
        print("Нет job_id: сначала `make incident` (или передайте --job-id).", file=sys.stderr)
        return 2
    print(f"проверяю задачу {job_id}")

    def probe() -> dict[str, Any] | None:
        current = get_job(base, job_id)
        return current if current["status"] in ("done", "failed") else None

    job = wait_for(f"задача {job_id} завершится", probe, timeout=args.timeout, interval=10.0)
    if job is None:
        return 1

    finished_at = job.get("finished_at")
    first = get_result(base, job_id)
    time.sleep(3)
    second = get_result(base, job_id)
    again = get_job(base, job_id)
    dlq = queue.dead_letter_count(job_id)
    metrics = queue.metrics() or {}
    queued = int(metrics.get("queue_length") or 0)

    checks: list[tuple[str, bool, str]] = [
        ("задача завершилась статусом done", job["status"] == "done", job["status"]),
        ("обработана один раз (attempts=1)", int(job["attempts"]) == 1, str(job["attempts"])),
        ("повторное чтение даёт тот же результат", first == second, "сравнение payload"),
        ("результат не перезаписывался", again.get("finished_at") == finished_at, "finished_at"),
        ("в DLQ нет сообщений по задаче", dlq == 0, f"dlq={dlq}"),
        ("очередь пуста", queued == 0, f"в очереди {queued}"),
    ]

    print()
    failed = 0
    for name, passed, detail in checks:
        print(f"  [{'OK' if passed else 'FAIL'}] {name} ({detail})")
        failed += 0 if passed else 1

    result = first.get("result") or {}
    print(f"  результат: quotes_count={result.get('quotes_count')}")
    if failed:
        print(f"\n[!] не выполнено проверок: {failed}", file=sys.stderr)
        return 1
    print("\nВосстановление подтверждено: задача обработана ровно один раз, результат доступен.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Сценарии наблюдаемости лабораторной 5")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="состояние стека наблюдаемости")
    status.add_argument("--glitchtip-url", default=env("GLITCHTIP_URL", "http://localhost:8080"))
    status.add_argument("--mailpit-url", default=env("MAILPIT_URL", "http://localhost:8025"))
    status.set_defaults(func=cmd_status)

    provision = sub.add_parser("provision", help="создать проект/DSN/мониторы/алерт")
    provision.add_argument("--glitchtip-url", default=env("GLITCHTIP_URL", "http://localhost:8080"))
    provision.add_argument("--timeout", type=float, default=float(env("PROVISION_TIMEOUT", "600")))
    provision.set_defaults(func=cmd_provision)

    release = sub.add_parser("set-release", help="записать release в frontend/.env.local")
    release.add_argument("--release", required=True)
    release.set_defaults(func=cmd_set_release)

    incident = sub.add_parser("incident", help="учебный инцидент: остановить worker")
    incident.add_argument("--api-url", default=None)
    incident.add_argument("--mailpit-url", default=env("MAILPIT_URL", "http://localhost:8025"))
    incident.add_argument("--timeout", type=float, default=float(env("ALERT_TIMEOUT", "600")))
    incident.set_defaults(func=cmd_incident)

    scraper = sub.add_parser("incident-scraper", help="ошибка скрапера: задача -> failed")
    scraper.add_argument("--api-url", default=None)
    scraper.add_argument("--url", default=env("FAIL_URL", FAIL_URL))
    scraper.add_argument("--timeout", type=float, default=float(env("FAIL_TIMEOUT", "900")))
    scraper.set_defaults(func=cmd_incident_scraper)

    recover = sub.add_parser("recover", help="вернуть worker и разгрести очередь")
    recover.add_argument("--timeout", type=float, default=float(env("RECOVER_TIMEOUT", "600")))
    recover.set_defaults(func=cmd_recover)

    verify = sub.add_parser("verify-recovery", help="доказать восстановление без потерь")
    verify.add_argument("--api-url", default=None)
    verify.add_argument("--job-id", default=None)
    verify.add_argument("--timeout", type=float, default=float(env("RECOVER_TIMEOUT", "600")))
    verify.set_defaults(func=cmd_verify_recovery)
    return parser


def main(argv: list[str] | None = None) -> int:
    load_env()
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
