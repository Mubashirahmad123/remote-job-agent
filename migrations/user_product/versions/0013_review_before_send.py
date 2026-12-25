"""Optional review before Auto-Apply sends, and a record of what was sent.

Revision ID: 0013_review_before_send
Revises: 0010_account_deletion
"""

from alembic import op
import sqlalchemy as sa


revision = "0013_review_before_send"
down_revision = "0010_account_deletion"
branch_labels = None
depends_on = None

_STATUSES = "'queued', 'running', 'submitting', 'submitted', 'needs_user', 'failed', 'unconfirmed', 'cancelled'"


def _allow_statuses(values: str) -> None:
    op.drop_constraint("ck_apply_attempts_status", "apply_attempts", type_="check")
    op.create_check_constraint("ck_apply_attempts_status", "apply_attempts", f"status IN ({values})")


def upgrade() -> None:
    op.add_column("workspace_automation", sa.Column(
        "review_before_send", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("apply_attempts", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
    for name in ("approved_json", "sent_json"):
        op.add_column("apply_attempts", sa.Column(name, sa.Text(), nullable=False, server_default="{}"))
    _allow_statuses(f"{_STATUSES}, 'awaiting_review'")


def downgrade() -> None:
    # The older code sends without asking and ignores approvals, so anyone who
    # wanted to review is switched off and their unsent applications are cancelled.
    # Forced RLS hides every row from the owner too, so lift it for these updates.
    for table in ("workspace_automation", "apply_attempts"):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE apply_attempts SET status = 'cancelled', reason_code = 'cancelled', lease_expires_at = NULL "
        "WHERE status = 'awaiting_review' OR (status IN ('queued', 'running') AND approved_at IS NOT NULL)"
    )
    op.execute("UPDATE workspace_automation SET auto_apply_enabled = false WHERE review_before_send")
    for table in ("workspace_automation", "apply_attempts"):
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    _allow_statuses(_STATUSES)
    for name in ("sent_json", "approved_json", "approved_at"):
        op.drop_column("apply_attempts", name)
    op.drop_column("workspace_automation", "review_before_send")
