"""Aggregated evidence: error groups, the call graph and a deploy's change."""

from typing import Self

from pydantic import Field, model_validator

from copilot.engine.telemetry.limits import MAX_APP_FRAMES, MAX_EXAMPLE_CHARS, MAX_SIGNATURE_TRACES
from copilot.engine.telemetry.models import FrozenModel, LogLevel, LogRecord, UtcDatetime


class _Seen(FrozenModel):
    first_seen: UtcDatetime
    last_seen: UtcDatetime

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.last_seen < self.first_seen:
            raise ValueError("last_seen is before first_seen")
        return self


class ErrorSignature(_Seen):
    """Failures with one cause: the same exception from the same place, or the same kind of message.

    `occurrences` counts failures and `lines` the log lines about them: one failure is often logged twice.
    `example` is quoted as logged, because a number in it (a port, a key) can be the finding.
    """

    level: LogLevel
    exception_type: str | None = None
    example: str = Field(max_length=MAX_EXAMPLE_CHARS)
    app_frames: list[str] = Field(default_factory=list, max_length=MAX_APP_FRAMES)
    upstream: str | None = None
    http_status: int | None = None
    occurrences: int = Field(ge=1)
    lines: int = Field(ge=1)
    trace_ids: list[str] = Field(default_factory=list, max_length=MAX_SIGNATURE_TRACES)


class ErrorReport(FrozenModel):
    """The error groups of one service, worst first, and how many lines it wrote at each level."""

    signatures: list[ErrorSignature]
    lines_by_level: dict[LogLevel, int]


class LogExamples(FrozenModel):
    """Log lines that show every kind in a window: the first of each kind, worst level first, then repeats.

    `matched` and `kinds` count what was read, which is all of it unless the result is `truncated`.
    `lines_by_level` counts every line of the service, whatever was asked for.
    """

    lines: list[LogRecord]
    matched: int = Field(ge=0)
    kinds: int = Field(ge=0)
    lines_by_level: dict[LogLevel, int]


class ServiceEdge(_Seen):
    """Calls from one service to one address.

    `callee` is None when nothing at `target` reports spans (databases, caches). `caller_p95_ms` includes the
    network and `callee_p95_ms` does not, so a gap between them is time spent on the way.

    When not every trace was read, all these come from an even sample. `unsampled_errors` are failed calls
    found in the rest; `calls` is 0 when the sample has none. `first_seen` and `last_seen` cover both, and
    the first call may have been earlier and the last one later.
    """

    caller: str
    callee: str | None = None
    target: str | None = None
    calls: int = Field(ge=0)
    errors: int = Field(ge=0)
    unsampled_errors: int | None = Field(default=None, ge=1)
    caller_p95_ms: float | None = Field(default=None, ge=0)
    callee_p95_ms: float | None = Field(default=None, ge=0)


class CommitDiff(FrozenModel):
    """What a deploy changed for its service; `other_files` belong to other services and are only named."""

    diff: str
    other_files: list[str] = Field(default_factory=list)
