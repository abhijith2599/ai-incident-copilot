"""Keeps exception text out of the SDK's logs: it can hold log lines, paths, queries or a database address.

The SDK catches a crashing tool itself and logs the whole traceback, so our own code can't leave the text out.
"""

import logging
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


_MAX_CAUSES: Final = 10  # causes can form a circle


def guard_sdk_logs() -> None:
    """Replace tracebacks in SDK logs by the error type and place. Safe to call repeatedly."""
    for name in GUARDED_LOGGERS:
        logging.getLogger(name).addFilter(_drop_exception_text)


def describe(error: BaseException) -> str:
    """Name the error at the root and the function that raised it, without its message or file."""
    for _ in range(_MAX_CAUSES):
        if error.__cause__ is None:
            break
        error = error.__cause__
    return f"{type(error).__name__} in {_innermost(error.__traceback__)}"


def _drop_exception_text(record: logging.LogRecord) -> bool:
    if record.levelno < logging.WARNING:
        return False  # these quote request bodies and the text of tool errors
    if isinstance(record.exc_info, tuple) and record.exc_info[1] is not None:
        record.msg = f"{record.getMessage()} ({describe(record.exc_info[1])})"
        record.args = None
        record.exc_info = record.exc_text = None
    return True


def _innermost(trace: TracebackType | None) -> str:
    if trace is None:
        return "unknown"
    while trace.tb_next is not None:
        trace = trace.tb_next
    return f"{trace.tb_frame.f_code.co_name}:{trace.tb_lineno}"
