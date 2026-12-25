"""PostgreSQL integration coverage for workspace RLS and pooled context.

Set USER_PRODUCT_TEST_ADMIN_URL to a disposable PostgreSQL database that has
the user-product migrations applied. The test creates a short-lived,
non-owner/non-bypass runtime role so SQLite cannot mask RLS failures.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from api.user_product.accounts import create_account_workspace
from api.user_product.cv_files import CV_TYPES
from api.user_product.database import UserDatabase, UserDatabaseUnavailable
from api.user_product.email_outbox import enqueue_lifecycle_email
from api.user_product.integrations import WorkspaceIntegrationRepository
from api.user_product.models import (
    ApplyAttempt,
    EvaluationRun,
    JobApplication,
    JobCheck,
    JobObservation,
    LifecycleEmailOutbox,
    MatchEvidence,
    MaterialRecord,
    ProfileVersion,
    UserCV,
    WorkspaceAutomation,
    WorkspaceIntegration,
    WorkspaceScrapeRun,
)
from api.user_product.profiles import WorkspaceProfileRepository
from api.user_product.records import WorkspaceRecordsRepository, WorkspaceScrapeRepository

ADMIN_URL = os.getenv("USER_PRODUCT_TEST_ADMIN_URL")
pytestmark = pytest.mark.skipif(
    not ADMIN_URL, reason="USER_PRODUCT_TEST_ADMIN_URL is not configured"
)


def _cv(workspace_id: str) -> UserCV:
    return UserCV(
        workspace_id=workspace_id,
        filename="cv.pdf",
        object_storage_key=f"{workspace_id}/{uuid.uuid4()}.pdf",
        content_type=CV_TYPES[".docx"][1],
        size_bytes=1,
        status="parsed",
        extracted_text="private CV text",
    )


def _automation_rows(workspace_id: str, job_id: str) -> list:
    return [
        WorkspaceAutomation(workspace_id=workspace_id, answers_json='{"private": "answer"}'),
        JobApplication(workspace_id=workspace_id, job_id=job_id, notes="private note"),
        ApplyAttempt(workspace_id=workspace_id, job_id=job_id, posting_key=job_id),
        JobCheck(workspace_id=workspace_id, job_id=job_id, state="closed"),
    ]


AUTOMATION_MODELS = (WorkspaceAutomation, JobApplication, ApplyAttempt, JobCheck)


def test_postgres_enforces_workspace_rls_and_clears_transaction_context():
    assert ADMIN_URL is not None
    admin_url = make_url(ADMIN_URL)
    if admin_url.drivername != "postgresql+asyncpg":
        pytest.fail("USER_PRODUCT_TEST_ADMIN_URL must use postgresql+asyncpg")

    role_suffix = uuid.uuid4().hex
    role_name = f"up_test_{role_suffix}"
    role_password = uuid.uuid4().hex
    runtime_url = admin_url.set(username=role_name, password=role_password)
    workspace_a = workspace_b = None
    role_created = False
    admin_engine = create_async_engine(ADMIN_URL)
    runtime_database = None

    async def scenario():
        nonlocal workspace_a, workspace_b, runtime_database, role_created
        try:
            async with admin_engine.begin() as connection:
                await connection.exec_driver_sql(
                    f"CREATE ROLE {role_name} LOGIN PASSWORD '{role_password}' "
                    "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
                )
                await connection.exec_driver_sql("GRANT USAGE ON SCHEMA public TO " + role_name)
                await connection.exec_driver_sql(
                    "GRANT SELECT, INSERT, UPDATE, DELETE "
                    "ON profile_versions, workspace_integrations, lifecycle_email_outbox, "
                    "job_observations, evaluation_runs, match_evidence, material_records, "
                    "workspace_scrape_runs, user_cvs, workspace_automation, "
                    "job_applications, apply_attempts, job_checks TO "
                    + role_name
                )
                # Saving a profile version locks its workspace row (FOR UPDATE).
                await connection.exec_driver_sql(
                    f"GRANT SELECT, UPDATE ON workspaces TO {role_name}"
                )
            role_created = True

            from api.user_product.database import UserDatabase as AdminDatabase

            admin_database = AdminDatabase(ADMIN_URL)
            admin_database._role_checked = True  # admin logins are refused; this one only prepares rows
            try:
                async with admin_database.transaction() as session:
                    _account_a, workspace_a = await create_account_workspace(
                        session, email=f"{role_suffix}-a@example.test", password_hash="test-hash"
                    )
                    _account_b, workspace_b = await create_account_workspace(
                        session, email=f"{role_suffix}-b@example.test", password_hash="test-hash"
                    )
                    await enqueue_lifecycle_email(
                        session,
                        account_id=_account_a.id,
                        workspace_id=workspace_a.id,
                        purpose="verify_email",
                    )
                    await enqueue_lifecycle_email(
                        session,
                        account_id=_account_b.id,
                        workspace_id=workspace_b.id,
                        purpose="verify_email",
                    )
            finally:
                await admin_database.dispose()

            runtime_database = UserDatabase(
                runtime_url.render_as_string(hide_password=False)
            )
            async with runtime_database.transaction(workspace_a.id) as session:
                await WorkspaceProfileRepository(session, workspace_a.id).create_version(
                    {"profession": "marketing"}
                )
                await WorkspaceIntegrationRepository(session, workspace_a.id).upsert(
                    provider="groq", vault_secret_ref=f"vault://{role_suffix}/a"
                )
                repo = WorkspaceRecordsRepository(session, workspace_a.id)
                job_a = await repo.add_job(
                    title="Lifecycle marketer",
                    company="Company A",
                    url=None,
                    description=None,
                    facts={"is_remote": True, "remote_work_countries": ["India"]},
                )
                profile_a = await WorkspaceProfileRepository(session, workspace_a.id).latest()
                run_a = await repo.create_run(profile_version_id=profile_a.id)
                match_a = await repo.add_match(
                    run_id=run_a.id,
                    job_id=job_a.id,
                    profile_version_id=profile_a.id,
                    eligibility="pass",
                    eligibility_reasons=["explicit remote-country evidence"],
                    fit_score=80,
                    fit_reasons=["selected role"],
                )
                await repo.add_material(
                    kind="cover_letter",
                    title="Draft A",
                    content="workspace A material",
                    match_id=match_a.id,
                )
                scrape_a = await WorkspaceScrapeRepository(
                    session, workspace_a.id
                ).create_run(profile_version_id=profile_a.id, source_results=[])
                scrape_a.status = "completed"
                scrape_a.evaluation_run_id = run_a.id
                session.add(_cv(workspace_a.id))
                session.add_all(_automation_rows(workspace_a.id, job_a.id))
            async with runtime_database.transaction(workspace_b.id) as session:
                await WorkspaceProfileRepository(session, workspace_b.id).create_version(
                    {"profession": "sales"}
                )
                await WorkspaceIntegrationRepository(session, workspace_b.id).upsert(
                    provider="groq", vault_secret_ref=f"vault://{role_suffix}/b"
                )
                repo = WorkspaceRecordsRepository(session, workspace_b.id)
                job_b = await repo.add_job(
                    title="Sales manager",
                    company="Company B",
                    url=None,
                    description=None,
                    facts={"is_remote": None},
                )
                profile_b = await WorkspaceProfileRepository(session, workspace_b.id).latest()
                run_b = await repo.create_run(profile_version_id=profile_b.id)
                match_b = await repo.add_match(
                    run_id=run_b.id,
                    job_id=job_b.id,
                    profile_version_id=profile_b.id,
                    eligibility="unknown",
                    eligibility_reasons=["work arrangement missing"],
                    fit_score=0,
                    fit_reasons=["no evidence"],
                )
                await repo.add_material(
                    kind="interview_notes",
                    title="Notes B",
                    content="workspace B material",
                    match_id=match_b.id,
                )
                scrape_b = await WorkspaceScrapeRepository(
                    session, workspace_b.id
                ).create_run(profile_version_id=profile_b.id, source_results=[])
                scrape_b.status = "completed"
                scrape_b.evaluation_run_id = run_b.id
                session.add(_cv(workspace_b.id))
                session.add_all(_automation_rows(workspace_b.id, job_b.id))

            async with runtime_database.transaction(workspace_a.id) as session:
                profiles = list(await session.scalars(select(ProfileVersion)))
                integrations = list(await session.scalars(select(WorkspaceIntegration)))
                outbox_items = list(await session.scalars(select(LifecycleEmailOutbox)))
                jobs = list(await session.scalars(select(JobObservation)))
                runs = list(await session.scalars(select(EvaluationRun)))
                matches = list(await session.scalars(select(MatchEvidence)))
                materials = list(await session.scalars(select(MaterialRecord)))
                scrape_runs = list(await session.scalars(select(WorkspaceScrapeRun)))
                assert [record.workspace_id for record in profiles] == [workspace_a.id]
                assert [record.workspace_id for record in integrations] == [workspace_a.id]
                assert [record.workspace_id for record in outbox_items] == [workspace_a.id]
                assert [record.workspace_id for record in jobs] == [workspace_a.id]
                assert [record.workspace_id for record in runs] == [workspace_a.id]
                assert [record.workspace_id for record in matches] == [workspace_a.id]
                assert [record.workspace_id for record in materials] == [workspace_a.id]
                assert [record.workspace_id for record in scrape_runs] == [workspace_a.id]
                cvs = list(await session.scalars(select(UserCV)))
                assert [record.workspace_id for record in cvs] == [workspace_a.id]
                for model in AUTOMATION_MODELS:
                    rows = list(await session.scalars(select(model)))
                    assert [record.workspace_id for record in rows] == [workspace_a.id]

                visible_profile = await session.scalar(
                    select(ProfileVersion).where(ProfileVersion.workspace_id == workspace_b.id)
                )
                visible_integration = await session.scalar(
                    select(WorkspaceIntegration).where(
                        WorkspaceIntegration.workspace_id == workspace_b.id
                    )
                )
                visible_outbox = await session.scalar(
                    select(LifecycleEmailOutbox).where(
                        LifecycleEmailOutbox.workspace_id == workspace_b.id
                    )
                )
                visible_job = await session.scalar(
                    select(JobObservation).where(JobObservation.workspace_id == workspace_b.id)
                )
                visible_run = await session.scalar(
                    select(EvaluationRun).where(EvaluationRun.workspace_id == workspace_b.id)
                )
                visible_match = await session.scalar(
                    select(MatchEvidence).where(MatchEvidence.workspace_id == workspace_b.id)
                )
                visible_material = await session.scalar(
                    select(MaterialRecord).where(MaterialRecord.workspace_id == workspace_b.id)
                )
                visible_scrape_run = await session.scalar(
                    select(WorkspaceScrapeRun).where(
                        WorkspaceScrapeRun.workspace_id == workspace_b.id
                    )
                )
                assert visible_profile is None
                assert visible_integration is None
                assert visible_outbox is None
                assert visible_job is None
                assert visible_run is None
                assert visible_match is None
                assert visible_material is None
                assert visible_scrape_run is None

                affected = await session.execute(
                    update(ProfileVersion)
                    .where(ProfileVersion.workspace_id == workspace_b.id)
                    .values(policy_json='{"profession":"tampered"}')
                )
                assert affected.rowcount == 0
                affected = await session.execute(
                    update(JobObservation)
                    .where(JobObservation.workspace_id == workspace_b.id)
                    .values(title="tampered")
                )
                assert affected.rowcount == 0
                affected = await session.execute(
                    update(EvaluationRun)
                    .where(EvaluationRun.workspace_id == workspace_b.id)
                    .values(status="failed")
                )
                assert affected.rowcount == 0
                affected = await session.execute(
                    update(MatchEvidence)
                    .where(MatchEvidence.workspace_id == workspace_b.id)
                    .values(fit_score=0)
                )
                assert affected.rowcount == 0
                affected = await session.execute(
                    update(MaterialRecord)
                    .where(MaterialRecord.workspace_id == workspace_b.id)
                    .values(content="tampered")
                )
                assert affected.rowcount == 0
                affected = await session.execute(
                    update(WorkspaceScrapeRun)
                    .where(WorkspaceScrapeRun.workspace_id == workspace_b.id)
                    .values(error_code="tampered")
                )
                assert affected.rowcount == 0
                affected = await session.execute(
                    update(UserCV)
                    .where(UserCV.workspace_id == workspace_b.id)
                    .values(extracted_text="tampered")
                )
                assert affected.rowcount == 0
                for model, values in (
                    (WorkspaceAutomation, {"auto_apply_enabled": True}),
                    (JobApplication, {"stage": "offer"}),
                    (ApplyAttempt, {"status": "cancelled"}),
                    (JobCheck, {"state": "open"}),
                ):
                    affected = await session.execute(
                        update(model).where(model.workspace_id == workspace_b.id).values(**values)
                    )
                    assert affected.rowcount == 0
                for model in (
                    *AUTOMATION_MODELS,
                    UserCV,
                    JobObservation,
                    EvaluationRun,
                    MatchEvidence,
                    MaterialRecord,
                    WorkspaceScrapeRun,
                ):
                    affected = await session.execute(
                        delete(model).where(model.workspace_id == workspace_b.id)
                    )
                    assert affected.rowcount == 0
                affected = await session.execute(
                    delete(WorkspaceIntegration).where(
                        WorkspaceIntegration.workspace_id == workspace_b.id
                    )
                )
                assert affected.rowcount == 0
                affected = await session.execute(
                    delete(LifecycleEmailOutbox).where(
                        LifecycleEmailOutbox.workspace_id == workspace_b.id
                    )
                )
                assert affected.rowcount == 0

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction(workspace_a.id) as session:
                    session.add(
                        ProfileVersion(
                            workspace_id=workspace_b.id,
                            version=99,
                            policy_json='{"profession":"sales"}',
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction(workspace_a.id) as session:
                    session.add(
                        WorkspaceScrapeRun(
                            workspace_id=workspace_b.id,
                            profile_version_id=profile_b.id,
                            status="completed",
                            source_results_json="[]",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction(workspace_a.id) as session:
                    session.add(
                        WorkspaceIntegration(
                            workspace_id=workspace_b.id,
                            provider="mistral",
                            vault_secret_ref=f"vault://{role_suffix}/b",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction() as session:
                    session.add(
                        WorkspaceScrapeRun(
                            workspace_id=workspace_a.id,
                            profile_version_id=profile_a.id,
                            status="completed",
                            source_results_json="[]",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction(workspace_a.id) as session:
                    session.add(
                        LifecycleEmailOutbox(
                            account_id=_account_a.id,
                            workspace_id=workspace_b.id,
                            purpose="verify_email",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction(workspace_a.id) as session:
                    session.add(
                        JobObservation(
                            workspace_id=workspace_b.id,
                            title="cross-tenant",
                            company="Company B",
                            facts_json="{}",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction(workspace_a.id) as session:
                    session.add(
                        EvaluationRun(
                            workspace_id=workspace_b.id,
                            profile_version_id=profile_b.id,
                            status="running",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction(workspace_a.id) as session:
                    session.add(
                        MatchEvidence(
                            workspace_id=workspace_b.id,
                            run_id=run_b.id,
                            job_id=job_b.id,
                            profile_version_id=profile_b.id,
                            eligibility="unknown",
                            eligibility_reasons_json="[]",
                            fit_score=0,
                            fit_reasons_json="[]",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction(workspace_a.id) as session:
                    session.add(
                        MaterialRecord(
                            workspace_id=workspace_b.id,
                            kind="cover_letter",
                            title="cross-tenant",
                            content="must fail",
                            match_id=match_b.id,
                        )
                    )
                    await session.flush()

            # Another workspace's context, then no context at all.
            for context_id in (workspace_b.id, None):
                with pytest.raises(DBAPIError, match="row-level security"):
                    async with runtime_database.transaction(context_id) as session:
                        session.add(_cv(workspace_a.id))
                        await session.flush()
                # The policy is checked before the unique keys, so A's rows can stay.
                for index in range(len(AUTOMATION_MODELS)):
                    with pytest.raises(DBAPIError, match="row-level security"):
                        async with runtime_database.transaction(context_id) as session:
                            session.add(_automation_rows(workspace_a.id, job_a.id)[index])
                            await session.flush()

            # A row in A's workspace cannot point at B's job either.
            for model, extra in (
                (JobApplication, {}), (ApplyAttempt, {"posting_key": "other"}), (JobCheck, {}),
            ):
                with pytest.raises(DBAPIError, match="foreign key"):
                    async with runtime_database.transaction(workspace_a.id) as session:
                        session.add(model(workspace_id=workspace_a.id, job_id=job_b.id, **extra))
                        await session.flush()

            async with runtime_database.transaction() as session:
                context = await session.scalar(
                    text("SELECT current_setting('app.workspace_id', true)")
                )
                assert context in (None, "")
                assert list(await session.scalars(select(ProfileVersion))) == []
                assert list(await session.scalars(select(WorkspaceIntegration))) == []
                assert list(await session.scalars(select(LifecycleEmailOutbox))) == []
                assert list(await session.scalars(select(JobObservation))) == []
                assert list(await session.scalars(select(EvaluationRun))) == []
                assert list(await session.scalars(select(MatchEvidence))) == []
                assert list(await session.scalars(select(MaterialRecord))) == []
                assert list(await session.scalars(select(WorkspaceScrapeRun))) == []
                assert list(await session.scalars(select(UserCV))) == []
                for model in AUTOMATION_MODELS:
                    assert list(await session.scalars(select(model))) == []

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction() as session:
                    session.add(
                        ProfileVersion(
                            workspace_id=workspace_a.id,
                            version=99,
                            policy_json='{"profession":"marketing"}',
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction() as session:
                    session.add(
                        JobObservation(
                            workspace_id=workspace_a.id,
                            title="no-context",
                            company="Company A",
                            facts_json="{}",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction() as session:
                    session.add(
                        EvaluationRun(
                            workspace_id=workspace_a.id,
                            profile_version_id=profile_a.id,
                            status="running",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction() as session:
                    session.add(
                        MatchEvidence(
                            workspace_id=workspace_a.id,
                            run_id=run_a.id,
                            job_id=job_a.id,
                            profile_version_id=profile_a.id,
                            eligibility="pass",
                            eligibility_reasons_json="[]",
                            fit_score=1,
                            fit_reasons_json="[]",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction() as session:
                    session.add(
                        MaterialRecord(
                            workspace_id=workspace_a.id,
                            kind="interview_notes",
                            title="no-context",
                            content="must fail",
                        )
                    )
                    await session.flush()

            with pytest.raises(DBAPIError):
                async with runtime_database.transaction() as session:
                    session.add(
                        WorkspaceScrapeRun(
                            workspace_id=workspace_a.id,
                            profile_version_id=profile_a.id,
                            status="completed",
                            source_results_json="[]",
                        )
                    )
                    await session.flush()

            async with runtime_database.transaction(workspace_b.id) as session:
                own_profile = await session.scalar(select(ProfileVersion))
                own_integration = await session.scalar(select(WorkspaceIntegration))
                own_outbox = await session.scalar(select(LifecycleEmailOutbox))
                own_job = await session.scalar(select(JobObservation))
                own_run = await session.scalar(select(EvaluationRun))
                own_match = await session.scalar(select(MatchEvidence))
                own_material = await session.scalar(select(MaterialRecord))
                own_scrape_run = await session.scalar(select(WorkspaceScrapeRun))
                assert own_profile is not None and own_profile.workspace_id == workspace_b.id
                assert own_integration is not None and own_integration.workspace_id == workspace_b.id
                assert own_outbox is not None and own_outbox.workspace_id == workspace_b.id
                assert own_job is not None and own_job.workspace_id == workspace_b.id
                assert own_run is not None and own_run.workspace_id == workspace_b.id
                assert own_match is not None and own_match.workspace_id == workspace_b.id
                assert own_material is not None and own_material.workspace_id == workspace_b.id
                assert own_scrape_run is not None and own_scrape_run.workspace_id == workspace_b.id

            async with runtime_database.transaction() as session:
                role = (
                    await session.execute(
                        text(
                            "SELECT r.rolsuper, r.rolbypassrls "
                            "FROM pg_roles AS r WHERE r.rolname = current_user"
                        )
                    )
                ).one()
                assert role.rolsuper is False
                assert role.rolbypassrls is False

                policies = (
                    await session.execute(
                        text(
                            """
                            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                                   pg_get_userbyid(c.relowner) AS table_owner
                            FROM pg_class AS c
                            JOIN pg_namespace AS n ON n.oid = c.relnamespace
                            WHERE n.nspname = 'public'
                              AND c.relname IN (
                                  'profile_versions',
                                  'workspace_integrations',
                                  'lifecycle_email_outbox',
                                  'job_observations',
                                  'evaluation_runs',
                                  'match_evidence',
                                  'material_records',
                                  'workspace_scrape_runs',
                                  'user_cvs',
                                  'workspace_automation',
                                  'job_applications',
                                  'apply_attempts',
                                  'job_checks'
                              )
                            """
                        )
                    )
                ).all()
                assert {row.relname for row in policies} == {
                    "profile_versions",
                    "workspace_integrations",
                    "lifecycle_email_outbox",
                    "job_observations",
                    "evaluation_runs",
                    "match_evidence",
                    "material_records",
                    "workspace_scrape_runs",
                    "user_cvs",
                    "workspace_automation",
                    "job_applications",
                    "apply_attempts",
                    "job_checks",
                }
                assert all(row.relrowsecurity and row.relforcerowsecurity for row in policies)
                assert all(row.table_owner != role_name for row in policies)
        finally:
            if runtime_database is not None:
                await runtime_database.dispose()
            async with admin_engine.begin() as connection:
                if workspace_a is not None or workspace_b is not None:
                    # Snapshot triggers reject deletes and RESTRICT keys block the
                    # workspace cascade, so clear the fixture rows child-first.
                    snapshots = ("match_evidence", "job_observations", "profile_versions")
                    for table in snapshots:
                        await connection.exec_driver_sql(
                            f"ALTER TABLE {table} DISABLE TRIGGER {table}_immutable"
                        )
                    for table in (
                        "job_checks",
                        "apply_attempts",
                        "job_applications",
                        "material_records",
                        "match_evidence",
                        "workspace_scrape_runs",
                        "evaluation_runs",
                        "job_observations",
                        "profile_versions",
                    ):
                        await connection.execute(
                            text(f"DELETE FROM {table} WHERE workspace_id = ANY(:ids)"),
                            {"ids": [w.id for w in (workspace_a, workspace_b) if w]},
                        )
                    for table in snapshots:
                        await connection.exec_driver_sql(
                            f"ALTER TABLE {table} ENABLE TRIGGER {table}_immutable"
                        )
                    await connection.execute(
                        text(
                            "DELETE FROM workspaces WHERE account_id IN "
                            "(SELECT id FROM user_accounts WHERE email IN (:email_a, :email_b))"
                        ),
                        {
                            "email_a": f"{role_suffix}-a@example.test",
                            "email_b": f"{role_suffix}-b@example.test",
                        },
                    )
                    await connection.execute(
                        text(
                            "DELETE FROM user_accounts "
                            "WHERE email IN (:email_a, :email_b)"
                        ),
                        {
                            "email_a": f"{role_suffix}-a@example.test",
                            "email_b": f"{role_suffix}-b@example.test",
                        },
                    )
                if role_created:
                    await connection.exec_driver_sql(f"DROP OWNED BY {role_name}")
                    await connection.exec_driver_sql(f"DROP ROLE {role_name}")
            await admin_engine.dispose()

    asyncio.run(scenario())


def test_signup_and_worker_run_with_a_restricted_role(monkeypatch):
    """The app itself, not only its tables, must work when RLS applies to it."""
    import httpx

    import user_worker
    from api.app import create_app
    from api.user_product.email import get_lifecycle_email_sender
    from api.user_product.deps import get_user_database

    monkeypatch.delenv("USER_AUTO_APPLY_ENABLED", raising=False)
    suffix = uuid.uuid4().hex
    role, password, email = f"up_app_{suffix}", uuid.uuid4().hex, f"{suffix}@example.com"
    sent = []

    class Sender:
        async def send_verification(self, *, email, raw_token):
            sent.append(("verify", email))

        async def send_password_reset(self, *, email, raw_token):
            sent.append(("reset", email))

    async def scenario():
        admin = create_async_engine(ADMIN_URL)
        runtime = None
        try:
            async with admin.begin() as connection:
                await connection.exec_driver_sql(
                    f"CREATE ROLE {role} LOGIN PASSWORD '{password}' NOSUPERUSER NOBYPASSRLS"
                )
                await connection.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {role}")
                await connection.exec_driver_sql(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}"
                )
            url = make_url(ADMIN_URL).set(username=role, password=password)
            runtime = UserDatabase(url.render_as_string(hide_password=False))
            app = create_app()
            app.dependency_overrides[get_user_database] = lambda: runtime
            app.dependency_overrides[get_lifecycle_email_sender] = Sender
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as client:
                signup = await client.post(
                    "/api/user/v1/auth/signup", json={"email": email, "password": "Test-pass-12345"}
                )
                assert signup.status_code == 202, signup.text
                reset = await client.post("/api/user/v1/auth/password-reset", json={"email": email})
                assert reset.status_code == 202, reset.text
            assert sent == [("verify", email), ("reset", email)]
            await user_worker.run_once(runtime, sender=Sender(), adapters={})
        finally:
            if runtime is not None:
                await runtime.dispose()
            async with admin.begin() as connection:
                for statement in (
                    "DELETE FROM workspaces WHERE account_id IN "
                    "(SELECT id FROM user_accounts WHERE email = :email)",
                    "DELETE FROM user_accounts WHERE email = :email",
                ):
                    await connection.execute(text(statement), {"email": email})
                await connection.exec_driver_sql(f"DROP OWNED BY {role}")
                await connection.exec_driver_sql(f"DROP ROLE {role}")
            await admin.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("attributes", ["SUPERUSER", "NOSUPERUSER BYPASSRLS"])
def test_a_login_that_ignores_row_security_is_refused(attributes):
    role, password = f"up_open_{uuid.uuid4().hex}", uuid.uuid4().hex

    async def scenario():
        admin = create_async_engine(ADMIN_URL)
        database = UserDatabase(
            make_url(ADMIN_URL).set(username=role, password=password)
            .render_as_string(hide_password=False))
        try:
            async with admin.begin() as connection:
                await connection.exec_driver_sql(
                    f"CREATE ROLE {role} LOGIN PASSWORD '{password}' {attributes}")
            for _ in range(2):  # refused every time, not only at the first connection
                with pytest.raises(UserDatabaseUnavailable, match="workspace isolation"):
                    async with database.transaction():
                        raise AssertionError("no query may run")
        finally:
            await database.dispose()
            async with admin.begin() as connection:
                await connection.exec_driver_sql(f"DROP ROLE IF EXISTS {role}")
            await admin.dispose()

    asyncio.run(scenario())
