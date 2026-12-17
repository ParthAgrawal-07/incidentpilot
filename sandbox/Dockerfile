# The fix sandbox (IP-16, ADR-0017): Python, the demo services' dependencies and pytest.
# Nothing else: no compilers, no git, no network tools. The code under test is not baked in;
# DockerSandbox passes it in per run, and the container runs as nobody with no network.
# Build context is the repo root so the image installs exactly what uv.lock pins.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/app/.venv PATH="/app/.venv/bin:$PATH"
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --only-group sandbox --no-default-groups \
    && rm /usr/local/bin/uv

USER 65534:65534
WORKDIR /tmp
CMD ["python", "-c", "print('the sandbox runs only what DockerSandbox gives it')"]
