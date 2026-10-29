"""search cache

Revision ID: 7d3b9e2a6c18
Revises: 4e8a1c7b2d55
Create Date: 2026-10-30 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "7d3b9e2a6c18"
down_revision: str | None = "4e8a1c7b2d55"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "search_cache",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("query_key", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=60), nullable=False),
        sa.Column("hits", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "query_key", name="uq_search_cache_tenant_query"),
    )
    op.create_index("ix_search_cache_tenant_id", "search_cache", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_search_cache_tenant_id", table_name="search_cache")
    op.drop_table("search_cache")
