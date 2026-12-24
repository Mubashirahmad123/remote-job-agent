"""Add a tenant-scoped durable lifecycle email outbox.

Revision ID: 0004_lifecycle_email_outbox
Revises: 0003_workspace_integrations
Create Date: 2026-11-05
"""

from alembic import op
import sqlalchemy as sa


revision = "0004_lifecycle_email_outbox"
down_revision = "0003_workspace_integrations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lifecycle_email_outbox",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "account_id",
            sa.String(length=36),
            sa.ForeignKey("user_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "workspace_id",
            sa.String(length=36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "purpose IN ('verify_email', 'reset_password')",
            name="ck_lifecycle_email_outbox_purpose",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'sent', 'failed')",
            name="ck_lifecycle_email_outbox_status",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_lifecycle_email_outbox_attempts"),
    )
    op.create_index(
        "ix_lifecycle_email_outbox_ready",
        "lifecycle_email_outbox",
        ["workspace_id", "status", "available_at"],
    )
    op.execute("ALTER TABLE lifecycle_email_outbox ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE lifecycle_email_outbox FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY lifecycle_email_outbox_workspace_isolation
        ON lifecycle_email_outbox
        USING (workspace_id = current_setting('app.workspace_id', true))
        WITH CHECK (workspace_id = current_setting('app.workspace_id', true))
        """
    )


def downgrade() -> None:
    op.drop_table("lifecycle_email_outbox")
