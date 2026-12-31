"""The tables `incidents`, `incident_alerts`, `run_jobs` and `incident_events`.

The migration adds triggers: what has ended stays ended, events are never changed or removed, and the number
of an event is `incidents.last_event`, which grows by one. So count first, then insert the event.
Use `insert(Row).values(...)` and not `session.add`: a login may not write the columns that the database fills
in.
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
    ScalarSelect,
    Text,
    UniqueConstraint,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import InstrumentedAttribute, Mapped, mapped_column

from copilot.core.db import Base, one_of
from copilot.engine.actions import PERSON_PATTERN
from copilot.engine.incidents.events import EventKind
from copilot.engine.incidents.incident import FINGERPRINT_PATTERN, IncidentStatus
from copilot.engine.incidents.jobs import ACTIVE, END_CODE_PATTERN, MAX_ATTEMPTS, JobStatus, JobTrigger
from copilot.engine.telemetry.limits import SERVICE_NAME_PATTERN

_LABEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$"  # of `AlertFacts`
_ACTIVE = one_of("status", (status for status in JobStatus if status in ACTIVE))

_INCIDENT_CHECKS = {
    "service": f"service ~ '{SERVICE_NAME_PATTERN}'",
    "status": one_of("status", IncidentStatus),
    "closed": f"(status = '{IncidentStatus.OPEN}') = (closed_at IS NULL)",
    "last_event": "last_event >= 0",
}
_ALERT_CHECKS = {
    "fingerprint": f"fingerprint ~ '{FINGERPRINT_PATTERN}'",
    "name": f"name ~ '{_LABEL_PATTERN}'",
    "symptom": f"symptom ~ '{_LABEL_PATTERN}'",
    "severity": f"severity ~ '{_LABEL_PATTERN}'",
    "ends_after_start": "ends_at >= starts_at",
}
_JOB_CHECKS = {
    "trigger": one_of("trigger", JobTrigger),
    "requested_by": f"requested_by ~ '{PERSON_PATTERN}'",
    "requested_by_fits_trigger": f"(trigger = '{JobTrigger.REQUEST}') = (requested_by IS NOT NULL)",
    "status": one_of("status", JobStatus),
    "expires_after_start": "expires_at > not_before",
    "attempts": f"attempts BETWEEN 0 AND {MAX_ATTEMPTS}",
    "attempts_fit_status": (
        f"CASE WHEN status = '{JobStatus.WAITING}' THEN attempts = 0 "
        f"WHEN status IN ('{JobStatus.CANCELLED}', '{JobStatus.SKIPPED}') THEN true ELSE attempts > 0 END"
    ),
    "run_with_first_attempt": "(attempts = 0) = (run_id IS NULL)",
    "lease_while_running": f"(status = '{JobStatus.RUNNING}') = (lease_until IS NOT NULL)",
    "lease_complete": "(lease_owner IS NULL) = (lease_until IS NULL)",
    "lease_owner": "char_length(lease_owner) BETWEEN 1 AND 64",
    "finished": f"({_ACTIVE}) = (finished_at IS NULL)",
    "end_code": f"end_code ~ '{END_CODE_PATTERN}'",
    "end_code_fits_status": f"(status IN ('{JobStatus.FAILED}', '{JobStatus.SKIPPED}')) "
    "= (end_code IS NOT NULL)",
}
_EVENT_CHECKS = {
    "number": "number > 0",
    "kind": one_of("kind", EventKind),
    "data": "jsonb_typeof(data) = 'object'",
    "kind_fits_data": "(data ->> 'kind') IS NOT DISTINCT FROM kind",
}


def _checks(conditions: dict[str, str]) -> tuple[CheckConstraint, ...]:
    return tuple(CheckConstraint(condition, name=name) for name, condition in conditions.items())


class IncidentRow(Base):
    """An `Incident`. A login may change only `status` and `last_event`; a trigger sets `closed_at`."""

    __tablename__ = "incidents"
    __table_args__ = (
        *_checks(_INCIDENT_CHECKS),
        Index(
            "ix_incidents_service_open",
            "service",
            unique=True,
            postgresql_where=text(f"status = '{IncidentStatus.OPEN}'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    service: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_event: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class IncidentAlertRow(Base):
    """An `AlertNotice`, once."""

    __tablename__ = "incident_alerts"
    __table_args__ = _checks(_ALERT_CHECKS)

    fingerprint: Mapped[str] = mapped_column(Text, primary_key=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(ForeignKey("incidents.id"))
    name: Mapped[str] = mapped_column(Text)
    symptom: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(Text)
    after_action: Mapped[bool] = mapped_column(Boolean)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunJobRow(Base):
    """A job of the queue. `run_id` is no foreign key: the run is stored only when the agent begins."""

    __tablename__ = "run_jobs"
    __table_args__ = (
        *_checks(_JOB_CHECKS),
        ForeignKeyConstraint(
            ["alert_fingerprint", "alert_starts_at"],
            ["incident_alerts.fingerprint", "incident_alerts.starts_at"],
        ),
        UniqueConstraint("run_id"),
        Index(
            "ix_run_jobs_incident_id_active", "incident_id", unique=True, postgresql_where=text(f"{_ACTIVE}")
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    incident_id: Mapped[UUID] = mapped_column(ForeignKey("incidents.id"))
    alert_fingerprint: Mapped[str] = mapped_column(Text)
    alert_starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trigger: Mapped[str] = mapped_column(Text)
    requested_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, server_default=text(f"'{JobStatus.WAITING}'"))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    run_id: Mapped[UUID | None]  # of the last attempt
    lease_owner: Mapped[str | None] = mapped_column(Text)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_code: Mapped[str | None] = mapped_column(Text)


def newest_run_id(incident_id: UUID | InstrumentedAttribute[UUID]) -> ScalarSelect[UUID | None]:
    """The run whose options are valid: the one of the newest job that has a run and was not skipped.

    It is a part of a larger statement, for an id or for a column such as `ActionProposalRow.incident_id`.
    """
    return (
        select(RunJobRow.run_id)
        .where(
            RunJobRow.incident_id == incident_id,
            RunJobRow.run_id.is_not(None),
            RunJobRow.status != JobStatus.SKIPPED.value,
        )
        .order_by(RunJobRow.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )


class IncidentEventRow(Base):
    """An `Event`. `run_id` is no foreign key, for the same reason as in `RunJobRow`."""

    __tablename__ = "incident_events"
    __table_args__ = _checks(_EVENT_CHECKS)

    incident_id: Mapped[UUID] = mapped_column(ForeignKey("incidents.id"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[UUID | None]
    kind: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    # Any: `EventData` as JSON, its kind included.
    data: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
