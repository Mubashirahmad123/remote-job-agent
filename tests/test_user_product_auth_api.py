"""HTTP contracts for the isolated, versioned user authentication API."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from api.routers import user_auth, user_profile, user_settings
from api.user_product.accounts import create_account_workspace
from api.user_product.auth import VERIFY_EMAIL, hash_password
from api.user_product.database import UserDatabase
from api.user_product.email_outbox import (
    deliver_lifecycle_email_outbox,
    enqueue_lifecycle_email,
)
from api.user_product.models import AccountToken, Base, LifecycleEmailOutbox


class CapturingEmailSender:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []
        self.password_resets: list[tuple[str, str]] = []

    async def send_verification(self, *, email: str, raw_token: str) -> None:
        self.messages.append((email, raw_token))

    async def send_password_reset(self, *, email: str, raw_token: str) -> None:
        self.password_resets.append((email, raw_token))


class CapturingSecretCustody:
    def __init__(self) -> None:
        self.writes: list[tuple[str, str, str]] = []

    async def write_provider_secret(self, *, workspace_id: str, provider: str, secret: str) -> str:
        self.writes.append((workspace_id, provider, secret))
        return f"vault://workspaces/{workspace_id}/{provider}"


def test_email_outbox_retries_without_persisting_raw_token(tmp_path):
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'email-outbox.db'}")

    class FailingSender:
        async def send_verification(self, *, email: str, raw_token: str) -> None:
            raise RuntimeError(f"transport rejected token {raw_token}")

        async def send_password_reset(self, *, email: str, raw_token: str) -> None:
            raise AssertionError("unexpected password-reset email")

    sender = CapturingEmailSender()

    async def scenario():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        async with database.transaction() as session:
            account, workspace = await create_account_workspace(
                session,
                email="outbox@example.test",
                password_hash=hash_password("safe-password-123"),
            )
            item = await enqueue_lifecycle_email(
                session,
                account_id=account.id,
                workspace_id=workspace.id,
                purpose=VERIFY_EMAIL,
            )
            item_id = item.id
            workspace_id = workspace.id

        assert await deliver_lifecycle_email_outbox(
            database, FailingSender(), workspace_id=workspace_id
        ) == 0

        async with database.transaction(workspace_id) as session:
            item = await session.get(LifecycleEmailOutbox, item_id)
            tokens = list(await session.scalars(select(AccountToken)))
            assert item is not None
            assert item.status == "pending"
            assert item.attempts == 1
            assert item.last_error_code == "RuntimeError"
            assert len(tokens) == 1
            assert len(tokens[0].token_hash) == 64
            assert not hasattr(item, "raw_token") and not hasattr(item, "token")
            item.available_at = item.created_at

        assert await deliver_lifecycle_email_outbox(
            database, sender, workspace_id=workspace_id
        ) == 1
        assert len(sender.messages) == 1

        async with database.transaction(workspace_id) as session:
            item = await session.get(LifecycleEmailOutbox, item_id)
            tokens = list(await session.scalars(select(AccountToken)))
            assert item is not None and item.status == "sent"
            assert item.attempts == 2
            assert len(tokens) == 2
            assert all(token.used_at is not None for token in tokens[:-1])

    try:
        asyncio.run(scenario())
    finally:
        asyncio.run(database.dispose())


def test_signup_verify_login_and_csrf_logout_are_isolated(tmp_path):
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'user-api.db'}")
    sender = CapturingEmailSender()
    custody = CapturingSecretCustody()

    async def create_schema():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(create_schema())
    app = FastAPI()
    app.state.user_product_database = database
    app.state.user_product_email_sender = sender
    app.state.user_product_secret_custody = custody
    app.include_router(user_auth.router)
    app.include_router(user_profile.router)
    app.include_router(user_settings.router)

    try:
        with TestClient(app) as client:
            signup = client.post(
                "/api/user/v1/auth/signup",
                json={"email": "person@example.test", "password": "safe-password-123"},
            )
            assert signup.status_code == 202
            assert signup.json() == {"data": {"accepted": True}}
            assert len(sender.messages) == 1

            before_verify = client.post(
                "/api/user/v1/auth/login",
                json={"email": "person@example.test", "password": "safe-password-123"},
            )
            assert before_verify.status_code == 403

            verified = client.post(
                "/api/user/v1/auth/verify-email",
                json={"token": sender.messages[0][1]},
            )
            assert verified.status_code == 200
            assert verified.json()["data"]["verified"] is True

            login = client.post(
                "/api/user/v1/auth/login",
                json={"email": "person@example.test", "password": "safe-password-123"},
            )
            assert login.status_code == 200
            assert "rja_user_session" in login.headers["set-cookie"]
            assert "HttpOnly" in login.headers["set-cookie"]
            assert "rja_user_csrf" in login.headers["set-cookie"]

            me = client.get("/api/user/v1/auth/me")
            assert me.status_code == 200
            assert me.json()["data"]["email"] == "person@example.test"

            policy = {
                "profession": "marketing",
                "target_roles": ["Lifecycle marketer"],
                "experience_years": 8,
                "confirmed_skills": ["Lifecycle campaigns", "SQL"],
                "eligibility_requirements": {
                    "residence_country": "India",
                    "work_authorized_countries": ["India"],
                    "remote_work_countries": ["India"],
                    "relocation_countries": ["United Arab Emirates"],
                    "sponsorship_required": True,
                },
                "preferences": {
                    "seniority": "senior",
                    "constraints": ["No night shifts"],
                    "learnable_gaps": ["Marketo"],
                    "avoided_stacks": ["Cold calling"],
                    "preferred_employers": ["Example Corp"],
                    "avoided_employers": [],
                    "preferred_industries": ["SaaS"],
                    "avoided_industries": [],
                    "preferred_timezones": ["IST"],
                    "daily_shortlist_limit": 12,
                },
            }
            saved_profile = client.put(
                "/api/user/v1/profile", json=policy,
                headers={"X-CSRF-Token": client.cookies.get("rja_user_csrf")},
            )
            assert saved_profile.status_code == 200
            assert saved_profile.json()["data"]["version"] == 1
            assert saved_profile.json()["data"]["policy"] == policy
            assert client.get("/api/user/v1/profile").json()["data"]["version"] == 1

            saved_integration = client.put(
                "/api/user/v1/settings/integrations/groq", json={"secret": "gsk_example_not_real"},
                headers={"X-CSRF-Token": client.cookies.get("rja_user_csrf")},
            )
            assert saved_integration.status_code == 200
            assert saved_integration.json()["data"]["provider"] == "groq"
            assert "secret" not in saved_integration.text.lower()
            assert custody.writes[0][2] == "gsk_example_not_real"
            assert client.get("/api/user/v1/settings/integrations").json()["data"][0]["configured"] is True

            # A second sign-in rotates the browser cookie while retaining the
            # older server session so it can be reviewed/revoked explicitly.
            second_device_login = client.post(
                "/api/user/v1/auth/login",
                json={"email": "person@example.test", "password": "safe-password-123"},
            )
            assert second_device_login.status_code == 200
            sessions = client.get("/api/user/v1/settings/sessions").json()["data"]
            assert len(sessions) == 2
            assert sum(item["is_current"] for item in sessions) == 1
            assert all("token_hash" not in item for item in sessions)
            older = next(item for item in sessions if not item["is_current"])
            revoked = client.delete(
                f"/api/user/v1/settings/sessions/{older['id']}",
                headers={"X-CSRF-Token": client.cookies.get("rja_user_csrf")},
            )
            assert revoked.status_code == 204
            assert len(client.get("/api/user/v1/settings/sessions").json()["data"]) == 1

            blocked_logout = client.post("/api/user/v1/auth/logout")
            assert blocked_logout.status_code == 403
            logout = client.post(
                "/api/user/v1/auth/logout",
                headers={"X-CSRF-Token": client.cookies.get("rja_user_csrf")},
            )
            assert logout.status_code == 204
            assert client.get("/api/user/v1/auth/me").status_code == 401

            second_signup = client.post(
                "/api/user/v1/auth/signup",
                json={"email": "other@example.test", "password": "other-safe-password-123"},
            )
            assert second_signup.status_code == 202
            second_verify = client.post(
                "/api/user/v1/auth/verify-email", json={"token": sender.messages[1][1]}
            )
            assert second_verify.status_code == 200
            second_login = client.post(
                "/api/user/v1/auth/login",
                json={"email": "other@example.test", "password": "other-safe-password-123"},
            )
            assert second_login.status_code == 200
            # The server derives workspace from this different session; there is
            # no workspace identifier for a browser to provide or alter.
            assert client.get("/api/user/v1/profile").json() == {"data": None}
            assert client.get("/api/user/v1/settings/integrations").json() == {"data": []}
    finally:
        asyncio.run(database.dispose())


def test_user_auth_is_unavailable_without_postgres_or_email_configuration(monkeypatch):
    monkeypatch.delenv("USER_DATABASE_URL", raising=False)
    app = FastAPI()
    app.state.user_product_database = None
    app.include_router(user_auth.router)
    with TestClient(app) as client:
        response = client.post(
            "/api/user/v1/auth/signup",
            json={"email": "person@example.test", "password": "safe-password-123"},
        )
    assert response.status_code == 503


def test_password_reset_revokes_existing_sessions(tmp_path):
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'password-reset.db'}")
    sender = CapturingEmailSender()

    async def create_schema():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(create_schema())
    app = FastAPI()
    app.state.user_product_database = database
    app.state.user_product_email_sender = sender
    app.include_router(user_auth.router)
    try:
        with TestClient(app) as client:
            credentials = {"email": "recover@example.test", "password": "original-password-123"}
            assert client.post("/api/user/v1/auth/signup", json=credentials).status_code == 202
            assert client.post("/api/user/v1/auth/verify-email", json={"token": sender.messages[0][1]}).status_code == 200
            assert client.post("/api/user/v1/auth/login", json=credentials).status_code == 200
            requested = client.post("/api/user/v1/auth/password-reset", json={"email": credentials["email"]})
            assert requested.status_code == 202
            assert len(sender.password_resets) == 1
            reset = client.post(
                "/api/user/v1/auth/password-reset/confirm",
                json={"token": sender.password_resets[0][1], "password": "replacement-password-123"},
            )
            assert reset.json() == {"data": {"reset": True}}
            assert client.get("/api/user/v1/auth/me").status_code == 401
            assert client.post("/api/user/v1/auth/login", json=credentials).status_code == 401
            assert client.post(
                "/api/user/v1/auth/login",
                json={"email": credentials["email"], "password": "replacement-password-123"},
            ).status_code == 200

        async def read_outbox():
            async with database.transaction() as session:
                return list(
                    await session.scalars(
                        select(LifecycleEmailOutbox)
                    )
                )

        outbox_items = asyncio.run(read_outbox())
        assert {item.purpose for item in outbox_items} == {"verify_email", "reset_password"}
        assert all(item.status == "sent" for item in outbox_items)
        assert all(not hasattr(item, "raw_token") and not hasattr(item, "token") for item in outbox_items)
    finally:
        asyncio.run(database.dispose())


def test_unreachable_database_gives_one_clear_answer(capsys):
    from api.app import create_app

    app = create_app()
    app.state.user_product_database = UserDatabase("postgresql+asyncpg://u:hidden-pw@127.0.0.1:1/x")
    response = TestClient(app, raise_server_exceptions=False).post(
        "/api/user/v1/auth/login", json={"email": "a@example.test", "password": "long-enough-password"}
    )
    assert response.status_code == 503 and "not available" in response.json()["detail"]
    printed = capsys.readouterr().out
    assert "setup_user_db.py" in printed and "hidden-pw" not in printed


@pytest.fixture
def one_address(tmp_path):
    """An app with an empty database; every request comes from the same address."""
    from api.routers import user_auth

    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'limits.db'}")

    async def setup():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(setup())
    app = FastAPI()
    app.include_router(user_auth.router)
    sender = CapturingEmailSender()
    app.dependency_overrides[user_auth.get_user_database] = lambda: database
    app.dependency_overrides[user_auth.get_lifecycle_email_sender] = lambda: sender
    with TestClient(app) as client:
        client.sender = sender
        yield client
    asyncio.run(database.dispose())


def test_one_address_cannot_try_many_accounts(one_address, monkeypatch):
    from api.routers import user_auth

    monkeypatch.setattr(user_auth._login_ip_limiter, "limit", 3)

    def sign_in(number):
        return one_address.post("/api/user/v1/auth/login", json={
            "email": f"user{number}@example.test", "password": "long-enough-password"})

    assert [sign_in(number).status_code for number in range(3)] == [401] * 3
    blocked = sign_in(99)
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) >= 1


def test_one_address_cannot_email_many_strangers(one_address, monkeypatch):
    from api.routers import user_auth

    monkeypatch.setattr(user_auth._signup_ip_limiter, "limit", 2)
    answers = [
        one_address.post("/api/user/v1/auth/signup", json={
            "email": f"stranger{number}@example.test", "password": "long-enough-password"})
        for number in range(3)
    ]
    assert [answer.status_code for answer in answers] == [202, 202, 429]
    reset = one_address.post(
        "/api/user/v1/auth/password-reset", json={"email": "stranger0@example.test"})
    assert reset.status_code == 429, "sign-up and reset emails share one limit"
    assert len(one_address.sender.messages) == 2 and not one_address.sender.password_resets


def test_checking_a_password_does_not_block_other_requests(monkeypatch):
    import threading

    from api.user_product import auth

    checked_in = []
    monkeypatch.setattr(
        auth, "password_matches", lambda *_: bool(checked_in.append(threading.get_ident())))

    class NoAccount:
        async def execute(self, _statement):
            return SimpleNamespace(first=lambda: None)

    assert asyncio.run(
        auth.authenticate_account(NoAccount(), email="a@example.test", password="x")) is None
    assert checked_in and checked_in[0] != threading.get_ident()


def test_browsers_always_check_for_newer_pages_and_scripts():
    from api.app import create_app

    client = TestClient(create_app())
    for path in ("/user-login.html", "/js/user-auth.js"):
        response = client.get(path)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-cache"
        # Unchanged files still cost almost nothing.
        again = client.get(path, headers={"If-None-Match": response.headers["etag"]})
        assert again.status_code == 304
