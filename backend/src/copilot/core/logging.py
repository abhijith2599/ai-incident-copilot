"""Structured logging: structlog on top of stdlib logging, one pipeline for app and library logs.

Containers log JSON to stdout (collected by the OTel Collector); local runs get readable console output and,
when `log_dir` is set, a daily-rotated file. Every line carries the bound request/run/incident ids, and
secrets and database error details are masked before anything is written. Prompts and LLM payloads are never
logged here.

Masking runs twice: on the event fields (by field name and by secret shape), then on the rendered line (by
shape only). The second pass catches values that only become text at render time, such as stdlib `%s`
arguments, which is why field-name masking cannot protect them: log secrets as fields, never inside messages.
"""

import logging
import sys
from collections.abc import Mapping
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any, Protocol, TextIO

import structlog
from pydantic import BaseModel
from structlog.types import EventDict, Processor, WrappedLogger

from copilot.core.constants import (
    ERROR_DETAIL_PATTERN,
    HEADER_LOGGERS,
    LOG_CONTEXT_KEYS,
    REDACTED,
    SECRET_VALUE_PATTERN,
    SENSITIVE_KEY_EXACT,
    SENSITIVE_KEY_SUFFIXES,
    SENSITIVE_KEY_WORDS,
)

HANDLER_NAME_PREFIX = "copilot"
DEFAULT_PROCESS_NAME = "api"
ROTATE_AT = "midnight"


class LogSettings(Protocol):
    """What `configure_logging` needs of the settings of a process."""

    @property
    def log_level(self) -> str:
        """The level of everything that is not a noisy library."""
        ...

    @property
    def log_json(self) -> bool:
        """JSON on the console instead of readable text."""
        ...

    @property
    def log_dir(self) -> Path | None:
        """Where the daily file goes; None for no file."""
        ...

    @property
    def log_retention_days(self) -> int:
        """How many daily files are kept."""
        ...

    @property
    def noisy_loggers(self) -> Mapping[str, str]:
        """The levels of libraries that say too much."""
        ...


def is_sensitive_key(key: str) -> bool:
    """Return True if a field name looks like it holds a secret."""
    normalized = key.lower().replace("-", "_")
    if normalized in SENSITIVE_KEY_EXACT or normalized.endswith(SENSITIVE_KEY_SUFFIXES):
        return True
    return bool(set(normalized.split("_")) & SENSITIVE_KEY_WORDS)


def scrub_text(text: str) -> str:
    """Mask anything in `text` shaped like a secret."""
    return SECRET_VALUE_PATTERN.sub(REDACTED, text)


def _mask(text: str) -> str:
    # Field values only: on a rendered JSON line the cut would run past the value and break the line.
    return scrub_text(ERROR_DETAIL_PATTERN.sub(f"DETAIL: {REDACTED}", text))


# Log events are arbitrary JSON-like data, so values are typed as Any.
def redact(value: Any) -> Any:
    """Return a copy of `value` with secret fields and provider keys masked, at any depth."""
    if isinstance(value, bool | int | float | None):
        return value
    if isinstance(value, Mapping):
        return {k: REDACTED if is_sensitive_key(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, BaseModel):
        return redact(value.model_dump(mode="json"))
    if isinstance(value, list | tuple | set | frozenset):
        return [redact(item) for item in value]
    # Exceptions and other objects are rendered with str() later, so mask that text now.
    return _mask(value if isinstance(value, str) else str(value))


def _redact_processor(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    redacted: EventDict = redact(event_dict)
    return redacted


def _shared_processors() -> list[Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.format_exc_info,
        _redact_processor,
    ]


def _scrubbed(renderer: Processor) -> Processor:
    def render(logger: WrappedLogger, method: str, event_dict: EventDict) -> str:
        return scrub_text(str(renderer(logger, method, event_dict)))

    return render


def _formatter(renderer: Processor) -> logging.Formatter:
    return structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=_shared_processors(),
        processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, _scrubbed(renderer)],
    )


def _build_handlers(settings: LogSettings, process_name: str, stream: TextIO) -> list[logging.Handler]:
    console_renderer: Processor = (
        structlog.processors.JSONRenderer()
        if settings.log_json
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    console = logging.StreamHandler(stream)
    console.set_name(f"{HANDLER_NAME_PREFIX}-console")
    console.setFormatter(_formatter(console_renderer))
    handlers: list[logging.Handler] = [console]
    if settings.log_dir is not None:
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = TimedRotatingFileHandler(
            # One file per process: on Windows, rollover fails if another process has the file open.
            settings.log_dir / f"copilot-{process_name}.log",
            when=ROTATE_AT,
            backupCount=settings.log_retention_days,
            encoding="utf-8",
            utc=True,
        )
        file_handler.set_name(f"{HANDLER_NAME_PREFIX}-file")
        file_handler.setFormatter(_formatter(structlog.processors.JSONRenderer()))
        handlers.append(file_handler)
    return handlers


def _replace_own_handlers(root: logging.Logger, handlers: list[logging.Handler]) -> None:
    # Only our handlers are swapped, so handlers added by others (pytest, uvicorn) survive a second call.
    for old in [h for h in root.handlers if (h.get_name() or "").startswith(HANDLER_NAME_PREFIX)]:
        root.removeHandler(old)
        old.close()
    for handler in handlers:
        root.addHandler(handler)


def _set_library_levels(settings: LogSettings) -> None:
    # The settings may leave the header loggers out, or name only a child such as httpcore.http11.
    for name, level in {
        **dict.fromkeys(HEADER_LOGGERS, settings.log_level),
        **settings.noisy_loggers,
    }.items():
        logger = logging.getLogger(name)
        logger.setLevel(level)
        if name.partition(".")[0] in HEADER_LOGGERS:
            logger.setLevel(max(logger.level, logging.INFO))


def configure_logging(
    settings: LogSettings, process_name: str = DEFAULT_PROCESS_NAME, *, stream: TextIO | None = None
) -> None:
    """Set up logging for the whole process (`api` or `worker`). Safe to call more than once.

    Call it before anything else logs: records emitted earlier bypass redaction. A command that prints a
    result passes stderr as `stream`, which is stdout otherwise.
    """
    structlog.configure(
        processors=[*_shared_processors(), structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    root = logging.getLogger()
    root.setLevel(settings.log_level)
    _replace_own_handlers(root, _build_handlers(settings, process_name, stream or sys.stdout))
    _set_library_levels(settings)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a structured logger; log with key-value fields: `log.info("run_started", run_id=...)`."""
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger


def bind_log_context(**ids: str) -> None:
    """Attach request/run/incident ids to every log line in the current context."""
    unknown = set(ids) - LOG_CONTEXT_KEYS
    if unknown:
        raise ValueError(f"unknown log context keys: {sorted(unknown)}; allowed: {sorted(LOG_CONTEXT_KEYS)}")
    structlog.contextvars.bind_contextvars(**ids)


def clear_log_context() -> None:
    """Remove all ids bound in the current context (call at the end of a request or run)."""
    structlog.contextvars.clear_contextvars()
