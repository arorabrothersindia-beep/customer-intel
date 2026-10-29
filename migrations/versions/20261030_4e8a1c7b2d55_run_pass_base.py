"""run pass base

Revision ID: 4e8a1c7b2d55
Revises: 9c2f6a1b3e40
Create Date: 2026-10-30 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4e8a1c7b2d55"
down_revision: str | None = "9c2f6a1b3e40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "research_runs",
        sa.Column("pass_base_inr", sa.Numeric(10, 4), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("research_runs", "pass_base_inr")
