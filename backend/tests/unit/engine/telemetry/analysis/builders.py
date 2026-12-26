"""Short builders for spans and log records."""

from datetime import UTC, datetime, timedelta
from typing import Any

from copilot.engine.telemetry import LogLevel, LogRecord, Span

START = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
TRACE = "a" * 32


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


def span(
    span_id: str, parent: str | None = None, service: str = "gateway", ms: float = 10, **fields: Any
) -> Span:
    fields = {"operation": f"{service}.handle", "start": START, "trace_id": TRACE, **fields}
    return Span(span_id=span_id, parent_span_id=parent, service=service, duration_ms=ms, **fields)


def http_to(target: str) -> dict[str, Any]:
    host, _, port = target.partition(":")
    return {"url.full": f"http://{target}/x", "server.address": host, "server.port": int(port)}


def redis_at(target: str) -> dict[str, Any]:
    host, _, port = target.partition(":")
    return {"db.system": "redis", "server.address": host, "server.port": int(port)}


def postgres_at(target: str) -> dict[str, Any]:
    host, _, port = target.partition(":")
    return {"db.system": "postgresql", "net.peer.name": host, "net.peer.port": int(port)}


def record(message: str, seconds: float = 0, trace_id: str | None = TRACE, **fields: Any) -> LogRecord:
    fields = {"level": LogLevel.ERROR, "service": "payments", **fields}
    return LogRecord(ts=at(seconds), message=message, trace_id=trace_id, **fields)


SITE = "/app/.venv/lib/python3.12/site-packages"


def traceback_text(last: str = "KeyError: -1", *frames: str) -> str:
    lines = [f'  File "{file}", line {number}, in {name}\n    code()\n' for file, number, name in _FRAMES]
    lines += [f'  File "{frame}", line 7, in helper\n    code()\n' for frame in frames]
    return "Traceback (most recent call last):\n" + "".join(lines) + last


_FRAMES = (
    (f"{SITE}/starlette/routing.py", 697, "__call__"),
    (f"{SITE}/shoplite/payments/router.py", 37, "create_payment"),
    (f"{SITE}/shoplite/payments/service.py", 23, "round_amount"),
)
