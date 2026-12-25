"""JSON logging on stdout, with the active OpenTelemetry span's ids on every line."""

import logging
import sys
import threading
import time
from collections.abc import Mapping
from typing import Any

import structlog
from opentelemetry import trace
from structlog.typing import EventDict, Processor, WrappedLogger

TRACE_ID_WIDTH = 32
SPAN_ID_WIDTH = 16
TELEMETRY_LOGGER = "opentelemetry"
TELEMETRY_LOG_WINDOW_S = 300.0
TELEMETRY_LOG_MAX_KEYS = 256

RepeatKey = tuple[str, int, str, tuple[str, ...], str | None]


def add_trace_context(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """Add `trace_id` and `span_id` when a valid span is active; leave them out otherwise."""
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        event_dict["trace_id"] = format(context.trace_id, f"0{TRACE_ID_WIDTH}x")
        event_dict["span_id"] = format(context.span_id, f"0{SPAN_ID_WIDTH}x")
    return event_dict


def _service_adder(service: str) -> Processor:
    def add_service(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
        event_dict["service"] = service
        return event_dict

    return add_service


def _repeat_key(record: logging.LogRecord) -> RepeatKey:
    """Identify a message by what it reports; float arguments (retry delays) differ on every repeat."""
    args = record.args.values() if isinstance(record.args, Mapping) else record.args or ()
    details = tuple(str(arg) for arg in args if not isinstance(arg, float))
    error = record.exc_info[0] if record.exc_info else None
    return record.name, record.levelno, str(record.msg), details, error.__name__ if error else None


class TelemetryLogLimiter(logging.Filter):
    """Pass each distinct OpenTelemetry SDK message once per window; pass everything else.

    With no collector running every export fails and retries, several lines every few seconds, which
    would bury the application's own logs.
    """

    def __init__(self) -> None:
        """Start with nothing seen."""
        super().__init__()
        self._last_passed: dict[RepeatKey, float] = {}
        self._lock = threading.Lock()  # traces and metrics are exported from separate threads

    @property
    def tracked(self) -> int:
        """How many distinct messages are remembered; at most TELEMETRY_LOG_MAX_KEYS."""
        return len(self._last_passed)

    def filter(self, record: logging.LogRecord) -> bool:
        """Return False for a repeat inside the window. When full, the oldest message is forgotten."""
        if record.name.split(".", 1)[0] != TELEMETRY_LOGGER:
            return True
        key = _repeat_key(record)
        now = time.monotonic()
        with self._lock:
            last = self._last_passed.get(key)
            if last is not None and now - last < TELEMETRY_LOG_WINDOW_S:
                return False
            self._last_passed.pop(key, None)
            if len(self._last_passed) >= TELEMETRY_LOG_MAX_KEYS:
                del self._last_passed[next(iter(self._last_passed))]
            self._last_passed[key] = now
        return True


def configure_logging(service: str) -> None:
    """Route structlog and stdlib logging (uvicorn included) to one JSON handler; safe to call twice."""
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
        _service_adder(service),
        add_trace_context,
        structlog.processors.format_exc_info,
    ]
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.EventRenamer("message"),
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    handler.addFilter(TelemetryLogLimiter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)


def get_logger(name: str) -> Any:
    """Return a structlog logger."""
    return structlog.get_logger(name)
