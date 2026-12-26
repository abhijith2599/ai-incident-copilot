"""The audit table `tool_calls`, append-only apart from filling in an allowed call's outcome once.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Written out rather than built from the code: a migration must not change when an enum does.
_CHECKS = {
    "subject": "subject ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$'",
    "role": "role IN ('agent', 'external')",
    "scope": r"scope = 'live' OR scope ~ '^snapshot:inc-\d{8}T\d{6}Z-[0-9a-f]{6}$'",
    "jti": "jti ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$'",
    "tool": "char_length(tool) <= 64 AND tool ~ '^[ -~]*$'",
    "decision": (
        "decision IN ('allowed', 'tool_not_available', 'invalid_arguments', 'service_not_allowed', "
        "'window_too_long', 'rate_limited')"
    ),
    "rejected_size": "rejected_size >= 0",
    "rejected_sha256": "rejected_sha256 ~ '^[0-9a-f]{64}$'",
    "rejected_pair": "(rejected_size IS NULL) = (rejected_sha256 IS NULL)",
    "arguments_or_rejected": "num_nonnulls(arguments, rejected_size) = 1",
    "outcome": "outcome IN ('ok', 'unavailable', 'error')",
    "duration_ms": "duration_ms >= 0",
    "chars": "chars >= 0",
    "sha256": "sha256 ~ '^[0-9a-f]{64}$'",
    "evidence_id": "evidence_id ~ '^ev_[0-9a-f]{16}$'",
    "outcome_complete": "num_nulls(outcome, duration_ms, chars, truncated) IN (0, 4)",
    "outcome_only_if_allowed": "outcome IS NULL OR decision = 'allowed'",
    "no_result_without_outcome": "outcome IS NOT NULL OR num_nonnulls(sha256, evidence_id) = 0",
}

# Comparing whole rows minus the outcome keeps columns added later immutable without touching this.
# search_path is pinned so a session cannot substitute its own operators for the comparisons.
_GUARD_UPDATE = """
CREATE FUNCTION tool_calls_guard_update() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog AS $$
DECLARE
    outcome_columns text[] :=
        ARRAY['outcome', 'duration_ms', 'chars', 'truncated', 'sha256', 'evidence_id'];
BEGIN
    IF OLD.decision = 'allowed' AND OLD.outcome IS NULL AND NEW.outcome IS NOT NULL
        AND to_jsonb(OLD) - outcome_columns = to_jsonb(NEW) - outcome_columns THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'tool_calls is append-only';
END
$$
"""
_REFUSE_REMOVAL = """
CREATE FUNCTION tool_calls_refuse_removal() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'tool_calls is append-only';
END
$$
"""
_TRIGGERS = {
    "tool_calls_update": "BEFORE UPDATE ON tool_calls FOR EACH ROW "
    "EXECUTE FUNCTION tool_calls_guard_update()",
    "tool_calls_delete": "BEFORE DELETE ON tool_calls FOR EACH STATEMENT "
    "EXECUTE FUNCTION tool_calls_refuse_removal()",
    "tool_calls_truncate": "BEFORE TRUNCATE ON tool_calls FOR EACH STATEMENT "
    "EXECUTE FUNCTION tool_calls_refuse_removal()",
}


def _columns() -> list[sa.Column[object]]:
    required = ("subject", "role", "scope", "jti")
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("called_at", sa.DateTime(timezone=True), nullable=False),
        *(sa.Column(name, sa.Text(), nullable=False) for name in required),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("arguments", postgresql.JSONB(), nullable=True),
        sa.Column("rejected_size", sa.BigInteger(), nullable=True),
        sa.Column("rejected_sha256", sa.Text(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column("chars", sa.BigInteger(), nullable=True),
        sa.Column("truncated", sa.Boolean(), nullable=True),
        sa.Column("sha256", sa.Text(), nullable=True),
        sa.Column("evidence_id", sa.Text(), nullable=True),
    ]


def upgrade() -> None:
    """Create the table, its indexes and the triggers."""
    op.create_table(
        "tool_calls",
        *_columns(),
        *(sa.CheckConstraint(sql, name=op.f(f"ck_tool_calls_{name}")) for name, sql in _CHECKS.items()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_calls")),
    )
    op.create_index(
        "ix_tool_calls_run_id_evidence_id",
        "tool_calls",
        ["run_id", "evidence_id"],
        postgresql_where=sa.text("evidence_id IS NOT NULL"),
    )
    op.create_index("ix_tool_calls_called_at", "tool_calls", ["called_at"])
    op.execute(_GUARD_UPDATE)
    op.execute(_REFUSE_REMOVAL)
    for name, definition in _TRIGGERS.items():
        op.execute(f"CREATE TRIGGER {name} {definition}")
        # ALWAYS: a session in replica mode would otherwise skip the trigger.
        op.execute(f"ALTER TABLE tool_calls ENABLE ALWAYS TRIGGER {name}")


def downgrade() -> None:
    """Drop the table (its indexes and triggers go with it) and the trigger functions."""
    op.drop_table("tool_calls")
    op.execute("DROP FUNCTION tool_calls_guard_update()")
    op.execute("DROP FUNCTION tool_calls_refuse_removal()")
