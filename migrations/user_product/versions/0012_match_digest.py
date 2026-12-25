"""Opt-in daily email with new matches.

The columns join workspace_automation, so its row-level security covers them.

Revision ID: 0012_match_digest
Revises: 0010_account_deletion
"""

from alembic import op
import sqlalchemy as sa


revision = "0012_match_digest"
down_revision = "0010_account_deletion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspace_automation",
        sa.Column("match_digest_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    for name in ("match_digest_since", "match_digest_attempted_at"):
        op.add_column("workspace_automation", sa.Column(name, sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM account_tokens WHERE purpose = 'stop_match_digest'")
    for name in ("match_digest_attempted_at", "match_digest_since", "match_digest_enabled"):
        op.drop_column("workspace_automation", name)
