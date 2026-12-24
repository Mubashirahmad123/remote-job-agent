"""Add opaque sessions and single-use account lifecycle tokens.

Revision ID: 0002_account_tokens_and_sessions
Revises: 0001_workspace_profile_foundation
Create Date: 2026-11-05
"""

from alembic import op
import sqlalchemy as sa


revision = "0002_account_tokens_and_sessions"
down_revision = "0001_workspace_profile_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_sessions",
        sa.Column("token_hash", sa.String(length=64), primary_key=True),
        sa.Column("id", sa.String(length=36), nullable=False, unique=True),
        sa.Column("account_id", sa.String(length=36), sa.ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_user_sessions_account_expires", "user_sessions", ["account_id", "expires_at"])
    op.create_table(
        "account_tokens",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("account_id", sa.String(length=36), sa.ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_account_tokens_account_purpose", "account_tokens", ["account_id", "purpose", "expires_at"])


def downgrade() -> None:
    op.drop_table("account_tokens")
    op.drop_table("user_sessions")
