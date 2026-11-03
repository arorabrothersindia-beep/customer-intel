"""call logs

Revision ID: 5a1e7c9d3b62
Revises: 2b6f4d8e1a93
Create Date: 2026-11-04 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5a1e7c9d3b62"
down_revision: str | None = "2b6f4d8e1a93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "call_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("outcome", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=1000), nullable=True),
        sa.Column("follow_up_on", sa.Date(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_call_logs_tenant_id", "call_logs", ["tenant_id"])
    op.create_index(
        "ix_call_logs_tenant_customer_created",
        "call_logs",
        ["tenant_id", "customer_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_call_logs_tenant_customer_created", table_name="call_logs")
    op.drop_index("ix_call_logs_tenant_id", table_name="call_logs")
    op.drop_table("call_logs")
