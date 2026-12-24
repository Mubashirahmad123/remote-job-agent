"""Create the isolated workspace and profile-version foundation.

Revision ID: 0001_workspace_profile_foundation
Revises:
Create Date: 2026-11-05
"""

from alembic import op
import sqlalchemy as sa


revision = "0001_workspace_profile_foundation"
down_revision = None
branch_labels = ("user_product",)
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_accounts",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("email", sa.String(length=320), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_email_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_table(
        "workspaces",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("account_id", sa.String(length=36), sa.ForeignKey("user_accounts.id", ondelete="RESTRICT"), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_table(
        "profile_versions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("workspace_id", sa.String(length=36), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("policy_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("workspace_id", "version", name="uq_profile_versions_workspace_version"),
    )
    op.create_index("ix_profile_versions_workspace_created", "profile_versions", ["workspace_id", "created_at"])

    # The runtime role is intentionally not table owner. FORCE RLS keeps the
    # policy active even if a future deployment accidentally makes it owner.
    op.execute("ALTER TABLE profile_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE profile_versions FORCE ROW LEVEL SECURITY")
    op.execute(
        """CREATE POLICY profile_versions_workspace_isolation ON profile_versions
        USING (workspace_id = current_setting('app.workspace_id', true))
        WITH CHECK (workspace_id = current_setting('app.workspace_id', true))"""
    )


def downgrade() -> None:
    op.drop_table("profile_versions")
    op.drop_table("workspaces")
    op.drop_table("user_accounts")
