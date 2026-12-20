# Build context is the repository root: docker compose -f infra/compose.yaml build api
FROM ghcr.io/astral-sh/uv:0.11-python3.12-bookworm-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-bookworm
RUN useradd --system --uid 10001 --create-home copilot
WORKDIR /app
COPY --from=build --chown=copilot:copilot /app/.venv /app/.venv
COPY --chown=copilot:copilot backend/alembic.ini ./alembic.ini
COPY --chown=copilot:copilot backend/migrations ./migrations
COPY --chown=copilot:copilot backend/config ./config
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 LOG_JSON=true API_HOST=0.0.0.0
USER copilot
EXPOSE 8000
CMD ["python", "-m", "copilot"]
