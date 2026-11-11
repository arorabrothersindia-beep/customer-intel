"""reserve batched model spend (audit H4)

Revision ID: e5a1c7b9d204
Revises: d71c3e9a5f28
Create Date: 2026-11-12 10:00:00.000000

Each batched model request stores its cost estimate when it is queued. Until its answer is
charged, the monthly budget and the list's spending limit count that estimate as spent, so
queueing a long list in batch mode can no longer run past either limit.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5a1c7b9d204"
down_revision: str | None = "d71c3e9a5f28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "llm_batch_items",
        sa.Column("estimate_inr", sa.Numeric(12, 4), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("llm_batch_items", "estimate_inr")
