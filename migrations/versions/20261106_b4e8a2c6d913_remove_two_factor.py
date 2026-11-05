"""remove two-step sign-in (D90)

Revision ID: b4e8a2c6d913
Revises: 3f7b1d9c5a24
Create Date: 2026-11-06 10:00:00.000000

Sign-in is email and password only. Drops the encrypted authenticator secrets, the recovery
code hashes and the half-signed-in session flag. Sessions that had passed the password but
not the code are deleted first, so none of them turns into a full sign-in.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b4e8a2c6d913"
down_revision: str | None = "3f7b1d9c5a24"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM user_sessions WHERE mfa_pending")
    op.drop_column("user_sessions", "mfa_pending")
    op.drop_column("users", "recovery_hashes")
    op.drop_column("users", "totp_last_counter")
    op.drop_column("users", "totp_enabled_at")
    op.drop_column("users", "totp_pending_enc")
    op.drop_column("users", "totp_secret_enc")


def downgrade() -> None:
    # The columns come back empty: nobody has two-step sign-in after a downgrade.
    op.add_column(
        "user_sessions",
        sa.Column("mfa_pending", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column("users", sa.Column("totp_secret_enc", sa.LargeBinary(), nullable=True))
    op.add_column("users", sa.Column("totp_pending_enc", sa.LargeBinary(), nullable=True))
    op.add_column("users", sa.Column("totp_enabled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("totp_last_counter", sa.Integer(), nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "recovery_hashes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
    )
