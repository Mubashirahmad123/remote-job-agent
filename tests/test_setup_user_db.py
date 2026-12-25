"""setup_user_db.py must never disturb other .env settings."""

import asyncio

import pytest
from pydantic import ValidationError

from api.user_product.auth import find_account_workspace, password_matches
from api.user_product.database import UserDatabase
from api.user_product.models import Base
from setup_user_db import create_user, override_warning, write_env


def test_only_the_database_line_is_replaced(tmp_path):
    env = tmp_path / ".env"
    env.write_text("GROQ_API_KEY=a=b\n# USER_DATABASE_URL=\nUSER_DATABASE_URL=old\nLAST=1\n")
    write_env(env, "new")
    assert env.read_text() == "GROQ_API_KEY=a=b\n# USER_DATABASE_URL=\nLAST=1\nUSER_DATABASE_URL=new\n"


def test_a_setting_outside_env_file_is_reported_without_its_value(monkeypatch):
    monkeypatch.delenv("USER_DATABASE_URL", raising=False)
    assert override_warning("new") == ""
    monkeypatch.setenv("USER_DATABASE_URL", "postgresql+asyncpg://postgres:old-secret@localhost/x")
    assert "Remove-Item Env:USER_DATABASE_URL" in override_warning("new")
    assert "old-secret" not in override_warning("new")


def test_created_user_can_log_in_and_is_not_duplicated(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'users.db'}"

    async def run():
        database = UserDatabase(url)
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        first = await create_user(url, "Me@Example.test", "long-enough-pass")
        again = await create_user(url, "me@example.test", "another-long-pass")
        async with database.transaction() as session:
            account, _ = await find_account_workspace(session, email="me@example.test")
        await database.dispose()
        return first, again, account

    first, again, account = asyncio.run(run())
    assert first is True and again is False
    assert account.is_email_verified and password_matches(account.password_hash, "long-enough-pass")


def test_weak_password_creates_nothing(tmp_path):
    with pytest.raises(ValidationError):
        asyncio.run(create_user(f"sqlite+aiosqlite:///{tmp_path / 'x.db'}", "me@example.test", "short"))
