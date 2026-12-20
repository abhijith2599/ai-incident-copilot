"""Empty baseline; tables arrive with the features that own them.

Revision ID: 0001
Revises:
Create Date: 2026-12-21
"""

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply the migration (nothing yet)."""


def downgrade() -> None:
    """Revert the migration (nothing yet)."""
