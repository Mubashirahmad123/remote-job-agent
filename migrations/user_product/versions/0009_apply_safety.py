"""One Auto-Apply attempt per real posting, and one owner per claim.

Revision ID: 0009_apply_safety
Revises: 0008_automation_tracker
"""

from alembic import op
import sqlalchemy as sa


revision = "0009_apply_safety"
down_revision = "0008_automation_tracker"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("apply_attempts", sa.Column("claim_id", sa.String(length=36), nullable=True))
    op.add_column("apply_attempts", sa.Column("posting_key", sa.String(length=300), nullable=True))
    # Forced RLS hides every row from the owner too, so lift it for the backfill.
    op.execute("ALTER TABLE apply_attempts NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE apply_attempts SET posting_key = job_id")
    op.execute("ALTER TABLE apply_attempts FORCE ROW LEVEL SECURITY")
    op.alter_column("apply_attempts", "posting_key", nullable=False)
    op.create_unique_constraint(
        "uq_apply_attempts_workspace_posting", "apply_attempts", ["workspace_id", "posting_key"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_apply_attempts_workspace_posting", "apply_attempts", type_="unique")
    op.drop_column("apply_attempts", "posting_key")
    op.drop_column("apply_attempts", "claim_id")
