"""customer owner

Revision ID: 3f7b1d9c5a24
Revises: 8c4d2f6a1e70
Create Date: 2026-11-05 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3f7b1d9c5a24"
down_revision: str | None = "8c4d2f6a1e70"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("customers", sa.Column("owner_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_customers_owner_id_users", "customers", "users", ["owner_id"], ["id"],
        ondelete="SET NULL",
    )  # fmt: skip
    op.create_index("ix_customers_tenant_owner", "customers", ["tenant_id", "owner_id"])


def downgrade() -> None:
    op.drop_index("ix_customers_tenant_owner", table_name="customers")
    op.drop_constraint("fk_customers_owner_id_users", "customers", type_="foreignkey")
    op.drop_column("customers", "owner_id")
