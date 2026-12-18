#!/usr/bin/env sh
# Поднять локальный observability-стек (лабораторная 5).
#
# GlitchTip и Mailpit поднимаются в docker compose. Само приложение тоже
# локально (deploy/app/compose.yaml), поэтому туннель не нужен: контейнеры
# api/worker ходят в GlitchTip через host.docker.internal, а браузер — через
# localhost. Облачной остаётся только БД с очередью (Supabase).
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

OBS_DIR=deploy/observability
ENV_FILE=$OBS_DIR/.env.observability
STATE_DIR=.observability
COMPOSE="docker compose --env-file $ENV_FILE -f $OBS_DIR/compose.yaml"

if [ ! -f "$ENV_FILE" ]; then
  cp "$OBS_DIR/.env.example" "$ENV_FILE"
  # Секреты генерируем локально: .env.observability в git не попадает.
  PY_BOOT=$(command -v python3 || command -v python || true)
  if [ -z "$PY_BOOT" ] && [ -x "$ROOT/.venv/bin/python" ]; then
    PY_BOOT="$ROOT/.venv/bin/python"
  fi
  if [ -z "$PY_BOOT" ]; then
    echo "Ошибка: нужен python3, чтобы сгенерировать секреты в $ENV_FILE" >&2
    exit 1
  fi
  "$PY_BOOT" - "$ENV_FILE" <<'PY'
import secrets
import sys

path = sys.argv[1]
out = []
for line in open(path, encoding="utf-8").read().splitlines():
    if line.startswith("GLITCHTIP_SECRET_KEY="):
        line = "GLITCHTIP_SECRET_KEY=" + secrets.token_urlsafe(48)
    elif line.startswith("GLITCHTIP_DB_PASSWORD="):
        line = "GLITCHTIP_DB_PASSWORD=" + secrets.token_urlsafe(24)
    out.append(line)
open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
PY
  echo "==> создан $ENV_FILE со случайными секретами (в git не попадает)"
fi

# Значение ключа из .env без «source»: пароли могут содержать спецсимволы.
env_value() {
  grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- | tr -d '\r'
}

GT_PORT=$(env_value GLITCHTIP_HTTP_PORT)
GT_PORT=${GT_PORT:-8080}
MP_PORT=$(env_value MAILPIT_HTTP_PORT)
MP_PORT=${MP_PORT:-8025}

mkdir -p "$STATE_DIR"

echo "==> Postgres, Valkey, Mailpit"
$COMPOSE up -d glitchtip-postgres glitchtip-valkey mailpit

echo "==> GlitchTip"
GT_DOMAIN=$(env_value GLITCHTIP_DOMAIN)
GT_DOMAIN=${GT_DOMAIN:-http://localhost:$GT_PORT}
GLITCHTIP_DOMAIN="$GT_DOMAIN" $COMPOSE up -d glitchtip

echo "==> жду готовности GlitchTip"
i=0
while [ "$i" -lt 150 ]; do
  if curl -fsS -o /dev/null "http://localhost:$GT_PORT/_health/"; then
    break
  fi
  i=$((i + 1))
  sleep 2
done

# Автопровижининг: проект + DSN + uptime-мониторы + алерт + запись env-файлов.
# Без него пришлось бы руками кликать organization → project → monitors.
if [ -x "$ROOT/.venv/bin/python" ]; then
  "$ROOT/.venv/bin/python" "$ROOT/scripts/observability.py" provision \
    --glitchtip-url "http://localhost:$GT_PORT" || {
      echo "[!] автопровижининг не удался — настройте GlitchTip вручную (см. docs/runbook.md)" >&2
    }
else
  echo "[!] .venv не найден: сделайте make install, затем make observability-up ещё раз,"
  echo "    либо настройте проект и мониторы в UI вручную (docs/runbook.md)."
fi

cat <<EOF

Observability-стек поднят.

  GlitchTip UI : http://localhost:$GT_PORT
  Mailpit UI   : http://localhost:$MP_PORT

Если автопровижининг сработал, DSN и HEARTBEAT_URL уже записаны в .env и
frontend/.env.local, мониторы (GET api /health + heartbeat worker) и алерт
созданы. Логин локального пользователя: test@example.com / admin_pass.

Дальше:
  make deploy        # собрать и поднять api + worker + frontend
  make observability-status

Проверка состояния: make observability-status
EOF
