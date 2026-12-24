"""Persist user-uploaded CV metadata and extracted text.

Revision ID: 0007_workspace_cvs
Revises: 0006_workspace_scrape_runs
"""

from alembic import op
import sqlalchemy as sa


revision = "0007_workspace_cvs"
down_revision = "0006_workspace_scrape_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_cvs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(length=36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("object_storage_key", sa.String(length=512), nullable=False),
        sa.Column("content_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="uploaded"),
        sa.Column("tags_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("extracted_text", sa.Text(), nullable=True),
        sa.Column("parse_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "status IN ('uploaded', 'parsed', 'failed')", name="ck_user_cvs_status"
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_user_cvs_workspace_id"),
    )
    op.create_index(
        "ix_user_cvs_workspace_created", "user_cvs", ["workspace_id", "created_at"]
    )
    op.execute("ALTER TABLE user_cvs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_cvs FORCE ROW LEVEL SECURITY")
    op.execute(
        """CREATE POLICY user_cvs_workspace_isolation ON user_cvs
        USING (workspace_id = current_setting('app.workspace_id', true))
        WITH CHECK (workspace_id = current_setting('app.workspace_id', true))"""
    )


def downgrade() -> None:
    op.drop_table("user_cvs")
