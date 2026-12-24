"""Add workspace-scoped write-only provider integration metadata.

Revision ID: 0003_workspace_integrations
Revises: 0002_account_tokens_and_sessions
Create Date: 2026-11-05
"""

from alembic import op
import sqlalchemy as sa


revision = "0003_workspace_integrations"
down_revision = "0002_account_tokens_and_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspace_integrations",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("workspace_id", sa.String(length=36), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        # This is a Vault identifier only, never an API key or other secret.
        sa.Column("vault_secret_ref", sa.String(length=512), nullable=False),
        sa.Column("validated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("workspace_id", "provider", name="uq_workspace_integrations_provider"),
    )
    op.create_index("ix_workspace_integrations_workspace", "workspace_integrations", ["workspace_id"])
    op.execute("ALTER TABLE workspace_integrations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspace_integrations FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY workspace_integrations_isolation ON workspace_integrations
        USING (workspace_id = current_setting('app.workspace_id', true))
        WITH CHECK (workspace_id = current_setting('app.workspace_id', true))
    """)


def downgrade() -> None:
    op.drop_table("workspace_integrations")
