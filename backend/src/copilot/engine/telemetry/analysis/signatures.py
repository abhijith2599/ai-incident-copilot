"""Group the error lines of a service into failures with one cause."""

import re
from collections import defaultdict, deque
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from copilot.engine.telemetry.analysis.masking import short_line
from copilot.engine.telemetry.analysis.normalise import normalise
from copilot.engine.telemetry.analysis.tracebacks import Traceback, exception_text, parse_traceback
from copilot.engine.telemetry.evidence import ErrorReport, ErrorSignature
from copilot.engine.telemetry.levels import levels_from
from copilot.engine.telemetry.limits import (
    MAX_EXAMPLE_CHARS,
    MAX_SIGNATURE_TRACES,
    MAX_SIGNATURES,
)
from copilot.engine.telemetry.models import LogLevel, LogRecord

MIN_SIGNATURE_LEVEL: Final = LogLevel.WARN
_WORST_FIRST: Final = levels_from(MIN_SIGNATURE_LEVEL)[::-1]
# The app logs a failure with its trace id and the web server logs the same exception again, without one.
ECHO_DELAY: Final = timedelta(seconds=1)
_ERROR_ATTRIBUTE: Final = "error"
_UPSTREAM_ATTRIBUTE: Final = "upstream"
_STATUS_ATTRIBUTE: Final = "status"
_STATUS_RE = re.compile(r"[1-5][0-9]{2}", re.ASCII)
_MAX_NAME_CHARS: Final = 100
# The address of a failed connection, as in "Error 111 connecting to redis-upstream:16380". Only that: other
# words with a number, such as an order id, would make a kind of every single line.
_CONNECT_RE = re.compile(r"\bconnect(?:ing|ion)? to ([a-z][a-z0-9.-]{0,62}:[0-9]{2,5})\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _Kind:
    """What the lines of one group have in common."""

    key: Hashable
    level: LogLevel
    exception_type: str | None
    app_frames: tuple[str, ...] = ()
    upstream: str | None = None
    http_status: int | None = None


class _Group:
    def __init__(self, kind: _Kind, first: LogRecord, example: str) -> None:
        self.kind = kind
        self.example = example
        self.first_seen = self.last_seen = first.ts
        self.occurrences = 0
        self.lines = 0
        self.trace_ids: dict[str, None] = {}
        self._unechoed: deque[tuple[datetime, str]] = deque()

    def add(self, record: LogRecord) -> None:
        """Count a line, and a failure unless the line repeats one that was already counted."""
        self.lines += 1
        self.last_seen = record.ts
        if self._is_echo(record):
            return
        self.occurrences += 1
        if record.trace_id:
            self._unechoed.append((record.ts, record.message))
            if len(self.trace_ids) < MAX_SIGNATURE_TRACES:
                self.trace_ids[record.trace_id] = None

    def _is_echo(self, record: LogRecord) -> bool:
        while self._unechoed and record.ts - self._unechoed[0][0] > ECHO_DELAY:
            self._unechoed.popleft()
        if record.trace_id or not self.kind.exception_type or not self._unechoed:
            return False
        if self._unechoed[0][1] == record.message:
            return False  # the same message twice is two failures
        self._unechoed.popleft()
        return True

    def signature(self) -> ErrorSignature:
        return ErrorSignature(
            level=self.kind.level,
            exception_type=self.kind.exception_type,
            example=self.example,
            app_frames=list(self.kind.app_frames),
            upstream=self.kind.upstream,
            http_status=self.kind.http_status,
            occurrences=self.occurrences,
            lines=self.lines,
            first_seen=self.first_seen,
            last_seen=self.last_seen,
            trace_ids=list(self.trace_ids),
        )


def group_errors(records: Iterable[LogRecord]) -> list[ErrorSignature]:
    """The groups from `MIN_SIGNATURE_LEVEL` up: errors before warnings, then the most frequent first."""
    groups: dict[Hashable, _Group] = {}
    # The order of the backend must not matter, not even for lines with the same time.
    relevant = (record for record in records if record.level in _WORST_FIRST)
    for record in sorted(relevant, key=stable_order):
        traceback = parse_traceback(exception_text(record))
        kind = _exception_kind(record, traceback) if traceback else _message_kind(record)
        if kind.key not in groups:
            groups[kind.key] = _Group(
                kind, record, short_line(traceback.line if traceback else record.message, MAX_EXAMPLE_CHARS)
            )
        groups[kind.key].add(record)
    signatures = [group.signature() for group in groups.values()]
    # The sort is stable, so ties stay in order of appearance.
    return sorted(signatures, key=lambda s: (_WORST_FIRST.index(s.level), -s.occurrences))


def error_report(
    records: Iterable[LogRecord], lines_by_level: Mapping[LogLevel, int]
) -> tuple[ErrorReport, bool]:
    """The report on `records` of one service, and whether groups were left out of it."""
    signatures = group_errors(records)
    counts: dict[LogLevel, int] = defaultdict(int, lines_by_level)
    report = ErrorReport(
        signatures=signatures[:MAX_SIGNATURES],
        lines_by_level={level: counts[level] for level in LogLevel},
    )
    return report, len(signatures) > MAX_SIGNATURES


def kind_of(record: LogRecord) -> Hashable:
    """What a line has in common with the other lines about the same cause."""
    traceback = parse_traceback(exception_text(record))
    return (_exception_kind(record, traceback) if traceback else _message_kind(record)).key


def stable_order(record: LogRecord) -> tuple[datetime, str, str, str, str]:
    """By time, and always the same for lines with the same time, whatever the order of the backend."""
    names = (_ERROR_ATTRIBUTE, _UPSTREAM_ATTRIBUTE, _STATUS_ATTRIBUTE)
    details = "|".join(str(record.attributes.get(name)) for name in names)
    return record.ts, record.trace_id or "", record.message, details, exception_text(record)


def _exception_kind(record: LogRecord, traceback: Traceback) -> _Kind:
    # The same exception raised at one place is one cause, whatever values its text holds. The address
    # of a failed connection is the exception: one client function calls several services.
    place = traceback.app_frames[0] if traceback.app_frames else normalise(traceback.line)
    key = (record.level, traceback.type, place, *sorted(set(_CONNECT_RE.findall(traceback.line))))
    return _Kind(key, record.level, traceback.type, traceback.app_frames)


def _message_kind(record: LogRecord) -> _Kind:
    error = _text(record, _ERROR_ATTRIBUTE)
    upstream = _text(record, _UPSTREAM_ATTRIBUTE)
    raw_status = str(record.attributes.get(_STATUS_ATTRIBUTE, ""))
    status = int(raw_status) if _STATUS_RE.fullmatch(raw_status) else None
    key = (record.level, normalise(record.message), upstream, error, status)
    return _Kind(key, record.level, error, upstream=upstream, http_status=status)


def _text(record: LogRecord, name: str) -> str | None:
    value = record.attributes.get(name)
    return short_line(value, _MAX_NAME_CHARS) if isinstance(value, str) and value else None
