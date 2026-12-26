"""Log severity normalisation shared by the snapshot reader and the live log source."""

from typing import Final

from copilot.engine.telemetry.models import LogLevel

LEVEL_ALIASES: Final = {"WARNING": "WARN", "FATAL": "ERROR", "CRITICAL": "ERROR", "TRACE": "DEBUG"}


def to_level(raw: str) -> LogLevel:
    """Map any known spelling to a `LogLevel`; raise `ValueError` for an unknown one."""
    level = raw.upper()
    return LogLevel(LEVEL_ALIASES.get(level, level))


def levels_from(minimum: LogLevel) -> tuple[LogLevel, ...]:
    """`minimum` and every more severe level, in ascending order."""
    order = tuple(LogLevel)
    return order[order.index(minimum) :]
