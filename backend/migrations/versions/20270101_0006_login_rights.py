"""What the login of each process may do. Every table that a later migration adds needs its own grants.

The logins are created here without a password, so nobody can use them before
`scripts/setup_database_logins.py` was run. They belong to the whole server and not to this database, so
they may exist already, and removing this revision leaves them.

Revision ID: 0006
Revises: 0005
Create Date: 2027-01-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Everybody who appends events also counts them; closing an incident is a change of its status.
# No login chooses a time that the database fills in, such as `created_at` or `decided_at`.
_NEW_EVENT = "SELECT, INSERT (incident_id, number, run_id, kind, data)"
_EVENTS = {
    "incidents": "SELECT, UPDATE (status, last_event)",
    "incident_events": _NEW_EVENT,
}
_RIGHTS = {
    "copilot_api": {
        "incidents": "SELECT, INSERT (id, service, status), UPDATE (status, last_event)",
        "incident_events": _NEW_EVENT,
        "incident_alerts": (
            "SELECT, INSERT (fingerprint, starts_at, incident_id, name, symptom, severity, after_action, "
            "ends_at), UPDATE (ends_at)"
        ),
        "run_jobs": (
            "SELECT, INSERT (id, incident_id, alert_fingerprint, alert_starts_at, trigger, requested_by, "
            "not_before, expires_at), UPDATE (cancel_requested_at)"
        ),
        "action_decisions": "SELECT, INSERT (action_id, run_id, approved, sha256, decided_by)",
        "action_proposals": "SELECT",
        "action_executions": "SELECT",
        "executor_heartbeat": "SELECT",
        "api_tokens": "SELECT",
        "runs": "SELECT",
        "evidence": "SELECT",
    },
    "copilot_worker": {
        **_EVENTS,
        "incident_alerts": "SELECT",
        "run_jobs": (
            "SELECT, UPDATE (status, attempts, run_id, lease_owner, lease_until, finished_at, end_code)"
        ),
        "action_proposals": (
            "SELECT, INSERT (id, incident_id, run_id, position, recommended, body, sha256, as_of, expires_at)"
        ),
        "action_decisions": "SELECT",
        "action_executions": "SELECT",
        "runs": (
            "SELECT, INSERT (id, status, scope, as_of, pinned, alert, models), "
            "UPDATE (status, finished_at, report, stop_code, retry_at)"
        ),
        "evidence": "SELECT, INSERT",
        "llm_calls": (
            "SELECT, INSERT (run_id, node, seq, request, request_sha256, response, response_sha256, "
            "model_settings)"
        ),
        "quota_reservations": (
            "SELECT, INSERT (id, account, provider, model_id, kind, reserved_tokens, blocked_until), "
            "UPDATE (settled_tokens, settled_at)"
        ),
    },
    "copilot_executor": {
        **_EVENTS,
        "run_jobs": "SELECT",  # which run of an incident is the newest
        "action_proposals": "SELECT",
        "action_decisions": "SELECT",
        "action_executions": (
            "SELECT, INSERT (action_id, sha256, outcome, finished_at, image_id), "
            "UPDATE (outcome, finished_at, image_id)"
        ),
        "executor_heartbeat": "SELECT, INSERT, UPDATE (last_seen)",
    },
    "copilot_mcp": {
        # Filling in an outcome looks at these three; the arguments of other calls stay closed.
        "tool_calls": (
            "SELECT (id, decision, outcome), INSERT, "
            "UPDATE (outcome, duration_ms, chars, truncated, sha256, evidence_id)"
        ),
    },
}
# Two databases of one server can be migrated at the same moment, and both then find no such login.
_CREATE_LOGIN = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{login}') THEN
        CREATE ROLE {login} NOLOGIN;
    END IF;
EXCEPTION WHEN duplicate_object OR unique_violation THEN
    NULL;
END
$$
"""


# Everybody may create temporary tables unless this is taken away. No login needs one.
_TEMPORARY = """
DO $$
BEGIN
    EXECUTE format('{change}', current_database());
END
$$
"""


def upgrade() -> None:
    """Create the logins that are missing and grant each its rights."""
    op.execute(_TEMPORARY.format(change="REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC"))
    for login, tables in _RIGHTS.items():
        op.execute(_CREATE_LOGIN.format(login=login))
        for table, rights in tables.items():
            op.execute(f"GRANT {rights} ON {table} TO {login}")


def downgrade() -> None:
    """Take the rights back."""
    op.execute(_TEMPORARY.format(change="GRANT TEMPORARY ON DATABASE %I TO PUBLIC"))
    for login, tables in _RIGHTS.items():
        for table in tables:
            op.execute(f"REVOKE ALL ON {table} FROM {login}")
