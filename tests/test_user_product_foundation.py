"""Contract tests for the first isolated user-product persistence slice.

SQLite is used only as a deterministic SQLAlchemy test harness.  Production
configuration rejects it and the PostgreSQL migration supplies the RLS policy.
"""

import asyncio
from pathlib import Path

import pytest

from api.user_product.accounts import create_account_workspace
from api.user_product.auth import (
    InvalidAccountToken,
    VERIFY_EMAIL,
    issue_account_token,
    issue_session,
    resolve_session,
    revoke_account_sessions,
    verify_email,
)
from api.user_product.database import UserDatabase, UserProductConfigurationError, production_database_url
from api.user_product.models import Base
from api.user_product.profiles import WorkspaceProfileRepository


def test_production_database_requires_async_postgres(monkeypatch):
    monkeypatch.delenv("USER_DATABASE_URL", raising=False)
    with pytest.raises(UserProductConfigurationError, match="USER_DATABASE_URL"):
        production_database_url()

    monkeypatch.setenv("USER_DATABASE_URL", "sqlite+aiosqlite:///not-allowed.db")
    with pytest.raises(UserProductConfigurationError, match="postgresql\\+asyncpg"):
        production_database_url()


def test_workspace_profile_versions_are_isolated(tmp_path):
    async def scenario():
        database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'user_product.db'}")
        try:
            async with database.engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

            async with database.transaction() as session:
                _account_a, workspace_a = await create_account_workspace(
                    session, email="a@example.test", password_hash="argon2-a"
                )
                _account_b, workspace_b = await create_account_workspace(
                    session, email="b@example.test", password_hash="argon2-b"
                )

            async with database.transaction(workspace_a.id) as session:
                profiles_a = WorkspaceProfileRepository(session, workspace_a.id)
                first = await profiles_a.create_version({"professions": ["marketing"]})
                second = await profiles_a.create_version({"professions": ["sales"]})
                assert (first.version, second.version) == (1, 2)

            async with database.transaction(workspace_b.id) as session:
                profiles_b = WorkspaceProfileRepository(session, workspace_b.id)
                own = await profiles_b.create_version({"professions": ["software_it"]})
                assert own.version == 1
                assert await profiles_b.latest() == own

            async with database.transaction(workspace_a.id) as session:
                latest = await WorkspaceProfileRepository(session, workspace_a.id).latest()
                assert latest is not None
                assert latest.version == 2
        finally:
            await database.dispose()
    asyncio.run(scenario())

def test_postgres_migration_forces_transaction_scoped_profile_rls():
    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "user_product"
        / "versions"
        / "0001_workspace_profile_foundation.py"
    ).read_text(encoding="utf-8")

    assert "ENABLE ROW LEVEL SECURITY" in migration
    assert "FORCE ROW LEVEL SECURITY" in migration
    assert "current_setting('app.workspace_id', true)" in migration



def test_verification_tokens_are_single_use_and_sessions_are_revocable(tmp_path):
    async def scenario():
        database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}")
        try:
            async with database.engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

            async with database.transaction() as session:
                account, workspace = await create_account_workspace(
                    session, email="user@example.test", password_hash="argon2-hash"
                )
                verification = await issue_account_token(
                    session, account_id=account.id, workspace_id=workspace.id,
                    purpose=VERIFY_EMAIL, ttl_hours=24
                )

            async with database.transaction() as session:
                verified = await verify_email(session, raw_token=verification)
                assert verified.is_email_verified is True
                with pytest.raises(InvalidAccountToken):
                    await verify_email(session, raw_token=verification)

            async with database.transaction() as session:
                account = await session.get(type(verified), verified.id)
                assert account is not None
                raw_session, identity = await issue_session(
                    session, account=account, workspace=workspace
                )
                assert identity.workspace_id == workspace.id
                assert raw_session not in identity.__dict__.values()

            async with database.transaction() as session:
                assert await resolve_session(session, raw_token=raw_session) is not None
                assert await revoke_account_sessions(session, account_id=verified.id) == 1

            async with database.transaction() as session:
                assert await resolve_session(session, raw_token=raw_session) is None
        finally:
            await database.dispose()

    asyncio.run(scenario())
