"""What is kept of every call. The caller chooses the raw input, so its size and content are bounded here."""

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Final, Protocol, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from copilot.core.logging import scrub_text
from copilot.engine.mcp_server.contracts.identity import Caller
from copilot.engine.mcp_server.contracts.policy import CheckedCall, DecisionCode

MAX_TOOL_CHARS: Final = 64
PRINTABLE_PATTERN: Final = r"^[ -~]*$"
EVIDENCE_ID_PATTERN: Final = r"^ev_[0-9a-f]{16}$"
_SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"


class CallOutcome(StrEnum):
    """What became of an allowed call."""

    OK = "ok"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


class RejectedInput(BaseModel):
    """Stands in for arguments that failed validation: enough to recognise a repeat, nothing to exploit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    size: int = Field(ge=0)
    sha256: str = Field(pattern=_SHA256_PATTERN)


class ToolCallRecord(BaseModel):
    """One attempted call, written before the tool runs.

    An allowed call without an outcome may not have run: the server can stop, or give up on a slow insert,
    between the two writes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    called_at: AwareDatetime
    caller: Caller
    tool: str = Field(max_length=MAX_TOOL_CHARS, pattern=PRINTABLE_PATTERN)
    decision: DecisionCode
    arguments: dict[str, Any] | None = None  # the normalised JSON arguments, whose shape depends on the tool
    rejected: RejectedInput | None = None

    @model_validator(mode="after")
    def _check_input(self) -> Self:
        if (self.arguments is None) == (self.rejected is None):
            raise ValueError("a record has either arguments or a rejected input")
        return self

    @classmethod
    def of(cls, caller: Caller, tool: str, raw_arguments: object, checked: CheckedCall) -> Self:
        """Record a checked call. Works for any input, so a hostile call can't avoid leaving a record."""
        arguments = checked.arguments
        return cls(
            id=uuid4(),
            called_at=datetime.now(UTC),
            caller=caller,
            tool=checked.tool.value if checked.tool else _printable(tool),
            decision=checked.code,
            arguments=_scrub(arguments.model_dump(mode="json", exclude_none=True)) if arguments else None,
            rejected=None if arguments else _fingerprint(raw_arguments),
        )


class CallResult(BaseModel):
    """The end of an allowed call. The answer itself is not stored, only what identifies it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: CallOutcome
    duration_ms: int = Field(ge=0)
    chars: int = Field(default=0, ge=0)
    truncated: bool = False
    sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    evidence_id: str | None = Field(default=None, pattern=EVIDENCE_ID_PATTERN)


class AuditError(Exception):
    """The audit record could not be written."""


class AuditLog(Protocol):
    """Where calls are recorded.

    An `allowed` call without an outcome doesn't prove the tool ran: a late commit or a cancel during
    `record` leaves one.
    """

    async def record(self, call: ToolCallRecord) -> None:
        """Store the call before it runs; raise `AuditError` if that fails or is slow, so it is refused."""
        ...

    async def finish(self, call_id: UUID, result: CallResult) -> None:
        """Add the outcome; raise `AuditError` on failure, which is logged while the answer still goes out."""
        ...


def evidence_id(tool: str, arguments: dict[str, Any], answer: str) -> str:
    """A stable id for one answer: the same call with the same result gets the same id on every replay.

    `arguments` are `ToolCallRecord.arguments`, so that the id can be recomputed from what is stored. A run
    that repeats a call gets the same id twice.

    It is unique together with the run. Log text can contain a forged id, so a citation counts only when the
    id is in that run's own audit records.
    """
    key = json.dumps([tool, arguments, answer], sort_keys=True, separators=(",", ":"))
    return f"ev_{hashlib.sha256(key.encode()).hexdigest()[:16]}"


def _printable(name: str) -> str:
    # ASCII escapes for everything unusual: the database refuses NUL, and a terminal obeys control characters.
    return name[:MAX_TOOL_CHARS].encode("unicode_escape").decode("ascii")[:MAX_TOOL_CHARS]


def _fingerprint(raw: object) -> RejectedInput:
    try:
        text = repr(raw)
    except (ValueError, RecursionError) as exc:  # a huge integer or very deep nesting
        text = f"<{type(raw).__name__}: {type(exc).__name__}>"
    data = text.encode("utf-8", "backslashreplace")
    return RejectedInput(size=len(data), sha256=hashlib.sha256(data).hexdigest())


def _scrub(arguments: dict[str, Any]) -> dict[str, Any]:
    return {key: scrub_text(value) if isinstance(value, str) else value for key, value in arguments.items()}
