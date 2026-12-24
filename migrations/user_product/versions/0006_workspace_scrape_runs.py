"""Persist user-owned manual scrape runs and source results.

Revision ID: 0006_workspace_scrape_runs
Revises: 0005_workspace_jobs_runs_materials
"""

from alembic import op
import sqlalchemy as sa


revision = "0006_workspace_scrape_runs"
down_revision = "0005_workspace_jobs_runs_materials"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "job_observations",
        sa.Column("source", sa.String(length=32), nullable=True),
    )
    op.create_table(
        "workspace_scrape_runs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(length=36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("profile_version_id", sa.String(length=36), nullable=False),
        sa.Column("evaluation_run_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("source_results_json", sa.Text(), nullable=False),
        sa.Column("events_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("fetched_jobs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("saved_jobs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'partial', 'failed')",
            name="ck_workspace_scrape_runs_status",
        ),
        sa.CheckConstraint("fetched_jobs >= 0", name="ck_workspace_scrape_runs_fetched"),
        sa.CheckConstraint("saved_jobs >= 0", name="ck_workspace_scrape_runs_saved"),
        sa.UniqueConstraint(
            "workspace_id", "id", name="uq_workspace_scrape_runs_workspace_id"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "profile_version_id"],
            ["profile_versions.workspace_id", "profile_versions.id"],
            ondelete="RESTRICT",
            name="fk_workspace_scrape_runs_profile_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "evaluation_run_id"],
            ["evaluation_runs.workspace_id", "evaluation_runs.id"],
            ondelete="RESTRICT",
            name="fk_workspace_scrape_runs_evaluation_workspace",
        ),
    )
    op.create_index(
        "ix_workspace_scrape_runs_workspace_created",
        "workspace_scrape_runs",
        ["workspace_id", "created_at"],
    )
    op.create_index(
        "uq_workspace_scrape_runs_active",
        "workspace_scrape_runs",
        ["workspace_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )
    op.execute("ALTER TABLE workspace_scrape_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspace_scrape_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        """CREATE POLICY workspace_scrape_runs_workspace_isolation
        ON workspace_scrape_runs
        USING (workspace_id = current_setting('app.workspace_id', true))
        WITH CHECK (workspace_id = current_setting('app.workspace_id', true))"""
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS workspace_scrape_runs_workspace_isolation "
        "ON workspace_scrape_runs"
    )
    op.execute("ALTER TABLE workspace_scrape_runs NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspace_scrape_runs DISABLE ROW LEVEL SECURITY")
    op.drop_index(
        "uq_workspace_scrape_runs_active", table_name="workspace_scrape_runs"
    )
    op.drop_index(
        "ix_workspace_scrape_runs_workspace_created",
        table_name="workspace_scrape_runs",
    )
    op.drop_table("workspace_scrape_runs")
    op.drop_column("job_observations", "source")
