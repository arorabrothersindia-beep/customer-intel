"""two roles (D122): sales rep and sales admin

Revision ID: c4d8f1a2b763
Revises: a3c9e7b1d540
Create Date: 2026-12-01 21:00:00.000000

Sales lead is gone. A lead becomes a rep: nobody gains access from a migration; a sales admin
promotes whoever should have it.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c4d8f1a2b763"
down_revision: str | None = "a3c9e7b1d540"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _roles(*allowed: str) -> None:
    op.execute("ALTER TABLE users DROP CONSTRAINT ck_users_user_role")
    names = ", ".join(f"'{r}'" for r in allowed)
    op.execute(f"ALTER TABLE users ADD CONSTRAINT ck_users_user_role CHECK (role IN ({names}))")


def upgrade() -> None:
    op.execute("UPDATE users SET role = 'rep' WHERE role = 'lead'")
    _roles("admin", "rep")


def downgrade() -> None:
    _roles("admin", "lead", "rep")
