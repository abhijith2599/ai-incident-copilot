"""The tables of the workflow: incidents, jobs, events, actions, api tokens and the executor's heartbeat.

Who may write what comes with revision 0006.

Revision ID: 0005
Revises: 0004
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SHA256 = "~ '^[0-9a-f]{64}$'"
_PERSON = "~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$'"
_LABEL = "~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$'"

# Written out rather than built from the code: a migration must not change when an enum does.
_CHECKS = {
    "incidents": {
        "service": "service ~ '^[a-z][a-z0-9-]{0,40}$'",
        "status": "status IN ('open', 'resolved', 'not_confirmed')",
        "closed": "(status = 'open') = (closed_at IS NULL)",
        "last_event": "last_event >= 0",
    },
    "incident_alerts": {
        "fingerprint": "fingerprint ~ '^[0-9a-f]{16}$'",
        "name": f"name {_LABEL}",
        "symptom": f"symptom {_LABEL}",
        "severity": f"severity {_LABEL}",
        "ends_after_start": "ends_at >= starts_at",
    },
    "run_jobs": {
        "trigger": "trigger IN ('alert', 'request')",
        "requested_by": f"requested_by {_PERSON}",
        "requested_by_fits_trigger": "(trigger = 'request') = (requested_by IS NOT NULL)",
        "status": "status IN ('waiting', 'running', 'done', 'failed', 'cancelled', 'skipped')",
        "expires_after_start": "expires_at > not_before",
        "attempts": "attempts BETWEEN 0 AND 2",
        "attempts_fit_status": (
            "CASE WHEN status = 'waiting' THEN attempts = 0 "
            "WHEN status IN ('cancelled', 'skipped') THEN true ELSE attempts > 0 END"
        ),
        "run_with_first_attempt": "(attempts = 0) = (run_id IS NULL)",
        "lease_while_running": "(status = 'running') = (lease_until IS NOT NULL)",
        "lease_complete": "(lease_owner IS NULL) = (lease_until IS NULL)",
        "lease_owner": "char_length(lease_owner) BETWEEN 1 AND 64",
        "finished": "(status IN ('waiting', 'running')) = (finished_at IS NULL)",
        "end_code": "end_code ~ '^[a-z][a-z0-9_.]{0,63}$'",
        "end_code_fits_status": "(status IN ('failed', 'skipped')) = (end_code IS NOT NULL)",
    },
    "incident_events": {
        "number": "number > 0",
        "kind": (
            "kind IN ('incident_opened', 'alert_joined', 'alert_ended', 'run_queued', 'run_started', "
            "'cancel_requested', 'run_ended', 'actions_proposed', 'action_decided', 'action_started', "
            "'action_ended', 'recovery_checked', 'incident_closed')"
        ),
        "data": "jsonb_typeof(data) = 'object'",
        "kind_fits_data": "(data ->> 'kind') IS NOT DISTINCT FROM kind",
    },
    "action_proposals": {
        "position": "position > 0",
        "body": "jsonb_typeof(body) = 'object'",
        "action_type": (
            "coalesce(body -> 'action' ->> 'type' IN ('rollback_service', 'restore_setting', "
            "'reset_connection', 'restart_service', 'no_action'), false)"
        ),
        "sha256": f"sha256 {_SHA256}",
        "expires_later": "expires_at > created_at",
        "expires_soon": "expires_at <= created_at + interval '15 minutes'",
    },
    "action_decisions": {"decided_by": f"decided_by {_PERSON}"},
    "action_executions": {
        "approved": "approved",
        "outcome": (
            "outcome IN ('succeeded', 'failed', 'refused_stale', 'refused_recovered', "
            "'refused_impossible', 'unknown')"
        ),
        "finished": "(outcome IS NULL) = (finished_at IS NULL)",
        "image_id": "image_id ~ '^sha256:[0-9a-f]{64}$'",
        "image_only_after_an_end": "image_id IS NULL OR outcome IS NOT NULL",
    },
    "api_tokens": {
        "sha256": f"sha256 {_SHA256}",
        "name": f"name {_PERSON}",
        "role": "role IN ('viewer', 'responder')",
        "expires_later": "expires_at > created_at",
    },
    "executor_heartbeat": {"one_row": "id = 1"},
}

# search_path is pinned so a session cannot substitute its own operators for the comparisons.
_FUNCTIONS = {
    "refuse_change": """
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END
""",
    # The login that closes an incident may write only the status, so the time comes from here.
    "incidents_guard_update": """
BEGIN
    IF NEW.last_event - OLD.last_event NOT IN (0, 1) THEN
        RAISE EXCEPTION 'the number of the last event grows by one';
    END IF;
    IF NEW.status <> OLD.status THEN
        IF OLD.status <> 'open' THEN
            RAISE EXCEPTION 'a closed incident stays closed';
        END IF;
        NEW.closed_at := clock_timestamp();
    END IF;
    RETURN NEW;
END
""",
    "incident_events_guard_insert": """
BEGIN
    IF NOT EXISTS (
        SELECT FROM public.incidents WHERE id = NEW.incident_id AND last_event = NEW.number
    ) THEN
        RAISE EXCEPTION 'an event has the number that its incident has just counted';
    END IF;
    RETURN NEW;
END
""",
    "runs_guard_update": """
BEGIN
    IF OLD.status <> 'running' THEN
        RAISE EXCEPTION 'an ended run stays ended';
    END IF;
    RETURN NEW;
END
""",
    "run_jobs_guard_update": """
BEGIN
    IF OLD.finished_at IS NOT NULL THEN
        RAISE EXCEPTION 'an ended job stays ended';
    END IF;
    RETURN NEW;
END
""",
    # Comparing whole rows minus the outcome keeps columns added later immutable without touching this.
    "action_executions_guard_update": """
DECLARE
    outcome_columns text[] := ARRAY['outcome', 'finished_at', 'image_id'];
BEGIN
    IF OLD.outcome IS NULL AND NEW.outcome IS NOT NULL
        AND to_jsonb(OLD) - outcome_columns = to_jsonb(NEW) - outcome_columns THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'action_executions is append-only';
END
""",
}
_APPEND_ONLY = ("incident_events", "action_proposals", "action_decisions")
_GUARDED = ("incidents", "run_jobs", "action_executions", "runs")
# In the order of their foreign keys.
_TABLES = (
    "incidents",
    "incident_alerts",
    "run_jobs",
    "incident_events",
    "action_proposals",
    "action_decisions",
    "action_executions",
    "api_tokens",
    "executor_heartbeat",
)


def _text(name: str, *, nullable: bool = False) -> sa.Column[str]:
    return sa.Column(name, sa.Text(), nullable=nullable)


def _uuid(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, sa.Uuid(), nullable=nullable)


def _time(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _written_at(name: str) -> sa.Column[object]:
    # Not `now()`: that is the start of the transaction, which may have waited for a lock since then.
    default = sa.text("clock_timestamp()")
    return sa.Column(name, sa.DateTime(timezone=True), server_default=default, nullable=False)


def _key(table: str, *columns: str) -> sa.PrimaryKeyConstraint:
    return sa.PrimaryKeyConstraint(*columns, name=op.f(f"pk_{table}"))


def _refers(table: str, columns: Sequence[str], target: str, target_columns: Sequence[str]) -> sa.Constraint:
    name = op.f(f"fk_{table}_{'_'.join(columns)}_{target}")
    return sa.ForeignKeyConstraint(columns, [f"{target}.{column}" for column in target_columns], name=name)


def _unique(table: str, *columns: str) -> sa.UniqueConstraint:
    return sa.UniqueConstraint(*columns, name=op.f(f"uq_{table}_{'_'.join(columns)}"))


def _create(table: str, *parts: sa.schema.SchemaItem) -> None:
    checks = (
        sa.CheckConstraint(sql, name=op.f(f"ck_{table}_{name}")) for name, sql in _CHECKS[table].items()
    )
    op.create_table(table, *parts, *checks)


def _one_where(name: str, table: str, column: str | sa.TextClause, condition: str) -> None:
    op.create_index(name, table, [column], unique=True, postgresql_where=sa.text(condition))


def _create_incidents() -> None:
    _create(
        "incidents",
        _uuid("id"),
        _text("service"),
        _text("status"),
        _written_at("opened_at"),
        _time("closed_at", nullable=True),
        sa.Column("last_event", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _key("incidents", "id"),
    )
    _one_where("ix_incidents_service_open", "incidents", "service", "status = 'open'")
    _create(
        "incident_alerts",
        _text("fingerprint"),
        _time("starts_at"),
        _uuid("incident_id"),
        _text("name"),
        _text("symptom"),
        _text("severity"),
        sa.Column("after_action", sa.Boolean(), nullable=False),
        _written_at("received_at"),
        _time("ends_at", nullable=True),
        _key("incident_alerts", "fingerprint", "starts_at"),
        _refers("incident_alerts", ["incident_id"], "incidents", ["id"]),
    )
    _create(
        "incident_events",
        _uuid("incident_id"),
        sa.Column("number", sa.Integer(), nullable=False),
        _uuid("run_id", nullable=True),
        _text("kind"),
        _written_at("created_at"),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        _key("incident_events", "incident_id", "number"),
        _refers("incident_events", ["incident_id"], "incidents", ["id"]),
    )


def _create_run_jobs() -> None:
    _create(
        "run_jobs",
        _uuid("id"),
        _uuid("incident_id"),
        _text("alert_fingerprint"),
        _time("alert_starts_at"),
        _text("trigger"),
        _text("requested_by", nullable=True),
        _written_at("created_at"),
        _time("not_before"),
        _time("expires_at"),
        sa.Column("status", sa.Text(), server_default=sa.text("'waiting'"), nullable=False),
        _time("cancel_requested_at", nullable=True),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _uuid("run_id", nullable=True),
        _text("lease_owner", nullable=True),
        _time("lease_until", nullable=True),
        _time("finished_at", nullable=True),
        _text("end_code", nullable=True),
        _key("run_jobs", "id"),
        _refers("run_jobs", ["incident_id"], "incidents", ["id"]),
        _refers(
            "run_jobs",
            ["alert_fingerprint", "alert_starts_at"],
            "incident_alerts",
            ["fingerprint", "starts_at"],
        ),
        _unique("run_jobs", "run_id"),
    )
    _one_where(
        "ix_run_jobs_incident_id_active", "run_jobs", "incident_id", "status IN ('waiting', 'running')"
    )


def _create_actions() -> None:
    _create(
        "action_proposals",
        _uuid("id"),
        _uuid("incident_id"),
        _uuid("run_id"),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("recommended", sa.Boolean(), nullable=False),
        sa.Column("body", postgresql.JSONB(), nullable=False),
        _text("sha256"),
        _time("as_of"),
        _written_at("created_at"),
        _time("expires_at"),
        _key("action_proposals", "id"),
        _refers("action_proposals", ["incident_id"], "incidents", ["id"]),
        _refers("action_proposals", ["run_id"], "runs", ["id"]),
        _unique("action_proposals", "run_id", "position"),
        _unique("action_proposals", "id", "run_id", "sha256"),
    )
    _one_where("ix_action_proposals_run_id_recommended", "action_proposals", "run_id", "recommended")
    _create(
        "action_decisions",
        _uuid("action_id"),
        _uuid("run_id"),
        sa.Column("approved", sa.Boolean(), nullable=False),
        _text("sha256"),
        _text("decided_by"),
        _written_at("decided_at"),
        _key("action_decisions", "action_id"),
        _refers(
            "action_decisions",
            ["action_id", "run_id", "sha256"],
            "action_proposals",
            ["id", "run_id", "sha256"],
        ),
        _unique("action_decisions", "action_id", "sha256", "approved"),
    )
    _one_where("ix_action_decisions_run_id_approved", "action_decisions", "run_id", "approved")
    _create(
        "action_executions",
        _uuid("action_id"),
        _text("sha256"),
        sa.Column("approved", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        _written_at("started_at"),
        _text("outcome", nullable=True),
        _time("finished_at", nullable=True),
        _text("image_id", nullable=True),
        _key("action_executions", "action_id"),
        _refers(
            "action_executions",
            ["action_id", "sha256", "approved"],
            "action_decisions",
            ["action_id", "sha256", "approved"],
        ),
    )
    # Every row of this index has the same value: one action at a time in the whole shop.
    _one_where(
        "ix_action_executions_one_at_a_time",
        "action_executions",
        sa.text("(outcome IS NULL)"),
        "outcome IS NULL",
    )


def _create_access() -> None:
    _create(
        "api_tokens",
        _text("sha256"),
        _text("name"),
        _text("role"),
        _written_at("created_at"),
        _time("expires_at"),
        _time("revoked_at", nullable=True),
        _key("api_tokens", "sha256"),
    )
    _one_where("ix_api_tokens_name_valid", "api_tokens", "name", "revoked_at IS NULL")
    _create(
        "executor_heartbeat",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        _time("last_seen"),
        _key("executor_heartbeat", "id"),
    )


def _add_trigger(table: str, event: str, function: str, level: str) -> None:
    name = f"{table}_{event.lower()}"
    op.execute(
        f"CREATE TRIGGER {name} BEFORE {event} ON {table} FOR EACH {level} EXECUTE FUNCTION {function}()"
    )
    # ALWAYS: a session in replica mode would otherwise skip the trigger.
    op.execute(f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER {name}")


def _add_triggers() -> None:
    for name, body in _FUNCTIONS.items():
        op.execute(
            f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog "
            f"AS $${body}$$"
        )
    for table in _APPEND_ONLY:
        for event in ("UPDATE", "DELETE", "TRUNCATE"):
            _add_trigger(table, event, "refuse_change", "STATEMENT")
    for table in _GUARDED:
        _add_trigger(table, "UPDATE", f"{table}_guard_update", "ROW")
    _add_trigger("incident_events", "INSERT", "incident_events_guard_insert", "ROW")
    for event in ("DELETE", "TRUNCATE"):
        _add_trigger("action_executions", event, "refuse_change", "STATEMENT")


def upgrade() -> None:
    """Create the tables in the order of their foreign keys, then the triggers."""
    _create_incidents()
    _create_run_jobs()
    _create_actions()
    _create_access()
    _add_triggers()


def downgrade() -> None:
    """Drop the tables (their indexes and triggers go with them) and the trigger functions."""
    op.execute("DROP TRIGGER runs_update ON runs")
    for table in reversed(_TABLES):
        op.drop_table(table)
    for name in _FUNCTIONS:
        op.execute(f"DROP FUNCTION {name}()")
