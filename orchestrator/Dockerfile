# onboarding-orchestrator (Cloud Run)
# Build from the repo root, because the service reads ../config/*.yaml:
#   docker build -f orchestrator/Dockerfile -t onboarding-orchestrator .
# The same image runs migrations (for example as a Cloud Run job):
#   docker run --rm -e DATABASE_URL=... onboarding-orchestrator alembic upgrade head

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/orchestrator/.venv/bin:$PATH" \
    PORT=8080

# Same layout as the repo: the code finds config/ four levels above its modules.
WORKDIR /app/orchestrator

# Dependencies first, so code changes reuse this layer.
COPY orchestrator/pyproject.toml orchestrator/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY config/ /app/config/
COPY orchestrator/ ./
RUN uv sync --locked --no-dev

RUN useradd --system --uid 10001 app
USER app

EXPOSE 8080
# Cloud Run sets PORT.
CMD ["sh", "-c", "exec uvicorn onboarding_orchestrator.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
