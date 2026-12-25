"""Data download and account deletion, on SQLite and on PostgreSQL with forced RLS.

PostgreSQL matters here: its snapshot triggers and RESTRICT keys can refuse a
delete that SQLite allows. It runs when USER_PRODUCT_TEST_ADMIN_URL is set.
"""

import asyncio
import io
import json
import os
import tempfile
import threading
import time
import types
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import user_worker
from api.routers import user_account, user_auth
from api.user_product import account_data, cv_files
from api.user_product.accounts import create_account_workspace
from api.user_product.auth import hash_password, issue_account_token, issue_session
from api.user_product.database import UserDatabase
from api.user_product.email_outbox import enqueue_lifecycle_email
from api.user_product.integrations import WorkspaceIntegrationRepository
from api.user_product.models import (
    Account, ApplyAttempt, Base, JobApplication, JobCheck, JobObservation, UserCV,
    Workspace, WorkspaceAutomation, utc_now,
)
from api.user_product.profiles import WorkspaceProfileRepository
from api.user_product.records import WorkspaceRecordsRepository, WorkspaceScrapeRepository

ADMIN_URL = os.getenv("USER_PRODUCT_TEST_ADMIN_URL")
URL = "/api/user/v1/account"
PASSWORD = "correct-horse-battery"
PASSWORD_HASH = hash_password(PASSWORD)
TENANT_TABLES = [table for table in Base.metadata.sorted_tables if "workspace_id" in table.c]


async def _fill(database, email):
    """Put at least one row in every table for one new user, and a CV on disk."""
    async with database.transaction() as session:
        account, workspace = await create_account_workspace(
            session, email=email, password_hash=PASSWORD_HASH)
        account.is_email_verified = True
        raw, _ = await issue_session(session, account=account, workspace=workspace)
        await issue_account_token(
            session, account_id=account.id, workspace_id=workspace.id,
            purpose="reset_password", ttl_hours=1)
    space = workspace.id
    key = f"{space}/{uuid.uuid4()}.pdf"
    cv_files.store(key, f"%PDF {email}".encode())
    async with database.transaction(space) as session:
        await enqueue_lifecycle_email(
            session, account_id=account.id, workspace_id=space, purpose="verify_email")
        await WorkspaceIntegrationRepository(session, space).upsert(
            provider="groq", vault_secret_ref="enc:v1:CIPHERTEXT")
        profile = await WorkspaceProfileRepository(session, space).create_version({"owner": email})
        repo = WorkspaceRecordsRepository(session, space)
        job = await repo.add_job(title="Seller", company="Acme", url=None, description=None, facts={})
        run = await repo.create_run(profile_version_id=profile.id)
        match = await repo.add_match(
            run_id=run.id, job_id=job.id, profile_version_id=profile.id, eligibility="pass",
            eligibility_reasons=[], fit_score=80, fit_reasons=[])
        await repo.add_material(kind="resume", title="Draft", content="text", match_id=match.id)
        scrape = await WorkspaceScrapeRepository(session, space).create_run(
            profile_version_id=profile.id, source_results=[])
        scrape.status, scrape.evaluation_run_id = "completed", run.id
        session.add_all([
            UserCV(workspace_id=space, filename="../My CV.pdf", object_storage_key=key,
                   content_type="application/pdf", size_bytes=4, extracted_text=f"CV of {email}"),
            WorkspaceAutomation(workspace_id=space, answers_json='{"notice": "30 days"}'),
            JobApplication(workspace_id=space, job_id=job.id, notes="call back"),
            ApplyAttempt(workspace_id=space, job_id=job.id, posting_key="p", claim_id="CLAIM",
                         approved_json='{"cover_letter": "approved"}', sent_json='{"cv_name": "cv.pdf"}'),
            JobCheck(workspace_id=space, job_id=job.id, state="open"),
        ])
    return types.SimpleNamespace(
        email=email, account=account.id, space=space, raw=raw, cv=cv_files.path_for(key), job=job.id)


@pytest.fixture(params=["sqlite", "postgresql"])
def world(request, tmp_path, monkeypatch):
    monkeypatch.setenv("USER_CV_DIR", str(tmp_path / "cvs"))
    for name in ("_export_limiter", "_delete_limiter"):
        getattr(user_account, name).reset()
    admin = role = None
    if request.param == "postgresql":
        if not ADMIN_URL:
            pytest.skip("USER_PRODUCT_TEST_ADMIN_URL is not configured")
        role, secret = f"up_acct_{uuid.uuid4().hex}", uuid.uuid4().hex
        admin = create_async_engine(ADMIN_URL, poolclass=NullPool)
        url = make_url(ADMIN_URL).set(username=role, password=secret).render_as_string(hide_password=False)
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'u.db'}"
    database = UserDatabase(url)
    # Each test client request runs in its own event loop.
    asyncio.run(database.dispose())
    database.engine = create_async_engine(url, poolclass=NullPool, hide_parameters=True)
    database.sessions.configure(bind=database.engine)

    async def setup():
        if admin is None:
            async with database.engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
        else:
            async with admin.begin() as connection:
                for statement in (
                    f"CREATE ROLE {role} LOGIN PASSWORD '{secret}' NOSUPERUSER NOBYPASSRLS",
                    f"GRANT USAGE ON SCHEMA public TO {role}",
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}",
                ):
                    await connection.exec_driver_sql(statement)
        return [await _fill(database, f"{uuid.uuid4().hex}@example.test") for _ in range(2)]

    app = FastAPI()
    app.state.user_product_database = database
    app.include_router(user_account.router)
    app.include_router(user_auth.router)
    users = asyncio.run(setup())

    def client(user):
        made = TestClient(app, raise_server_exceptions=False)
        made.cookies.set("rja_user_session", user.raw)
        made.cookies.set("rja_user_csrf", "t")
        made.headers["X-CSRF-Token"] = "t"
        return made

    def counts(user):
        async def read():
            async with (admin or database.engine).connect() as connection:
                found = {
                    table.name: await connection.scalar(
                        select(func.count()).select_from(table).where(table.c.workspace_id == user.space))
                    for table in TENANT_TABLES
                }
                found["user_accounts"] = await connection.scalar(
                    select(func.count()).select_from(Account).where(Account.id == user.account))
                return found
        return asyncio.run(read())

    yield types.SimpleNamespace(
        a=users[0], b=users[1], client=client, counts=counts, database=database, kind=request.param)

    async def cleanup():
        if admin is not None:
            for user in users:
                async with database.transaction(user.space) as session:
                    await session.execute(update(ApplyAttempt).where(
                        ApplyAttempt.workspace_id == user.space).values(lease_expires_at=None))
                    await account_data.delete_account(
                        session, account_id=user.account, workspace_id=user.space)
            async with admin.begin() as connection:
                await connection.exec_driver_sql(f"DROP OWNED BY {role}")
                await connection.exec_driver_sql(f"DROP ROLE {role}")
            await admin.dispose()
        await database.dispose()
    asyncio.run(cleanup())


def test_every_table_is_either_in_the_download_or_left_out_on_purpose():
    exported = {model.__tablename__ for model in account_data.EXPORTED.values()}
    assert exported | account_data.NOT_EXPORTED == {table.name for table in TENANT_TABLES}
    assert not exported & account_data.NOT_EXPORTED


def test_download_holds_this_users_data_and_no_secrets(world):
    response = world.client(world.a).post(f"{URL}/export")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert sorted(archive.namelist()) == ["cvs/01 My CV.pdf", "data.json"]
    assert archive.read("cvs/01 My CV.pdf") == f"%PDF {world.a.email}".encode()
    raw = archive.read("data.json").decode()
    data = json.loads(raw)
    assert data["account"]["email"] == world.a.email
    assert all(data[section] for section in account_data.EXPORTED)
    assert data["profile_versions"][0]["policy"] == {"owner": world.a.email}
    assert data["automation"][0]["answers"] == {"notice": "30 days"}
    assert data["automation"][0]["review_before_send"] is False
    assert data["applications"][0]["approved"] == {"cover_letter": "approved"}
    assert data["applications"][0]["sent"] == {"cv_name": "cv.pdf"}
    for private in (world.b.email, world.b.space, "CIPHERTEXT", "CLAIM", "argon2", "token_hash"):
        assert private not in raw


def test_download_survives_a_missing_cv_file(world):
    world.a.cv.unlink()
    archive = zipfile.ZipFile(io.BytesIO(world.client(world.a).post(f"{URL}/export").content))
    assert archive.namelist() == ["data.json"]
    assert json.loads(archive.read("data.json"))["cvs"][0]["file"] is None


def test_deletion_removes_everything_of_one_user_and_nothing_of_another(world):
    before = world.counts(world.b)
    assert all(world.counts(world.a).values()) and all(before.values())
    client = world.client(world.a)
    response = client.post(f"{URL}/delete", json={"password": PASSWORD})
    assert response.status_code == 204, response.text
    assert 'rja_user_session=""' in response.headers["set-cookie"]
    assert not any(world.counts(world.a).values())
    assert not world.a.cv.parent.exists()
    assert world.counts(world.b) == before and world.b.cv.exists()
    assert world.client(world.a).post(f"{URL}/export").status_code == 401


def test_deletion_needs_the_password_csrf_and_a_session(world):
    before = world.counts(world.a)
    client = world.client(world.a)
    assert client.post(f"{URL}/delete", json={"password": "wrong"}).status_code == 403
    assert client.post(f"{URL}/delete", json={}).status_code == 422
    client.headers["X-CSRF-Token"] = "other"
    for path in ("delete", "export"):
        assert client.post(f"{URL}/{path}", json={"password": PASSWORD}).status_code == 403
    client.cookies.clear()
    assert client.post(f"{URL}/delete", json={"password": PASSWORD}).status_code in (401, 403)
    assert world.counts(world.a) == before and world.a.cv.exists()


def test_password_guessing_is_limited(world):
    client = world.client(world.a)
    codes = [client.post(f"{URL}/delete", json={"password": "wrong"}).status_code for _ in range(6)]
    assert codes == [403] * 5 + [429]
    assert client.post(f"{URL}/delete", json={"password": PASSWORD}).status_code == 429


def test_nothing_is_deleted_when_a_file_cannot_be_removed(world, monkeypatch):
    before = world.counts(world.a)

    def locked(workspace_id):
        raise PermissionError("in use")
    monkeypatch.setattr(cv_files, "set_aside", locked)
    response = world.client(world.a).post(f"{URL}/delete", json={"password": PASSWORD})
    assert response.status_code == 503 and "try again" in response.json()["detail"].lower()
    assert world.counts(world.a) == before


def test_saved_evidence_stays_immutable_outside_account_deletion(world):
    if world.kind != "postgresql":
        pytest.skip("the trigger exists only in PostgreSQL")

    async def attempt(flag, statement):
        async with world.database.transaction(world.a.space) as session:
            if flag:
                await session.execute(
                    text("SELECT set_config('app.delete_workspace', :id, true)"), {"id": flag})
            await session.execute(statement)

    owned = JobObservation.workspace_id == world.a.space
    for flag, statement in (
        (None, delete(JobObservation).where(owned)),
        (world.b.space, delete(JobObservation).where(owned)),
        (world.a.space, update(JobObservation).where(owned).values(title="changed")),
    ):
        with pytest.raises(DBAPIError, match="immutable"):
            asyncio.run(attempt(flag, statement))


def _login(world):
    return world.client(world.a).post(
        "/api/user/v1/auth/login", json={"email": world.a.email, "password": PASSWORD})


def test_sign_in_during_deletion_is_refused_normally(world, monkeypatch):
    if world.kind != "postgresql":
        pytest.skip("SQLite has one writer at a time")
    seen = []
    login = threading.Thread(target=lambda: seen.append(_login(world).status_code))
    set_aside = cv_files.set_aside

    def start_login_first(workspace_id):
        login.start()
        login.join(1.5)  # it now waits for the rows being deleted
        return set_aside(workspace_id)
    monkeypatch.setattr(cv_files, "set_aside", start_login_first)
    assert world.client(world.a).post(f"{URL}/delete", json={"password": PASSWORD}).status_code == 204
    login.join(20)
    assert seen == [401]
    assert not any(world.counts(world.a).values())


def test_deletion_waits_for_a_sign_in_instead_of_deadlocking(world):
    if world.kind != "postgresql":
        pytest.skip("SQLite has one writer at a time")

    async def race():
        async def remove():
            async with world.database.transaction(world.a.space) as session:
                await account_data.delete_account(
                    session, account_id=world.a.account, workspace_id=world.a.space)
        # The locks a new session row takes, in the order PostgreSQL takes them.
        async with world.database.transaction(world.a.space) as session:
            await session.execute(select(Account.id).where(
                Account.id == world.a.account).with_for_update(read=True, key_share=True))
            deletion = asyncio.create_task(remove())
            await asyncio.sleep(1)
            await session.execute(select(Workspace.id).where(
                Workspace.id == world.a.space).with_for_update(read=True, key_share=True))
        await deletion
    asyncio.run(race())
    assert not any(world.counts(world.a).values())


def test_files_come_back_when_the_last_database_step_fails(world, monkeypatch):
    before = world.counts(world.a)
    set_aside = cv_files.set_aside

    def move_then_fail(database, identity, password, original=user_account._delete):
        class Failing:
            def transaction(self, workspace_id):
                inner = database.transaction(workspace_id)

                class Transaction:
                    async def __aenter__(self):
                        return await inner.__aenter__()

                    async def __aexit__(self, *exc):
                        error = ConnectionError("lost before commit")
                        await inner.__aexit__(type(error), error, None)
                        raise error
                return Transaction()
        return original(Failing(), identity, password)
    moved = []
    monkeypatch.setattr(cv_files, "set_aside", lambda space: moved.append(set_aside(space)) or moved[-1])
    monkeypatch.setattr(user_account, "_delete", move_then_fail)
    response = world.client(world.a).post(f"{URL}/delete", json={"password": PASSWORD})
    assert response.status_code == 503 and moved
    assert world.a.cv.exists() and world.counts(world.a) == before


@pytest.mark.parametrize(("minutes", "code"), [(5, 409), (-5, 204)])
def test_deletion_waits_for_an_application_being_sent(world, minutes, code):
    async def sending():
        async with world.database.transaction(world.a.space) as session:
            await session.execute(update(ApplyAttempt).where(
                ApplyAttempt.workspace_id == world.a.space
            ).values(status="submitting", lease_expires_at=utc_now() + timedelta(minutes=minutes)))
    asyncio.run(sending())
    response = world.client(world.a).post(f"{URL}/delete", json={"password": PASSWORD})
    assert response.status_code == code
    assert world.a.cv.exists() is (code == 409)
    minutes = -5  # let the fixture delete this account
    asyncio.run(sending())


def test_downloads_are_not_left_on_disk(world):
    old = Path(tempfile.gettempdir()) / f"rja-export-{uuid.uuid4().hex}.zip"
    old.write_bytes(b"left behind")
    os.utime(old, (time.time() - 7200,) * 2)
    client = world.client(world.a)
    assert client.post(f"{URL}/export", headers={"Range": "bytes=9-1"}).status_code == 400
    before = set(old.parent.glob("rja-export-*.zip"))
    assert client.post(f"{URL}/export").status_code == 200
    assert not old.exists()
    assert set(old.parent.glob("rja-export-*.zip")) <= before


def test_worker_settles_a_deletion_that_was_stopped(world, monkeypatch):
    monkeypatch.setattr(cv_files.time, "time", lambda now=time.time: now() - 7200)
    cv_files.set_aside(world.a.space)          # its account still exists
    gone = f"{uuid.uuid4()}"
    cv_files.store(f"{gone}/x.pdf", b"%PDF")
    left = cv_files.set_aside(gone)            # its account does not
    monkeypatch.undo()
    monkeypatch.setenv("USER_CV_DIR", str(world.a.cv.parents[1]))
    asyncio.run(user_worker.finish_deletions(world.database))
    assert world.a.cv.exists() and not left.exists()


@pytest.mark.parametrize(("deadlocks", "code"), [(1, 204), (2, 500)])
def test_a_deadlock_is_retried_once(world, monkeypatch, deadlocks, code):
    real, calls = account_data.delete_account, []

    async def busy(session, **ids):
        calls.append(1)
        if len(calls) <= deadlocks:
            error = Exception("deadlock detected")
            error.sqlstate = "40P01"
            raise DBAPIError("DELETE", {}, error)
        await real(session, **ids)
    monkeypatch.setattr(account_data, "delete_account", busy)
    response = world.client(world.a).post(f"{URL}/delete", json={"password": PASSWORD})
    monkeypatch.undo()
    assert response.status_code == code and len(calls) == 2
    if code == 500:
        assert all(world.counts(world.a).values())
