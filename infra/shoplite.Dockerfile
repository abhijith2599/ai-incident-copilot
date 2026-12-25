# One image per ShopLite service, selected by SERVICE. The build context is a ShopLite project root:
# docker compose -f infra/compose.yaml build gateway
FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-bookworm
RUN useradd --system --uid 10001 --create-home shoplite
WORKDIR /app
COPY --from=build --chown=shoplite:shoplite /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER shoplite
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=10 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
# shoplite starts OpenTelemetry itself (common/telemetry.py); opentelemetry-instrument would do it twice.
CMD ["python", "-m", "shoplite"]
# Last, so the four images share every layer above.
ARG SERVICE
ENV SHOPLITE_SERVICE=${SERVICE}
