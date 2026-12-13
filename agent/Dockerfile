# onboarding-agent (private Cloud Run service; only the orchestrator calls /invoke)
# Build from the repo root, like the orchestrator:
#   docker build -f agent/Dockerfile -t onboarding-agent .

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/agent/.venv/bin:$PATH" \
    PORT=8080

WORKDIR /app/agent

COPY agent/pyproject.toml agent/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY agent/ ./
RUN uv sync --locked --no-dev

RUN useradd --system --uid 10001 app
USER app

EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn onboarding_agent.main:app --host 0.0.0.0 --port ${PORT}"]
