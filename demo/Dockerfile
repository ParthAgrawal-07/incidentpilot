# One image recipe for all four demo services; SERVICE picks which app uvicorn runs.
# Build context is the repo root so the image installs exactly what uv.lock pins.
FROM python:3.12-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/app/.venv PATH="/app/.venv/bin:$PATH"
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --only-group demo --no-default-groups

COPY demo ./demo
# /data is where the alert sink keeps its log; a named volume copies this owner on first use.
RUN useradd --uid 10001 --no-create-home demo && mkdir -p /data && chown demo:demo /data
USER demo

ARG SERVICE
ENV SERVICE=${SERVICE}
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"
CMD ["sh", "-c", "exec uvicorn demo.services.${SERVICE}:app --host 0.0.0.0 --port 8000 --no-access-log"]
