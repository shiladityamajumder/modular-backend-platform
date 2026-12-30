# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

FROM python:3.14-slim AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app

# --- Dependencies: rebuilt only when the lock file changes ----------------------
FROM base AS dependencies
COPY --from=uv /uv /bin/uv
# The environment lives outside /app, so mounting your code does not hide it.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

# --- Development: used by compose.yaml ------------------------------------------
FROM dependencies AS development
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen
COPY . .

# --- Production: no build tools, no development packages, not root --------------
FROM base AS production
ENV ENVIRONMENT=production
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
COPY --from=dependencies /opt/venv /opt/venv
COPY app ./app
COPY migrations ./migrations
COPY web ./web
COPY alembic.ini ./
# Only used if the files are stored on this server. A new volume copies the owner from here.
RUN mkdir /files && chown app /files
USER 10001
EXPOSE 8000 9000
HEALTHCHECK --interval=5s --timeout=5s --retries=12 CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/health/live', timeout=4)"]
# One process in each container: run more containers to use more processors.
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--no-access-log", "--no-server-header", "--timeout-graceful-shutdown", "25"]
