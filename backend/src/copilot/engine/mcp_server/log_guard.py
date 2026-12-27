"""Keeps exception text out of the SDK's logs: it can hold log lines, paths, queries or a database address.

The SDK catches a crashing tool itself and logs the whole traceback, so our own code can't leave the text out.
"""

import logging
import re
from types import TracebackType
from typing import Final

# Every SDK module that logs exceptions, except for transports and OAuth parts that we do not serve.
GUARDED_LOGGERS: Final = (
    "mcp.server._results",
    "mcp.server._streamable_http_modern",
    "mcp.server.mcpserver._resources",
    "mcp.server.mcpserver.server",
    "mcp.server.request_state",
    "mcp.server.runner",
    "mcp.server.streamable_http",
    "mcp.server.streamable_http_manager",
    "mcp.server.subscriptions",
    "mcp.shared._middleware",
    "mcp.shared.dispatcher",
    "mcp.shared.jsonrpc_dispatcher",
)


# The HTTP server logs what escapes the application. A failed start or stop arrives as traceback text.
SERVER_LOGGER: Final = "uvicorn.error"
_TRACEBACK: Final = "Traceback (most recent call last)"
# The event loop quotes exceptions in the message too: after the first line, or in brackets on it.
LOOP_LOGGER: Final = "asyncio"
_QUOTED: Final = re.compile(r"[\n<(]")
_MAX_CAUSES: Final = 10  # causes can form a circle


def guard_sdk_logs() -> None:
    """Replace tracebacks in SDK logs by the error type and place. Safe to call repeatedly."""
    for name in GUARDED_LOGGERS:
        logging.getLogger(name).addFilter(_drop_exception_text)
    logging.getLogger(LOOP_LOGGER).addFilter(_scrub_loop_record)


def guard_server_logs() -> None:
    """Keep exception text out of the HTTP server's logs. Safe to call repeatedly."""
    logging.getLogger(SERVER_LOGGER).addFilter(_scrub_server_record)


def describe(error: BaseException) -> str:
    """Name the error at the root and the function that raised it, without its message or file."""
    for _ in range(_MAX_CAUSES):
        # A timeout is what happened; its cause is only the cancellation that carried it out.
        if error.__cause__ is None or isinstance(error, TimeoutError):
            break
        error = error.__cause__
    return f"{type(error).__name__} in {_innermost(error.__traceback__)}"


def _drop_exception_text(record: logging.LogRecord) -> bool:
    if record.levelno < logging.WARNING:
        return False  # these quote request bodies and the text of tool errors
    _replace_exception_text(record)
    return True


def _scrub_server_record(record: logging.LogRecord) -> bool:
    if _TRACEBACK in record.getMessage():
        record.msg, record.args = "the application failed to start or stop", None
    _replace_exception_text(record)
    return True


def _scrub_loop_record(record: logging.LogRecord) -> bool:
    record.msg, record.args = _QUOTED.split(record.getMessage(), maxsplit=1)[0].rstrip(), None
    _replace_exception_text(record)
    return True


def _replace_exception_text(record: logging.LogRecord) -> None:
    if isinstance(record.exc_info, tuple) and record.exc_info[1] is not None:
        record.msg = f"{record.getMessage()} ({describe(record.exc_info[1])})"
        record.args = None
        record.exc_info = record.exc_text = None


def _innermost(trace: TracebackType | None) -> str:
    if trace is None:
        return "unknown"
    while trace.tb_next is not None:
        trace = trace.tb_next
    return f"{trace.tb_frame.f_code.co_name}:{trace.tb_lineno}"
