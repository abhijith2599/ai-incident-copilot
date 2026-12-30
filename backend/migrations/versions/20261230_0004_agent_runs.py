"""The tables of the agent: runs, their evidence and model calls, and the model quota.

`tool_calls` gets no foreign key to `runs`: other clients of the tool server may send any run id.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Written out rather than built from the code: a migration must not change when an enum does.
_CHECKS = {
    "runs": {
        "status": (
            "status IN ('running', 'diagnosed', 'not_enough_evidence', 'not_diagnosed', 'deferred', 'failed')"
        ),
        "scope": r"scope = 'live' OR scope ~ '^snapshot:inc-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$'",
        "alert": "jsonb_typeof(alert) = 'object'",
        "models": "jsonb_typeof(models) = 'array' AND jsonb_array_length(models) > 0",
        "report": "jsonb_typeof(report) = 'object'",
        "finished": "(status = 'running') = (finished_at IS NULL)",
        "report_fits_status": (
            "(status IN ('diagnosed', 'not_enough_evidence', 'not_diagnosed')) = (report IS NOT NULL)"
        ),
        "stop_code": "stop_code ~ '^[a-z][a-z0-9_.]{0,63}$'",
        "stop_code_fits_status": "(status IN ('deferred', 'failed')) = (stop_code IS NOT NULL)",
        "retry_at_only_if_deferred": "retry_at IS NULL OR status = 'deferred'",
    },
    "evidence": {
        "evidence_id": "evidence_id ~ '^ev_[0-9a-f]{16}$'",
        "position": "position > 0",
        "tool": "char_length(tool) <= 64 AND tool ~ '^[ -~]*$'",
        "arguments": "jsonb_typeof(arguments) = 'object'",
        "status": "status IN ('ok', 'unavailable')",
    },
    "llm_calls": {
        "node": "node ~ '^[a-z][a-z0-9_]{0,31}$'",
        "seq": "seq > 0",
        "request": "json_typeof(request) = 'object'",
        "request_sha256": "request_sha256 ~ '^[0-9a-f]{64}$'",
        "response": "json_typeof(response) = 'object'",
        "response_sha256": "response_sha256 ~ '^[0-9a-f]{64}$'",
        "model_settings": "jsonb_typeof(model_settings) = 'object'",
    },
    "quota_reservations": {
        "account": "account ~ '^[a-z][a-z0-9-]{0,31}$'",
        "provider": "provider IN ('gemini', 'groq', 'nim', 'openrouter')",
        "model_id": "char_length(model_id) BETWEEN 1 AND 200",
        "kind": "kind IN ('call', 'minute_block', 'day_block')",
        "tokens_only_for_calls": "(kind = 'call') = (reserved_tokens IS NOT NULL)",
        "until_only_for_blocks": "(kind = 'call') = (blocked_until IS NULL)",
        "reserved_tokens": "reserved_tokens > 0",
        "settled_tokens": "settled_tokens >= 0",
        "settled_complete": "(settled_tokens IS NULL) = (settled_at IS NULL)",
        "settled_only_for_calls": "settled_at IS NULL OR kind = 'call'",
    },
}


def _text(name: str) -> sa.Column[str]:
    return sa.Column(name, sa.Text(), nullable=False)


def _jsonb(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, postgresql.JSONB(), nullable=nullable)


def _created_at() -> sa.Column[object]:
    # Not `now()`: that is the start of the transaction, which may have waited for a lock since then.
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("clock_timestamp()"),
        nullable=False,
    )


def _create(table: str, *parts: sa.schema.SchemaItem) -> None:
    checks = (
        sa.CheckConstraint(sql, name=op.f(f"ck_{table}_{name}")) for name, sql in _CHECKS[table].items()
    )
    op.create_table(table, *parts, *checks)


def _create_runs() -> None:
    _create(
        "runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        _created_at(),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        _text("status"),
        sa.Column("stop_code", sa.Text(), nullable=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        _text("scope"),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pinned", sa.Boolean(), nullable=False),
        _jsonb("alert"),
        _jsonb("models"),
        _jsonb("report", nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_runs")),
    )


def _create_evidence() -> None:
    _create(
        "evidence",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        _text("evidence_id"),
        sa.Column("position", sa.Integer(), nullable=False),
        _text("tool"),
        _jsonb("arguments"),
        sa.Column("asked_by_model", sa.Boolean(), nullable=False),
        _text("status"),
        _text("answer"),
        sa.PrimaryKeyConstraint("run_id", "evidence_id", name=op.f("pk_evidence")),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_evidence_run_id_runs")),
        sa.UniqueConstraint("run_id", "position", name=op.f("uq_evidence_run_id_position")),
    )


def _create_llm_calls() -> None:
    _create(
        "llm_calls",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        _text("node"),
        sa.Column("seq", sa.Integer(), nullable=False),
        _created_at(),
        # JSON, not JSONB: a model can answer with a NUL or half a surrogate pair, and JSONB refuses both.
        sa.Column("request", postgresql.JSON(), nullable=False),
        _text("request_sha256"),
        sa.Column("response", postgresql.JSON(), nullable=False),
        _text("response_sha256"),
        _jsonb("model_settings"),
        sa.PrimaryKeyConstraint("run_id", "seq", name=op.f("pk_llm_calls")),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_llm_calls_run_id_runs")),
    )


def _create_quota_reservations() -> None:
    _create(
        "quota_reservations",
        sa.Column("id", sa.Uuid(), nullable=False),
        _text("account"),
        _text("provider"),
        _text("model_id"),
        _text("kind"),
        _created_at(),
        sa.Column("reserved_tokens", sa.BigInteger(), nullable=True),
        sa.Column("settled_tokens", sa.BigInteger(), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_quota_reservations")),
    )
    op.create_index(
        "ix_quota_reservations_account_provider_model_id_created_at",
        "quota_reservations",
        ["account", "provider", "model_id", "created_at"],
    )


def upgrade() -> None:
    """Create the tables, `runs` first because two others refer to it."""
    _create_runs()
    _create_evidence()
    _create_llm_calls()
    _create_quota_reservations()


def downgrade() -> None:
    """Drop the tables."""
    for table in ("quota_reservations", "llm_calls", "evidence", "runs"):
        op.drop_table(table)
