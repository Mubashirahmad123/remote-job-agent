"""Whether each saved job is still open. Observations are immutable, so it is separate.

Revision ID: 0011_job_checks
Revises: 0010_account_deletion
"""

from alembic import op
import sqlalchemy as sa


revision = "0011_job_checks"
down_revision = "0010_account_deletion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "job_checks",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "workspace_id", sa.String(length=36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("state", sa.String(length=8), nullable=False, server_default="unknown"),
        sa.Column(
            "checked_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column(
            "tried_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.CheckConstraint("state IN ('open', 'closed', 'unknown')", name="ck_job_checks_state"),
        sa.UniqueConstraint("workspace_id", "job_id", name="uq_job_checks_workspace_job"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["job_observations.workspace_id", "job_observations.id"],
            ondelete="CASCADE", name="fk_job_checks_job_workspace",
        ),
    )
    op.execute("ALTER TABLE job_checks ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE job_checks FORCE ROW LEVEL SECURITY")
    op.execute(
        """CREATE POLICY job_checks_workspace_isolation ON job_checks
        USING (workspace_id = current_setting('app.workspace_id', true))
        WITH CHECK (workspace_id = current_setting('app.workspace_id', true))"""
    )


def downgrade() -> None:
    op.drop_table("job_checks")
