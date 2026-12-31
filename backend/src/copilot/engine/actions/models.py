"""The tables `action_proposals`, `action_decisions`, `action_executions` and `executor_heartbeat`.

The migration adds triggers: no row is changed or removed, apart from filling in the outcome of an execution
once. Two foreign keys carry the hash, so a decision or an execution with another one cannot be stored at
all. Whoever uses these tables must have imported `copilot.engine.agent.store.models`, which holds `runs`,
and `copilot.engine.incidents.models`.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from copilot.core.db import Base, one_of
from copilot.engine.actions.action import SHA256_PATTERN, ActionType
from copilot.engine.actions.shop import IMAGE_ID_PATTERN
from copilot.engine.actions.status import Outcome
from copilot.engine.actions.stores import PERSON_PATTERN

_PROPOSAL_CHECKS = {
    "position": "position > 0",
    "body": "jsonb_typeof(body) = 'object'",
    "action_type": "coalesce(" + one_of("body -> 'action' ->> 'type'", ActionType) + ", false)",
    "sha256": f"sha256 ~ '{SHA256_PATTERN}'",
    "expires_later": "expires_at > created_at",
    "expires_soon": "expires_at <= created_at + interval '15 minutes'",  # `PROPOSAL_LIFETIME`
}
_DECISION_CHECKS = {"decided_by": f"decided_by ~ '{PERSON_PATTERN}'"}
_EXECUTION_CHECKS = {
    "approved": "approved",
    "outcome": one_of("outcome", Outcome),
    "finished": "(outcome IS NULL) = (finished_at IS NULL)",
    "image_id": f"image_id ~ '{IMAGE_ID_PATTERN}'",
    "image_only_after_an_end": "image_id IS NULL OR outcome IS NOT NULL",
}


def _checks(conditions: dict[str, str]) -> tuple[CheckConstraint, ...]:
    return tuple(CheckConstraint(condition, name=name) for name, condition in conditions.items())


class ActionProposalRow(Base):
    """A `Proposal`. The fields that have no column are in `body`."""

    __tablename__ = "action_proposals"
    __table_args__ = (
        *_checks(_PROPOSAL_CHECKS),
        UniqueConstraint("run_id", "position"),
        UniqueConstraint("id", "run_id", "sha256"),  # for the foreign key of a decision
        Index(
            "ix_action_proposals_run_id_recommended",
            "run_id",
            unique=True,
            postgresql_where=text("recommended"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(ForeignKey("incidents.id"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id"))
    position: Mapped[int] = mapped_column(Integer)  # from 1, as `build_options` ordered them
    recommended: Mapped[bool] = mapped_column(Boolean)
    # Any: `action`, `later_releases`, `restored_value`, `health` and `scan` as JSON.
    body: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    sha256: Mapped[str] = mapped_column(Text)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ActionDecisionRow(Base):
    """A `Decision`."""

    __tablename__ = "action_decisions"
    __table_args__ = (
        *_checks(_DECISION_CHECKS),
        ForeignKeyConstraint(
            ["action_id", "run_id", "sha256"],
            ["action_proposals.id", "action_proposals.run_id", "action_proposals.sha256"],
        ),
        UniqueConstraint("action_id", "sha256", "approved"),  # for the foreign key of an execution
        Index(
            "ix_action_decisions_run_id_approved", "run_id", unique=True, postgresql_where=text("approved")
        ),
    )

    action_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID]
    approved: Mapped[bool] = mapped_column(Boolean)
    sha256: Mapped[str] = mapped_column(Text)
    decided_by: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )


class ActionExecutionRow(Base):
    """An `Execution`. Its primary key is the claim: there is at most one per action.

    `approved` is always true and part of the foreign key, so a rejected action cannot be stored here.
    """

    __tablename__ = "action_executions"
    __table_args__ = (
        *_checks(_EXECUTION_CHECKS),
        ForeignKeyConstraint(
            ["action_id", "sha256", "approved"],
            ["action_decisions.action_id", "action_decisions.sha256", "action_decisions.approved"],
        ),
        # Every row of this index has the same value: one action at a time in the whole shop.
        Index(
            "ix_action_executions_one_at_a_time",
            text("(outcome IS NULL)"),
            unique=True,
            postgresql_where=text("outcome IS NULL"),
        ),
    )

    action_id: Mapped[UUID] = mapped_column(primary_key=True)
    sha256: Mapped[str] = mapped_column(Text)
    approved: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    outcome: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    image_id: Mapped[str | None] = mapped_column(Text)


class ExecutorHeartbeatRow(Base):
    """The only row says when the executor was last there."""

    __tablename__ = "executor_heartbeat"
    __table_args__ = (CheckConstraint("id = 1", name="one_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
