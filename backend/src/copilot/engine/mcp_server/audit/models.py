"""The `tool_calls` table. P3 extends it; the trigger that makes rows append-only is in the migration."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from copilot.core.db import Base
from copilot.engine.mcp_server.contracts import (
    EVIDENCE_ID_PATTERN,
    LIVE_SCOPE,
    MAX_TOOL_CHARS,
    SNAPSHOT_PREFIX,
    CallOutcome,
    DecisionCode,
    Role,
)
from copilot.engine.telemetry.limits import INCIDENT_ID_PATTERN

# The pattern of contracts.Subject, used for the token subject and id.
_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_PRINTABLE_PATTERN = r"^[ -~]*$"
_SCOPE_PATTERN = f"^{SNAPSHOT_PREFIX}{INCIDENT_ID_PATTERN.removeprefix('^')}"


def _one_of(column: str, values: Iterable[str]) -> str:
    return f"{column} IN ({', '.join(f"'{value}'" for value in values)})"


_CHECKS = {
    "subject": f"subject ~ '{_NAME_PATTERN}'",
    "role": _one_of("role", Role),
    "scope": f"scope = '{LIVE_SCOPE}' OR scope ~ '{_SCOPE_PATTERN}'",
    "jti": f"jti ~ '{_NAME_PATTERN}'",
    "tool": f"char_length(tool) <= {MAX_TOOL_CHARS} AND tool ~ '{_PRINTABLE_PATTERN}'",
    "decision": _one_of("decision", DecisionCode),
    "rejected_size": "rejected_size >= 0",
    "rejected_sha256": f"rejected_sha256 ~ '{_SHA256_PATTERN}'",
    "rejected_pair": "(rejected_size IS NULL) = (rejected_sha256 IS NULL)",
    "arguments_or_rejected": "num_nonnulls(arguments, rejected_size) = 1",
    "outcome": _one_of("outcome", CallOutcome),
    "duration_ms": "duration_ms >= 0",
    "chars": "chars >= 0",
    "sha256": f"sha256 ~ '{_SHA256_PATTERN}'",
    "evidence_id": f"evidence_id ~ '{EVIDENCE_ID_PATTERN}'",
    "outcome_complete": "num_nulls(outcome, duration_ms, chars, truncated) IN (0, 4)",
    "outcome_only_if_allowed": f"outcome IS NULL OR decision = '{DecisionCode.ALLOWED}'",
    "no_result_without_outcome": "outcome IS NOT NULL OR num_nonnulls(sha256, evidence_id) = 0",
}


class ToolCall(Base):
    """One attempted tool call and, once it has run, its outcome."""

    __tablename__ = "tool_calls"
    __table_args__ = (
        *(CheckConstraint(condition, name=name) for name, condition in _CHECKS.items()),
        # "This run's evidence ids". Not unique: repeating a call in a run yields the same id.
        Index(
            "ix_tool_calls_run_id_evidence_id",
            "run_id",
            "evidence_id",
            postgresql_where=text("evidence_id IS NOT NULL"),
        ),
        Index("ix_tool_calls_called_at", "called_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    called_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    subject: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text)
    jti: Mapped[str] = mapped_column(Text)
    run_id: Mapped[UUID | None]
    tool: Mapped[str] = mapped_column(Text)
    decision: Mapped[str] = mapped_column(Text)
    # Any: the JSON arguments, whose shape depends on the tool. A None is SQL NULL, not JSON null.
    arguments: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    rejected_size: Mapped[int | None] = mapped_column(BigInteger)
    rejected_sha256: Mapped[str | None] = mapped_column(Text)
    outcome: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    chars: Mapped[int | None] = mapped_column(BigInteger)
    truncated: Mapped[bool | None]
    sha256: Mapped[str | None] = mapped_column(Text)
    evidence_id: Mapped[str | None] = mapped_column(Text)
