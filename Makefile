# Единственная точка входа лабораторной 5 (наблюдаемость) и лабораторной 4
# (облачный асинхронный сервис — цели deploy-cloud/backend/frontend).
#
# Запускать в POSIX-окружении: WSL2 / Linux / macOS (GNU make + sh + npm + docker).
# Код лабораторных 1-3 остаётся в репозитории.
#
# Локальный стек лабораторной 5: БД и очередь — облачные (Supabase), всё
# остальное (api, worker, frontend, GlitchTip, Mailpit) поднимается в Docker.
#
# Секреты Make не читает из .env сам (там могут быть «спецсимволы»). Перед
# командами, которым нужны креды, экспортируйте переменные:
#     set -a; . ./.env; set +a
# либо передавайте их аргументами: make smoke API_URL=https://...

SHELL := /bin/sh
.DEFAULT_GOAL := help

# ---------- Инструменты и пути ----------
PYTHON       ?= python3
VENV         := .venv
VENV_PY      := $(VENV)/bin/python
VENV_PIP     := $(VENV)/bin/pip
VENV_RUFF    := $(VENV)/bin/ruff
VENV_PYTEST  := $(VENV)/bin/pytest
REQS         := service/requirements.txt
DEV_REQS     := service/requirements-dev.txt
STAMP        := $(VENV)/.installed
FE_STAMP     := frontend/node_modules/.installed

# ---------- Порты для make dev ----------
API_PORT      ?= 8000
WORKER_PORT   ?= 8100
FRONTEND_PORT ?= 5173

# ---------- Значения по умолчанию (переопределяются аргументами/окружением) ----------
API_URL           ?= http://localhost:$(API_PORT)
WORKER_URL        ?= http://localhost:$(WORKER_PORT)
FRONTEND_ORIGINS  ?= http://localhost:$(FRONTEND_PORT),http://127.0.0.1:$(FRONTEND_PORT)
SMOKE_URL         ?= https://quotes.toscrape.com/scroll
SMOKE_TIMEOUT     ?= 600

# release для GlitchTip: commit SHA текущего checkout (в контейнерах .git нет,
# поэтому передаём значение снаружи, в SENTRY_RELEASE и VITE_SENTRY_RELEASE).
RELEASE           ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo local)

# Для локального запуска API должен знать, куда «будить» воркер, а CORS — кого пускать.
export WORKER_URL FRONTEND_ORIGINS

# ---------- Наблюдаемость (лабораторная 5) ----------
# Локальный стек: self-hosted GlitchTip + Mailpit (deploy/observability) и само
# приложение — api, worker, frontend (deploy/app). Облачной остаётся только БД с
# очередью (Supabase). Секреты — в .env и deploy/observability/.env.observability.
OBS_DIR        := deploy/observability
OBS_ENV        := $(OBS_DIR)/.env.observability
OBS_COMPOSE    := docker compose --env-file $(OBS_ENV) -f $(OBS_DIR)/compose.yaml

# Стек приложения. --env-file подставляется только если .env существует.
APP_COMPOSE    := docker compose $(if $(wildcard .env),--env-file .env,) -f deploy/app/compose.yaml

# Куда ходить за наблюдаемостью.
GLITCHTIP_URL  ?= http://localhost:8080
MAILPIT_URL    ?= http://localhost:8025

.PHONY: help check-tools install frontend-install dev dev-api dev-worker dev-frontend \
        migrate lint lint-python lint-frontend test test-python test-frontend build \
        deploy deploy-cloud deploy-backend deploy-frontend app-down app-logs smoke logs clean ci \
        observability-up observability-down observability-status observability-init \
        incident recover verify-recovery incident-scraper

help:
	@echo "Лабораторная 5: наблюдаемость (локальный стек) + лабораторная 4 (облако)"
	@echo ""
	@echo "  make install     поставить зависимости backend (venv) и frontend (npm)"
	@echo "  make dev         поднять API, воркер и frontend локально (без docker)"
	@echo "  make migrate     применить схему и создать очередь pgmq в Supabase"
	@echo "  make lint        статическая проверка (ruff + tsc)"
	@echo "  make test        тесты (pytest + vitest)"
	@echo "  make build       собрать frontend в frontend/dist"
	@echo "  make smoke       сквозная проверка сервиса (API_URL=$(API_URL))"
	@echo "  make clean       удалить venv, node_modules, dist и кэши"
	@echo "  make ci          install + lint + test"
	@echo ""
	@echo "Наблюдаемость (лабораторная 5):"
	@echo "  make observability-up      GlitchTip + Mailpit (и автопровижининг DSN/мониторов)"
	@echo "  make observability-init    только создать проект/DSN/мониторы/алерт"
	@echo "  make observability-down    погасить стек (данные в volume сохраняются)"
	@echo "  make observability-status  состояние стека и проверка приёма событий"
	@echo "  make deploy                собрать и поднять api + worker + frontend"
	@echo "  make app-down              погасить стек приложения"
	@echo "  make app-logs              последние логи api/worker/frontend"
	@echo "  make incident              инцидент: остановить worker, задача ждёт в очереди"
	@echo "  make incident-scraper      ошибка скрапера: задача уходит в failed"
	@echo "  make recover               вернуть worker и разгрести очередь"
	@echo "  make verify-recovery       доказать: обработано один раз, результат доступен"
	@echo ""
	@echo "Облако (лабораторная 4):"
	@echo "  make deploy-cloud    backend (Render hooks) + frontend (GitHub Pages)"
	@echo "  make logs            логи сервиса из Render API"
	@echo ""
	@echo "  переменные: API_PORT=$(API_PORT) WORKER_PORT=$(WORKER_PORT) API_URL=$(API_URL)"

check-tools:
	@command -v $(PYTHON) >/dev/null 2>&1 || { echo "Ошибка: нет $(PYTHON)"; exit 1; }
	@command -v npm >/dev/null 2>&1 || { echo "Ошибка: нет npm (нужен Node.js)"; exit 1; }

# ---------- Установка зависимостей ----------
install: $(STAMP) frontend-install

$(STAMP): $(REQS) $(DEV_REQS)
	$(PYTHON) -m venv $(VENV)
	$(VENV_PIP) install --upgrade pip
	$(VENV_PIP) install -r $(REQS) -r $(DEV_REQS)
	@touch $(STAMP)

frontend-install: $(FE_STAMP)

$(FE_STAMP): frontend/package.json
	cd frontend && (npm ci || npm install)
	@touch $(FE_STAMP)

# ---------- Локальная разработка ----------
dev: check-tools
	@echo "API :$(API_PORT) | worker :$(WORKER_PORT) | frontend :$(FRONTEND_PORT)"
	@echo "Ctrl+C остановит все процессы."
	@trap 'kill 0' INT TERM EXIT; \
	$(VENV)/bin/uvicorn service.api:app --reload --port $(API_PORT) & \
	$(VENV)/bin/uvicorn service.worker:app --reload --port $(WORKER_PORT) & \
	( cd frontend && npm run dev -- --port $(FRONTEND_PORT) ) & \
	wait

dev-api:
	$(VENV)/bin/uvicorn service.api:app --reload --port $(API_PORT)

dev-worker:
	$(VENV)/bin/uvicorn service.worker:app --reload --port $(WORKER_PORT)

dev-frontend:
	cd frontend && npm run dev -- --port $(FRONTEND_PORT)

# ---------- Инициализация базы/очереди ----------
migrate:
	$(VENV_PY) -m service.bootstrap

# ---------- Линт ----------
lint: lint-python lint-frontend

lint-python:
	$(VENV_RUFF) check service scripts

lint-frontend:
	cd frontend && npm run lint

# ---------- Тесты ----------
test: test-python test-frontend

test-python:
	$(VENV_PYTEST)

test-frontend:
	cd frontend && npm test

# ---------- Сборка frontend ----------
build: frontend-install
	cd frontend && npm run build

# ---------- Деплой ----------
# Лабораторная 5: приложение (api + worker + frontend) поднимается локально.
deploy: frontend-install
	@test -f .env || { \
		echo "Ошибка: нет .env. Скопируйте .env.example и укажите DATABASE_URL (Supabase)."; \
		exit 1; \
	}
	@test -f frontend/.env.local || { \
		echo "Ошибка: нет frontend/.env.local. Выполните make observability-up"; \
		echo "(он создаст DSN) или скопируйте frontend/.env.example и заполните"; \
		echo "(VITE_API_BASE=http://localhost:$(API_PORT), VITE_SENTRY_DSN)."; \
		exit 1; \
	}
	@grep -q '^SENTRY_DSN=.' .env 2>/dev/null || \
		echo "[!] SENTRY_DSN пуст: события api/worker не уйдут в GlitchTip (make observability-up)"
	@echo "-> build frontend (release $(RELEASE))"
	@$(VENV_PY) scripts/observability.py set-release --release "$(RELEASE)"
	cd frontend && VITE_BASE=/ npm run build
	@echo "-> поднимаю api, worker и frontend (docker compose, release $(RELEASE))"
	SENTRY_RELEASE="$(RELEASE)" $(APP_COMPOSE) up -d --build
	@echo "api:      http://localhost:$(API_PORT)/health"
	@echo "worker:   http://localhost:$(WORKER_PORT)/health"
	@echo "frontend: http://localhost:$(FRONTEND_PORT)"
	@echo "release:  $(RELEASE)  (искать в GlitchTip → Releases)"

app-down:
	@$(APP_COMPOSE) down
	@echo "стек приложения остановлен"

app-logs:
	$(APP_COMPOSE) logs --tail=200 api worker frontend

# Облачный деплой лабораторной 4 (Render + GitHub Pages) — оставлен без изменений.
deploy-cloud: deploy-backend deploy-frontend

deploy-backend:
	@test -n "$(RENDER_API_DEPLOY_HOOK)" || { echo "Ошибка: задайте RENDER_API_DEPLOY_HOOK (см. .env.example)"; exit 1; }
	@echo "-> deploy scrape-api"
	@curl -fsS -X POST "$(RENDER_API_DEPLOY_HOOK)" && echo ""
	@test -n "$(RENDER_WORKER_DEPLOY_HOOK)" || { echo "Ошибка: задайте RENDER_WORKER_DEPLOY_HOOK (см. .env.example)"; exit 1; }
	@echo "-> deploy scrape-worker"
	@curl -fsS -X POST "$(RENDER_WORKER_DEPLOY_HOOK)" && echo ""

deploy-frontend:
	@echo "-> build frontend"
	cd frontend && npm run build
	@echo "-> publish frontend to GitHub Pages (ветка gh-pages)"
	cd frontend && npm run deploy

# ---------- Сквозная проверка ----------
smoke:
	$(VENV_PY) scripts/smoke.py --api-url "$(API_URL)" --url "$(SMOKE_URL)" --timeout "$(SMOKE_TIMEOUT)"

# ---------- Логи ----------
logs:
	@if [ -n "$(RENDER_API_KEY)" ] && [ -n "$(RENDER_OWNER_ID)" ] && [ -n "$(RENDER_API_SERVICE_ID)" ]; then \
		curl -fsS -H "Authorization: Bearer $(RENDER_API_KEY)" \
			"https://api.render.com/v1/logs?ownerId=$(RENDER_OWNER_ID)&resource=$(RENDER_API_SERVICE_ID)&limit=100"; \
	else \
		echo "Задайте RENDER_API_KEY, RENDER_OWNER_ID, RENDER_API_SERVICE_ID (см. .env.example)."; \
		echo "Либо откройте Dashboard -> сервис -> Logs."; \
	fi

# ---------- Наблюдаемость (лабораторная 5) ----------
observability-up:
	@sh scripts/observability_up.sh

# Повторный провижининг без перезапуска стека (идемпотентно).
observability-init:
	@$(VENV_PY) scripts/observability.py provision --glitchtip-url "$(GLITCHTIP_URL)"

observability-down:
	@$(OBS_COMPOSE) down
	@echo "GlitchTip остановлен. Данные остались в volume glitchtip-pg — события не потеряны."

observability-status:
	@$(VENV_PY) scripts/observability.py status --glitchtip-url "$(GLITCHTIP_URL)" \
		--mailpit-url "$(MAILPIT_URL)"

# Учебный инцидент: worker останавливается, задача обязана дождаться его в очереди.
incident:
	@$(VENV_PY) scripts/observability.py incident --mailpit-url "$(MAILPIT_URL)"

# Ошибка скрапера: задача должна упасть в failed, а событие — попасть в GlitchTip.
incident-scraper:
	@$(VENV_PY) scripts/observability.py incident-scraper --api-url "$(API_URL)"

recover:
	@$(VENV_PY) scripts/observability.py recover

verify-recovery:
	@$(VENV_PY) scripts/observability.py verify-recovery --api-url "$(API_URL)"

# ---------- Очистка ----------
clean:
	rm -rf $(VENV) frontend/node_modules frontend/dist .pytest_cache .ruff_cache .observability
	-find . -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null
	@echo "очищено"

# ---------- CI ----------
ci: install lint test
