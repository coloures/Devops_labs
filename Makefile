# Единственная точка входа лабораторной 4 (облачный асинхронный сервис).
#
# Запускать в POSIX-окружении: WSL2 / Linux / macOS (GNU make + sh + npm).
# Код лабораторных 1-3 остаётся в репозитории, но цели make — под lab4.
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
SCRAPER_MODE      ?= http
SMOKE_URL         ?= https://quotes.toscrape.com/
SMOKE_TIMEOUT     ?= 600

# Для локального запуска API должен знать, куда «будить» воркер, а CORS — кого пускать.
export WORKER_URL FRONTEND_ORIGINS SCRAPER_MODE

.PHONY: help check-tools install frontend-install dev dev-api dev-worker dev-frontend \
        migrate lint lint-python lint-frontend test test-python test-frontend build \
        deploy deploy-backend deploy-frontend smoke logs clean ci

help:
	@echo "Лабораторная 4: облачный асинхронный сервис скрапинга"
	@echo ""
	@echo "  make install     поставить зависимости backend (venv) и frontend (npm)"
	@echo "  make dev         поднять API, воркер и frontend локально"
	@echo "  make migrate     применить схему и создать очередь pgmq в Supabase"
	@echo "  make lint        статическая проверка (ruff + tsc)"
	@echo "  make test        тесты (pytest + vitest)"
	@echo "  make build       собрать frontend в frontend/dist"
	@echo "  make deploy      backend (Render hooks) + frontend (GitHub Pages)"
	@echo "  make smoke       сквозная проверка сервиса (API_URL=$(API_URL))"
	@echo "  make logs        логи сервиса из Render API"
	@echo "  make clean       удалить venv, node_modules, dist и кэши"
	@echo "  make ci          install + lint + test"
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
deploy: deploy-backend deploy-frontend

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

# ---------- Очистка ----------
clean:
	rm -rf $(VENV) frontend/node_modules frontend/dist .pytest_cache .ruff_cache
	-find . -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null
	@echo "очищено"

# ---------- CI ----------
ci: install lint test
