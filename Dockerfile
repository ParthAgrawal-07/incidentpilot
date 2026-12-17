# IncidentPilot's API and worker: one image, the command picks which (ADR-0020).
# Used by the one-VM deploy (`make deploy-up`, docs/deploy.md). Build context is the repo root,
# so the image installs exactly what uv.lock pins. git is here because the repo tools and the
# fix agent read the checkout mounted at /repo.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install --yes --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/app/.venv PATH="/app/.venv/bin:$PATH"
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-install-project --no-default-groups
COPY src ./src
RUN uv sync --locked --no-default-groups --no-editable \
    && rm -rf src /usr/local/bin/uv

# Read relative to the working directory: the service catalog and the runbooks to index.
COPY config ./config
COPY runbooks ./runbooks

RUN useradd --uid 10001 --create-home incidentpilot
USER incidentpilot

EXPOSE 8800
HEALTHCHECK --interval=10s --timeout=3s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8800/healthz')"
CMD ["python", "-m", "incidentpilot", "api", "--host", "0.0.0.0", "--port", "8800"]
