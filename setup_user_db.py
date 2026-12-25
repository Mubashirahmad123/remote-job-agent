"""Set up the user product's PostgreSQL database.

    python setup_user_db.py

Asks for the PostgreSQL admin password (it is not stored), then:

1. creates the database if it does not exist and applies the migrations;
2. creates or resets a restricted role for the app, with a random password;
3. writes USER_DATABASE_URL for that role into .env.

The app must not connect as ``postgres``: a superuser skips the row-level rules
that keep one user's data away from another's. Run this again after pulling new
migrations.

    python setup_user_db.py --create-user

also asks for an email and password and creates a login that is ready to use,
without the email confirmation step. It is meant for a local installation.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import secrets
import subprocess
import sys
from pathlib import Path

import asyncpg
from pydantic import ValidationError
from sqlalchemy.engine import URL

from api.user_product.accounts import create_account_workspace
from api.user_product.auth import find_account_workspace, hash_password
from api.user_product.database import UserDatabase
from api.user_product.schemas import SignUpRequest

ROOT = Path(__file__).resolve().parent
ROLE = "remote_job_user_app"


def write_env(path: Path, url: str) -> None:
    """Replace the active USER_DATABASE_URL line, or add one."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    kept = [line for line in lines if not line.startswith("USER_DATABASE_URL=")]
    path.write_text("\n".join([*kept, f"USER_DATABASE_URL={url}"]) + "\n", encoding="utf-8")


def override_warning(app_url: str) -> str:
    """Explain a USER_DATABASE_URL set outside .env, which always wins over it."""
    if os.getenv("USER_DATABASE_URL") in (None, "", app_url):
        return ""
    return (
        "WARNING: this terminal has its own USER_DATABASE_URL, which overrides .env, so the app would\n"
        "still use the old database. In PowerShell remove it, then start the server again:\n"
        "  Remove-Item Env:USER_DATABASE_URL\n"
        "  [Environment]::SetEnvironmentVariable('USER_DATABASE_URL', $null, 'User')"
    )


async def setup(args: argparse.Namespace, password: str) -> str:
    server = {"host": args.host, "port": args.port, "user": args.admin, "password": password}
    connection = await asyncpg.connect(database="postgres", **server)
    try:
        if not await connection.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", args.database):
            await connection.execute(f'CREATE DATABASE "{args.database}"')
    finally:
        await connection.close()

    def url(user: str, secret: str) -> str:
        return URL.create(
            "postgresql+asyncpg", user, secret, args.host, args.port, args.database
        ).render_as_string(hide_password=False)

    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic-user.ini", "upgrade", "head"],
        cwd=ROOT, check=True, env={**os.environ, "USER_DATABASE_URL": url(args.admin, password)},
    )
    app_password = secrets.token_hex(24)
    connection = await asyncpg.connect(database=args.database, **server)
    try:
        exists = await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", ROLE)
        await connection.execute(
            f"{'ALTER' if exists else 'CREATE'} ROLE {ROLE} LOGIN PASSWORD '{app_password}' "
            "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
        )
        await connection.execute(f"GRANT USAGE ON SCHEMA public TO {ROLE}")
        await connection.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {ROLE}"
        )
        await connection.execute(f"REVOKE ALL ON alembic_version FROM {ROLE}")
    finally:
        await connection.close()
    return url(ROLE, app_password)


async def create_user(database_url: str, email: str, password: str) -> bool:
    """Create a login with a confirmed email; False if the email is taken."""
    body = SignUpRequest(email=email, password=password)
    database = UserDatabase(database_url)
    try:
        async with database.transaction() as session:
            if await find_account_workspace(session, email=body.email) is not None:
                return False
            account, _ = await create_account_workspace(
                session, email=body.email, password_hash=hash_password(body.password)
            )
            account.is_email_verified = True
    finally:
        await database.dispose()
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--admin", default="postgres")
    parser.add_argument("--database", default="remote_job_users")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--create-user", action="store_true", help="also create a login")
    args = parser.parse_args()
    password = os.getenv("PGPASSWORD") or getpass.getpass(f"PostgreSQL password for {args.admin}: ")
    try:
        app_url = asyncio.run(setup(args, password))
    except asyncpg.InvalidPasswordError:
        print("PostgreSQL did not accept that password. Nothing was changed.")
        return 1
    except OSError:
        print(f"PostgreSQL is not reachable at {args.host}:{args.port}. Is the service running?")
        return 1
    write_env(args.env_file, app_url)
    print(f"Database '{args.database}' is ready and {args.env_file.name} now uses the role '{ROLE}'.")
    if warning := override_warning(app_url):
        print(warning)
    if args.create_user:
        print("Now choose the login for the website (password: at least 12 characters).")
        try:
            created = asyncio.run(
                create_user(app_url, input("New user's email: "), getpass.getpass("New user's password: "))
            )
        except ValidationError:
            print("No user created: use a valid email and a password of 12 to 128 characters.")
            return 1
        print("User created. Restart the server, then log in." if created else "That email already has an account.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
