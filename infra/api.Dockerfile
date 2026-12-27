# The api and the tool server. Build context is the repository root:
# docker compose -f infra/compose.yaml build api mcp
FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-bookworm AS runtime
RUN useradd --system --uid 10001 --create-home copilot
WORKDIR /app
COPY --from=build --chown=copilot:copilot /app/.venv /app/.venv
COPY --chown=copilot:copilot backend/alembic.ini ./alembic.ini
COPY --chown=copilot:copilot backend/migrations ./migrations
COPY --chown=copilot:copilot backend/config ./config
# The installed package cannot locate backend/config from site-packages, so point at the copied file.
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 LOG_JSON=true \
    MODELS_FILE=/app/config/models.yaml

# The tool server: git reads the deploy history, mounted at /data/deploy-repo.
FROM runtime AS mcp
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
# The mounted repository belongs to another user than ours; git is told to trust that one directory only.
RUN git config --system --add safe.directory /data/deploy-repo \
    && git config --system --add safe.directory /data/deploy-repo/.git
ENV MCP_HOST=0.0.0.0 MCP_POLICY_FILE=/app/config/mcp/policy.yaml \
    MCP_PUBLIC_KEY_FILE=/run/mcp/public/public.pem METRIC_QUERIES_FILE=/app/config/telemetry/metrics.yaml \
    SNAPSHOT_DIR=/data/snapshots DEPLOY_REPO=/data/deploy-repo
USER copilot
# The root filesystem is read-only; DuckDB spills into the working directory, so that is the tmpfs.
WORKDIR /tmp
EXPOSE 8100
CMD ["python", "-m", "copilot.mcp_app"]

# Last, so a build without a target gives the api.
FROM runtime AS api
ENV API_HOST=0.0.0.0
USER copilot
EXPOSE 8000
CMD ["python", "-m", "copilot"]
