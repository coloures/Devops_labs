# Образ воркера лабораторной 4 с браузером (Playwright + Chromium).
#
# Нужен ТОЛЬКО для режима SCRAPER_MODE=playwright: нативный Python-рантайм
# Render не умеет ставить системные зависимости Chromium, поэтому воркер
# собирается из этого Dockerfile.
#
# Как включить — в render.yaml у сервиса scrape-worker заменить:
#   runtime: python  ->  runtime: docker
#   (удалить buildCommand/startCommand) и добавить:
#   dockerContext: .
#   dockerfilePath: ./service/Dockerfile
#   envVars: ...  - key: SCRAPER_MODE   value: playwright
#
# Внимание: бесплатный инстанс Render — 512 MB RAM / 0.1 CPU. Chromium
# поднимается медленно и может не влезть в память. Если задача падает по OOM —
# вернитесь к SCRAPER_MODE=http (там браузер не нужен).

# ---------- Стадия 1: зависимости (venv + playwright) ----------
FROM python:3.12-slim-bookworm AS deps
WORKDIR /app
RUN python -m venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"
COPY service/requirements.txt ./requirements.txt
COPY service/requirements-playwright.txt ./requirements-playwright.txt
RUN pip install --no-cache-dir -r requirements.txt -r requirements-playwright.txt

# ---------- Стадия 2: браузер (Chromium + системные библиотеки) ----------
# Отдельная стадия: изменение кода НЕ перекачивает Chromium (слой кэшируется).
FROM deps AS browser
# libatomic1 нужен бинарнику node из комплекта playwright — без него
# `playwright install` падает на slim-образе (exit 127).
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 \
 && rm -rf /var/lib/apt/lists/* \
 && playwright install --with-deps chromium

# ---------- Стадия 3: рантайм (браузер + код) ----------
FROM browser AS runtime
WORKDIR /app
COPY src/ ./src/
COPY service/ ./service/

# Режим браузера + флаги, уменьшающие потребление памяти на free-инстансе.
ENV SCRAPER_MODE=playwright
ENV PLAYWRIGHT_ARGS="--no-sandbox --disable-dev-shm-usage --disable-gpu --single-process --no-zygote"
ENV PYTHONUNBUFFERED=1

CMD ["sh", "-c", "uvicorn service.worker:app --host 0.0.0.0 --port ${PORT:-8080}"]
