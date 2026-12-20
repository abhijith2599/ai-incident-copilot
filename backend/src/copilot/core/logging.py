"""Structured logging: structlog on top of stdlib logging, one pipeline for app and library logs.

Containers log JSON to stdout (collected by the OTel Collector); local runs get readable console output and,
when `log_dir` is set, a daily-rotated file. Every line carries the bound request/run/incident ids, and
secrets are masked before anything is written. Prompts and LLM payloads are never logged here.
"""

import logging
import sys
from collections.abc import Mapping
from logging.handlers import TimedRotatingFileHandler
from typing import Any

import structlog
from structlog.types import EventDict, Processor, WrappedLogger

from copilot.core.config import Settings
from copilot.core.constants import (
    LOG_CONTEXT_KEYS,
    REDACTED,
    SECRET_VALUE_PATTERN,
    SENSITIVE_KEY_SUFFIXES,
    SENSITIVE_KEY_WORDS,
)

HANDLER_NAME_PREFIX = "copilot"
LOG_FILE_NAME = "copilot.log"
ROTATE_AT = "midnight"


def is_sensitive_key(key: str) -> bool:
    """Return True if a field name looks like it holds a secret."""
    normalized = key.lower().replace("-", "_")
    words = set(normalized.split("_"))
    return bool(words & SENSITIVE_KEY_WORDS) or normalized.endswith(SENSITIVE_KEY_SUFFIXES)


# Log events are arbitrary JSON-like data, so values are typed as Any.
def redact(value: Any) -> Any:
    """Return a copy of `value` with secret fields and provider keys masked, at any depth."""
    if isinstance(value, Mapping):
        return {k: REDACTED if is_sensitive_key(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return SECRET_VALUE_PATTERN.sub(REDACTED, value)
    return value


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


def _formatter(renderer: Processor) -> logging.Formatter:
    return structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=_shared_processors(),
        processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, renderer],
    )


def _build_handlers(settings: Settings) -> list[logging.Handler]:
    console_renderer: Processor = (
        structlog.processors.JSONRenderer()
        if settings.log_json
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    console = logging.StreamHandler(sys.stdout)
    console.set_name(f"{HANDLER_NAME_PREFIX}-console")
    console.setFormatter(_formatter(console_renderer))
    handlers: list[logging.Handler] = [console]
    if settings.log_dir is not None:
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = TimedRotatingFileHandler(
            settings.log_dir / LOG_FILE_NAME,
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


def configure_logging(settings: Settings) -> None:
    """Set up logging for the whole process. Safe to call more than once."""
    structlog.configure(
        processors=[*_shared_processors(), structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    root = logging.getLogger()
    root.setLevel(settings.log_level)
    _replace_own_handlers(root, _build_handlers(settings))
    for name, level in settings.noisy_loggers.items():
        logging.getLogger(name).setLevel(level)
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
