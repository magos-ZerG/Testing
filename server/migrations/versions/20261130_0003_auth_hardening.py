"""LR5: two-factor authentication, lockout, recovery, planned password rotation

Revision ID: 20261130_0003
Revises: 20260508_0002
Create Date: 2026-11-30 00:00:00

"""

import sqlalchemy as sa
from alembic import op

revision = "20261130_0003"
down_revision = "20260508_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("failed_login_attempts", sa.Integer(), nullable=False, server_default=sa.text("0"))
    )
    op.add_column("users", sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True))
    # Existing users get "changed now" so the rotation policy does not lock everybody out on upgrade.
    op.add_column(
        "users",
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.add_column("users", sa.Column("is_technical", sa.Boolean(), nullable=False, server_default=sa.false()))

    op.create_table(
        "auth_challenges",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_auth_challenges_user_purpose", "auth_challenges", ["user_id", "purpose"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_auth_challenges_user_purpose", table_name="auth_challenges")
    op.drop_table("auth_challenges")
    op.drop_column("users", "is_technical")
    op.drop_column("users", "password_changed_at")
    op.drop_column("users", "locked_at")
    op.drop_column("users", "failed_login_attempts")
