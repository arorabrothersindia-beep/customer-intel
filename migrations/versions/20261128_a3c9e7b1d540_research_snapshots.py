"""research snapshots (D115)

Revision ID: a3c9e7b1d540
Revises: f2b6d8a0c315
Create Date: 2026-11-28 10:00:00.000000

One immutable row per research pass: structured findings, the changes since the previous
snapshot rated by sales relevance, fields carried forward after a failed source, and a small
logo image.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a3c9e7b1d540"
down_revision: str | None = "f2b6d8a0c315"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "research_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("report_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("changes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("stale_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("logo_png", sa.LargeBinary(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["research_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["report_id"], ["reports.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_research_snapshots_customer_created",
        "research_snapshots",
        ["customer_id", "created_at"],
    )
    op.create_index("ix_research_snapshots_tenant_id", "research_snapshots", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_research_snapshots_tenant_id", table_name="research_snapshots")
    op.drop_index("ix_research_snapshots_customer_created", table_name="research_snapshots")
    op.drop_table("research_snapshots")
