"""erp fields

Revision ID: 7b1e4c2d9a10
Revises: 3c5e9a7d1f20
Create Date: 2026-10-29 01:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "7b1e4c2d9a10"
down_revision: str | None = "3c5e9a7d1f20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("customers", sa.Column("legal_name", sa.String(length=300), nullable=True))
    op.add_column("customers", sa.Column("trading_name", sa.String(length=300), nullable=True))
    op.add_column("customers", sa.Column("segment", sa.String(length=60), nullable=True))
    op.add_column("customers", sa.Column("segment_kind", sa.String(length=20), nullable=True))
    op.add_column("customers", sa.Column("lead_status", sa.String(length=40), nullable=True))
    op.add_column("customers", sa.Column("created_on", sa.Date(), nullable=True))
    op.add_column("customers", sa.Column("last_sale_on", sa.Date(), nullable=True))
    op.add_column("customers", sa.Column("priority_score", sa.Integer(), nullable=True))
    op.add_column(
        "customers",
        sa.Column("priority_parts", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("customer_pii", sa.Column("emails_enc", sa.LargeBinary(), nullable=True))
    op.add_column("customer_pii", sa.Column("raw_row_enc", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    op.drop_column("customer_pii", "raw_row_enc")
    op.drop_column("customer_pii", "emails_enc")
    for column in ("priority_parts", "priority_score", "last_sale_on", "created_on", "lead_status",
                   "segment_kind", "segment", "trading_name", "legal_name"):  # fmt: skip
        op.drop_column("customers", column)
