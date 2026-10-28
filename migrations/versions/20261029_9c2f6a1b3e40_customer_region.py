"""customer region

Revision ID: 9c2f6a1b3e40
Revises: 7b1e4c2d9a10
Create Date: 2026-10-29 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9c2f6a1b3e40"
down_revision: str | None = "7b1e4c2d9a10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("customers", sa.Column("region", sa.String(length=60), nullable=True))


def downgrade() -> None:
    op.drop_column("customers", "region")
