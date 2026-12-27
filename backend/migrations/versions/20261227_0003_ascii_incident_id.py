"""The incident id of a scope takes ASCII digits only, like the pattern in the code.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-27
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ck_tool_calls_scope"
_ASCII = r"scope = 'live' OR scope ~ '^snapshot:inc-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$'"
_PREVIOUS = r"scope = 'live' OR scope ~ '^snapshot:inc-\d{8}T\d{6}Z-[0-9a-f]{6}$'"


def upgrade() -> None:
    """Replace the check of `scope`."""
    _replace(_ASCII)


def downgrade() -> None:
    """Restore the check of revision 0002."""
    _replace(_PREVIOUS)


def _replace(condition: str) -> None:
    op.drop_constraint(op.f(_NAME), "tool_calls", type_="check")
    op.create_check_constraint(op.f(_NAME), "tool_calls", condition)
