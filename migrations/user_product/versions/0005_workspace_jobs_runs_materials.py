"""Persist workspace-owned job evaluations and material records.

Revision ID: 0005_workspace_jobs_runs_materials
Revises: 0004_lifecycle_email_outbox
"""

from alembic import op
import sqlalchemy as sa


revision = "0005_workspace_jobs_runs_materials"
down_revision = "0004_lifecycle_email_outbox"
branch_labels = None
depends_on = None


_TENANT_TABLES = (
    "job_observations",
    "evaluation_runs",
    "match_evidence",
    "material_records",
)


def _enable_workspace_rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""CREATE POLICY {table}_workspace_isolation ON {table}
        USING (workspace_id = current_setting('app.workspace_id', true))
        WITH CHECK (workspace_id = current_setting('app.workspace_id', true))"""
    )


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_profile_versions_workspace_id", "profile_versions", ["workspace_id", "id"]
    )
    op.create_table(
        "job_observations",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(length=36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("company", sa.String(length=200), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("facts_json", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_job_observations_workspace_id"),
    )
    op.create_index(
        "ix_job_observations_workspace_observed",
        "job_observations",
        ["workspace_id", "observed_at"],
    )

    op.create_table(
        "evaluation_runs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(length=36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("profile_version_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="running"),
        sa.Column("evaluated_jobs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'failed')",
            name="ck_evaluation_runs_status",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_evaluation_runs_workspace_id"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "profile_version_id"],
            ["profile_versions.workspace_id", "profile_versions.id"],
            ondelete="RESTRICT",
            name="fk_evaluation_runs_profile_workspace",
        ),
    )
    op.create_index(
        "ix_evaluation_runs_workspace_created",
        "evaluation_runs",
        ["workspace_id", "created_at"],
    )

    op.create_table(
        "match_evidence",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(length=36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("profile_version_id", sa.String(length=36), nullable=False),
        sa.Column("eligibility", sa.String(length=12), nullable=False),
        sa.Column("eligibility_reasons_json", sa.Text(), nullable=False),
        sa.Column("fit_score", sa.Integer(), nullable=False),
        sa.Column("fit_reasons_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "eligibility IN ('pass', 'fail', 'unknown')",
            name="ck_match_evidence_eligibility",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_match_evidence_workspace_id"),
        sa.UniqueConstraint("workspace_id", "run_id", "job_id", name="uq_match_evidence_run_job"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["evaluation_runs.workspace_id", "evaluation_runs.id"],
            ondelete="CASCADE",
            name="fk_match_evidence_run_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["job_observations.workspace_id", "job_observations.id"],
            ondelete="RESTRICT",
            name="fk_match_evidence_job_workspace",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "profile_version_id"],
            ["profile_versions.workspace_id", "profile_versions.id"],
            ondelete="RESTRICT",
            name="fk_match_evidence_profile_workspace",
        ),
    )
    op.create_index(
        "ix_match_evidence_workspace_created",
        "match_evidence",
        ["workspace_id", "created_at"],
    )

    op.create_table(
        "material_records",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(length=36),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("match_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "kind IN ('cover_letter', 'resume', 'interview_notes')",
            name="ck_material_records_kind",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "match_id"],
            ["match_evidence.workspace_id", "match_evidence.id"],
            ondelete="RESTRICT",
            name="fk_material_records_match_workspace",
        ),
    )
    op.create_index(
        "ix_material_records_workspace_created",
        "material_records",
        ["workspace_id", "created_at"],
    )

    for table in _TENANT_TABLES:
        _enable_workspace_rls(table)

    # Snapshots are append-only. A later policy or job observation never
    # rewrites the provenance of an existing match.
    op.execute(
        """CREATE FUNCTION reject_user_product_snapshot_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'user-product snapshots are immutable';
        END;
        $$"""
    )
    for table in ("profile_versions", "job_observations", "match_evidence"):
        op.execute(
            f"""CREATE TRIGGER {table}_immutable
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION reject_user_product_snapshot_mutation()"""
        )


def downgrade() -> None:
    for table in ("match_evidence", "job_observations", "profile_versions"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_immutable ON {table}")
    op.execute("DROP FUNCTION IF EXISTS reject_user_product_snapshot_mutation()")
    for table in reversed(_TENANT_TABLES):
        op.execute(f"DROP POLICY IF EXISTS {table}_workspace_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.drop_table("material_records")
    op.drop_table("match_evidence")
    op.drop_index("ix_evaluation_runs_workspace_created", table_name="evaluation_runs")
    op.drop_table("evaluation_runs")
    op.drop_index("ix_job_observations_workspace_observed", table_name="job_observations")
    op.drop_table("job_observations")
    op.drop_constraint(
        "uq_profile_versions_workspace_id", "profile_versions", type_="unique"
    )
