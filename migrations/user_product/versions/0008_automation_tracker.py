"""Active CV, tracker, automation settings and the Auto-Apply queue.

Revision ID: 0008_automation_tracker
Revises: 0007_workspace_cvs
"""

from alembic import op
import sqlalchemy as sa


revision = "0008_automation_tracker"
down_revision = "0007_workspace_cvs"
branch_labels = None
depends_on = None

_TABLES = ("workspace_automation", "job_applications", "apply_attempts")


def _workspace(**kwargs) -> sa.Column:
    return sa.Column(
        "workspace_id", sa.String(length=36),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, **kwargs,
    )


def _timestamp(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=nullable,
        server_default=None if nullable else sa.text("now()"),
    )


def upgrade() -> None:
    # An encrypted key is longer than a Vault reference.
    op.alter_column(
        "workspace_integrations", "vault_secret_ref",
        type_=sa.Text(), existing_type=sa.String(length=512), existing_nullable=False,
    )
    op.add_column(
        "user_cvs",
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "uq_user_cvs_active", "user_cvs", ["workspace_id"],
        unique=True, postgresql_where=sa.text("is_active"),
    )
    op.create_table(
        "workspace_automation",
        _workspace(primary_key=True),
        sa.Column("auto_apply_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("daily_scrape_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("include_unknown", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("daily_limit", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("min_fit_score", sa.Integer(), nullable=False, server_default="70"),
        sa.Column("applicant_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("answers_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("company_boards_json", sa.Text(), nullable=False, server_default="[]"),
        _timestamp("consented_at", nullable=True),
        _timestamp("updated_at"),
        sa.CheckConstraint("daily_limit BETWEEN 1 AND 25", name="ck_workspace_automation_limit"),
        sa.CheckConstraint("min_fit_score BETWEEN 0 AND 100", name="ck_workspace_automation_fit"),
    )
    op.create_table(
        "job_applications",
        sa.Column("id", sa.String(length=36), primary_key=True),
        _workspace(),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False, server_default="saved"),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        _timestamp("applied_at", nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            "stage IN ('saved', 'applied', 'interview', 'offer', 'rejected', 'withdrawn')",
            name="ck_job_applications_stage",
        ),
        sa.UniqueConstraint("workspace_id", "job_id", name="uq_job_applications_workspace_job"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["job_observations.workspace_id", "job_observations.id"],
            ondelete="CASCADE", name="fk_job_applications_job_workspace",
        ),
    )
    op.create_table(
        "apply_attempts",
        sa.Column("id", sa.String(length=36), primary_key=True),
        _workspace(),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="queued"),
        sa.Column("requested_by", sa.String(length=8), nullable=False, server_default="auto"),
        sa.Column("reason_code", sa.String(length=64), nullable=True),
        sa.Column("questions_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("tries", sa.Integer(), nullable=False, server_default="0"),
        _timestamp("lease_expires_at", nullable=True),
        _timestamp("clicked_at", nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'submitting', 'submitted', 'needs_user', "
            "'failed', 'unconfirmed', 'cancelled')",
            name="ck_apply_attempts_status",
        ),
        sa.UniqueConstraint("workspace_id", "job_id", name="uq_apply_attempts_workspace_job"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["job_observations.workspace_id", "job_observations.id"],
            ondelete="CASCADE", name="fk_apply_attempts_job_workspace",
        ),
    )
    op.create_index(
        "ix_apply_attempts_ready", "apply_attempts", ["workspace_id", "status", "created_at"]
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""CREATE POLICY {table}_workspace_isolation ON {table}
            USING (workspace_id = current_setting('app.workspace_id', true))
            WITH CHECK (workspace_id = current_setting('app.workspace_id', true))"""
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table)
    op.drop_index("uq_user_cvs_active", table_name="user_cvs")
    op.drop_column("user_cvs", "is_active")
    # Encrypted keys do not fit the old column and are useless to the old code.
    op.execute("ALTER TABLE workspace_integrations NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM workspace_integrations WHERE length(vault_secret_ref) > 512")
    op.execute("ALTER TABLE workspace_integrations FORCE ROW LEVEL SECURITY")
    op.alter_column(
        "workspace_integrations", "vault_secret_ref",
        type_=sa.String(length=512), existing_type=sa.Text(), existing_nullable=False,
    )
