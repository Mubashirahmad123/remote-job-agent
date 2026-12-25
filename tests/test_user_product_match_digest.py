"""The daily email with new matches, on SQLite and on PostgreSQL with forced RLS.

PostgreSQL runs when USER_PRODUCT_TEST_ADMIN_URL is set. It matters for the
"stop these emails" link, which has no session to name its workspace.
"""

import asyncio
import json
import os
import re
import types
import uuid
from datetime import timedelta
from email.message import EmailMessage

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import user_worker
from api.routers import user_auth, user_auto_apply, user_match_digest
from api.user_product import account_data, match_digest
from api.user_product.accounts import create_account_workspace
from api.user_product.auth import issue_account_token, issue_session
from api.user_product.database import UserDatabase
from api.user_product.email import UserProductEmailUnavailable
from api.user_product.match_digest import deliver_match_digest
from api.user_product.models import (
    Account, AccountToken, Base, EvaluationRun, JobCheck, JobObservation, MatchEvidence,
    WorkspaceAutomation, utc_now,
)
from api.user_product.oci_email import OCIEmailSender
from api.user_product.profiles import WorkspaceProfileRepository
from api.user_product.smtp_email import LocalLinkSender, SMTPEmailSender

ADMIN_URL = os.getenv("USER_PRODUCT_TEST_ADMIN_URL")
SETTINGS = "/api/user/v1/auto-apply/settings"
STOP = "/api/user/v1/match-digest/stop"
PUBLIC = "https://app.example.test"


class Sender:
    """Records messages, or fails the way a real sender does."""

    public_url = PUBLIC

    def __init__(self):
        self.sent, self.error = [], None

    async def send_message(self, *, email, subject, text, html, headers):
        if self.error is not None:
            raise self.error
        self.sent.append(types.SimpleNamespace(
            email=email, subject=subject, text=text, html=html, headers=headers))


@pytest.fixture(params=["sqlite", "postgresql"])
def world(request, tmp_path, monkeypatch):
    monkeypatch.setenv("USER_CV_DIR", str(tmp_path / "cvs"))
    monkeypatch.delenv("USER_AUTO_APPLY_ENABLED", raising=False)
    admin = role = None
    if request.param == "postgresql":
        if not ADMIN_URL:
            pytest.skip("USER_PRODUCT_TEST_ADMIN_URL is not configured")
        role, secret = f"up_digest_{uuid.uuid4().hex}", uuid.uuid4().hex
        admin = create_async_engine(ADMIN_URL, poolclass=NullPool)
        url = make_url(ADMIN_URL).set(username=role, password=secret).render_as_string(hide_password=False)
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'u.db'}"
    database = UserDatabase(url)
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
        users = {}
        for label in ("a", "b"):
            async with database.transaction() as session:
                account, workspace = await create_account_workspace(
                    session, email=f"{label}-{uuid.uuid4().hex}@example.test", password_hash="x")
                account.is_email_verified = True
                raw, _ = await issue_session(session, account=account, workspace=workspace)
            async with database.transaction(workspace.id) as session:
                profile = await WorkspaceProfileRepository(session, workspace.id).create_version(
                    {"profession": "software_it"})
            users[label] = types.SimpleNamespace(
                account=account.id, space=workspace.id, email=account.email, raw=raw, profile=profile.id)
        return users

    users = asyncio.run(setup())
    app = FastAPI()
    app.state.user_product_database = database
    for module in (user_auth, user_auto_apply, user_match_digest):
        app.include_router(module.router)
    clock = types.SimpleNamespace(now=utc_now())
    monkeypatch.setattr(match_digest, "utc_now", lambda: clock.now)
    monkeypatch.setattr(user_auto_apply, "utc_now", lambda: clock.now)
    sender = Sender()

    def client(label="a"):
        made = TestClient(app, raise_server_exceptions=False)
        made.cookies.set("rja_user_session", users[label].raw)
        made.cookies.set("rja_user_csrf", "t")
        made.headers["X-CSRF-Token"] = "t"
        return made

    def switch(on=True, label="a", **changes):
        body = {"auto_apply_enabled": False, "daily_scrape_enabled": False, "applicant": {}, **changes}
        if on is not None:
            body["match_digest_enabled"] = on
        return client(label).put(SETTINGS, json=body)

    def evaluate(job=None, *, label="a", eligibility="pass", fit=80, title="Engineer", company="Acme",
                 fit_reasons=("Role matches.",), reasons=("Country is unclear.",)):
        """Save one evaluation at the current test time; a new job unless one is given."""
        later(seconds=1)  # the test clock does not run by itself

        async def insert():
            user = users[label]
            async with database.transaction(user.space) as session:
                job_id = job
                if job_id is None:
                    record = JobObservation(
                        workspace_id=user.space, title=title, company=company, facts_json="{}",
                        url="javascript:alert(1)", description="PRIVATE POSTING", observed_at=clock.now)
                    session.add(record)
                    await session.flush()
                    job_id = record.id
                run = EvaluationRun(workspace_id=user.space, profile_version_id=user.profile, status="completed")
                session.add(run)
                await session.flush()
                session.add(MatchEvidence(
                    workspace_id=user.space, run_id=run.id, job_id=job_id, profile_version_id=user.profile,
                    eligibility=eligibility, eligibility_reasons_json=json.dumps(list(reasons)),
                    fit_score=fit, fit_reasons_json=json.dumps(list(fit_reasons)), created_at=clock.now))
                return job_id
        return asyncio.run(insert())

    def later(**delta):
        clock.now += timedelta(**delta)

    def deliver(label="a", settle=True):
        if settle:
            later(minutes=10)
        return asyncio.run(deliver_match_digest(database, sender, workspace_id=users[label].space))

    def enabled(label="a"):
        return client(label).get("/api/user/v1/auto-apply").json()["data"]["match_digest_enabled"]

    async def change(model, **values):
        async with database.transaction(users["a"].space) as session:
            key = Account.id == users["a"].account if model is Account else model.workspace_id == users["a"].space
            await session.execute(update(model).where(key).values(**values))

    yield types.SimpleNamespace(
        app=app, database=database, users=users, sender=sender, clock=clock, client=client, switch=switch,
        evaluate=evaluate, later=later, deliver=deliver, enabled=enabled,
        change=lambda model, **values: asyncio.run(change(model, **values)))

    async def cleanup():
        if admin is not None:
            for user in users.values():
                async with database.transaction(user.space) as session:
                    await account_data.delete_account(session, account_id=user.account, workspace_id=user.space)
            async with admin.begin() as connection:
                await connection.exec_driver_sql(f"DROP OWNED BY {role}")
                await connection.exec_driver_sql(f"DROP ROLE {role}")
            await admin.dispose()
        await database.dispose()
    asyncio.run(cleanup())


def _token(message):
    return re.search(r"/user-stop-emails\.html\?token=([\w-]+)", message.text).group(1)


# ---- who gets an email, and when -------------------------------------------

def test_off_by_default(world):
    world.evaluate()
    assert world.enabled() is False
    assert world.deliver() is False and world.sender.sent == []


def test_new_match_is_emailed_once_to_its_own_user(world):
    world.switch()
    world.switch(label="b")
    world.evaluate(title="Data Engineer", company="Acme", fit=81)
    assert world.deliver("b") is False
    assert world.deliver() is True
    [message] = world.sender.sent
    assert message.email == world.users["a"].email
    assert message.subject == "1 new job match"
    for part in (message.text, message.html):
        assert "Data Engineer" in part and "Acme" in part and "81" in part and "Role matches." in part
        assert f"{PUBLIC}/user-dashboard.html" in part
        assert "PRIVATE POSTING" not in part and "javascript:" not in part
    world.later(days=2)
    assert world.deliver() is False and len(world.sender.sent) == 1


def test_unconfirmed_address_gets_nothing(world):
    world.switch()
    world.evaluate()
    world.change(Account, is_email_verified=False)
    assert world.deliver() is False and world.sender.sent == []
    world.switch(False)
    refused = world.switch()
    assert refused.status_code == 409 and "Confirm your email" in refused.json()["detail"]
    assert world.enabled() is False


def test_at_most_one_email_in_24_hours(world):
    world.switch()
    world.evaluate(title="First")
    assert world.deliver() is True
    world.evaluate(title="Second")
    world.later(hours=23)
    assert world.deliver() is False
    # Switching off and on again does not reset the clock.
    world.switch(False), world.switch()
    world.evaluate(title="Third")
    assert world.deliver() is False
    world.later(hours=1)
    assert world.deliver() is True
    assert "Third" in world.sender.sent[1].text and "First" not in world.sender.sent[1].text


def test_matches_from_before_opting_in_are_not_new(world):
    world.evaluate()
    world.later(hours=1)
    world.switch()
    assert world.deliver() is False


def test_only_the_latest_evaluation_decides(world):
    world.switch()
    dropped = world.evaluate(title="Dropped")
    gained = world.evaluate(title="Gained", eligibility="fail")
    world.evaluate(title="Unclear", eligibility="unknown")
    world.later(minutes=1)
    world.evaluate(dropped, eligibility="fail")
    world.evaluate(gained)
    assert world.deliver() is True
    text_part = world.sender.sent[0].text
    assert "Gained" in text_part and "Dropped" not in text_part and "Unclear" not in text_part


def test_a_job_evaluated_again_is_not_new_again(world):
    world.switch()
    job = world.evaluate()
    assert world.deliver() is True
    world.later(days=2)
    world.evaluate(job)
    assert world.deliver() is False


def test_unknown_eligibility_only_when_included_and_said_so(world):
    world.switch(include_unknown=True)
    world.evaluate(eligibility="unknown")
    assert world.deliver() is True
    assert "Eligibility unknown: Country is unclear." in world.sender.sent[0].text


def test_ten_best_first_and_the_rest_counted(world):
    world.switch()
    for fit in range(60, 72):
        world.evaluate(title=f"Role {fit}", fit=fit)
    assert world.deliver() is True
    [message] = world.sender.sent
    assert re.findall(r"Role (\d+)", message.text) == [str(fit) for fit in range(71, 61, -1)]
    assert message.subject == "12 new job matches" and "2 more" in message.text and "2 more" in message.html


def test_matches_still_being_saved_wait_for_the_next_turn(world):
    world.switch()
    world.later(minutes=10)
    world.evaluate()
    assert world.deliver(settle=False) is False
    assert world.deliver() is True


# ---- untrusted text --------------------------------------------------------

def test_job_text_is_escaped_and_cannot_add_lines(world):
    world.switch()
    world.evaluate(title="<img src=x onerror=alert(1)>\r\nBcc: evil@example.test\x1b[2J\u202e\u2028",
                   company='"><script>x</script>', fit_reasons=("<b>bold</b>\r\nX: y",))
    assert world.deliver() is True
    [message] = world.sender.sent
    for tag in ("<img", "<script", "<b>"):
        assert tag not in message.html
    assert "&lt;img src=x" in message.html
    assert not re.search(r"[\x00-\x09\x0b-\x1f\x7f\u202e\u2028]", message.text + message.html)
    assert not re.search(r"^\s*(Bcc|X):", message.text, re.M)
    assert re.findall(r'href="([^"]*)"', message.html)
    assert all(link.startswith(PUBLIC) for link in re.findall(r'href="([^"]*)"', message.html))
    for value in (message.subject, *message.headers, *message.headers.values()):
        assert "\n" not in value and "\r" not in value and "Bcc" not in value


def test_long_text_is_shortened(world):
    world.switch()
    world.evaluate(title="T" * 300, company="C" * 200, fit_reasons=("R" * 5000,))
    assert world.deliver() is True
    assert len(world.sender.sent[0].text) < 1500


def test_a_job_no_longer_listed_is_left_out(world):
    world.switch()
    gone, unsure = world.evaluate(title="Gone"), world.evaluate(title="Unsure")
    world.evaluate(title="Never checked")
    space = world.users["a"].space

    async def check():
        async with world.database.transaction(space) as session:
            for job, state in ((gone, "closed"), (unsure, "unknown")):
                session.add(JobCheck(
                    workspace_id=space, job_id=job, state=state, tried_at=world.clock.now))

    asyncio.run(check())
    assert world.deliver() is True
    [message] = world.sender.sent
    assert message.subject == "2 new job matches"
    assert "Gone" not in message.text and "Unsure" in message.text and "Never checked" in message.text


# ---- failures --------------------------------------------------------------

def test_failed_sending_waits_a_day_and_loses_no_match(world, caplog):
    world.switch()
    world.evaluate(title="Kept")
    world.sender.error = UserProductEmailUnavailable("down")
    assert world.deliver() is False
    assert world.users["a"].email not in caplog.text and "Kept" not in caplog.text
    world.sender.error = None
    assert world.deliver() is False
    world.later(days=1)
    assert world.deliver() is True and "Kept" in world.sender.sent[0].text


@pytest.mark.parametrize("error", [TimeoutError(), asyncio.CancelledError()])
def test_a_crash_or_timeout_never_repeats_the_email(world, error):
    """The message may have left already, so its matches are not sent again."""
    world.switch()
    world.evaluate(title="Maybe sent")
    world.sender.error = error
    try:
        assert world.deliver() is False
    except asyncio.CancelledError:
        pass
    world.sender.error = None
    world.later(days=2)
    assert world.deliver() is False and world.sender.sent == []


def test_no_transaction_is_open_while_sending(world):
    world.switch()
    world.evaluate()
    open_now, transaction = [], world.database.transaction

    class Counting:
        def __init__(self, *args):
            self.inner = transaction(*args)

        async def __aenter__(self):
            open_now.append(1)
            return await self.inner.__aenter__()

        async def __aexit__(self, *exc):
            open_now.pop()
            return await self.inner.__aexit__(*exc)

    async def send_message(**_):
        world.sender.sent.append(len(open_now))
    world.database.transaction = Counting
    world.sender.send_message = send_message
    assert world.deliver() is True and world.sender.sent == [0]


def test_two_workers_send_one_email(world):
    if world.database.engine.dialect.name != "postgresql":
        pytest.skip("SQLite has one writer at a time")
    world.switch()
    world.evaluate()
    world.later(minutes=10)

    async def both():
        return await asyncio.gather(*(
            deliver_match_digest(world.database, world.sender, workspace_id=world.users["a"].space)
            for _ in range(4)))
    assert sorted(asyncio.run(both())) == [False, False, False, True]


def test_worker_sends_it(world):
    world.switch()
    world.evaluate()
    world.later(minutes=10)
    asyncio.run(user_worker.run_once(world.database, sender=world.sender, adapters={}))
    assert [message.email for message in world.sender.sent] == [world.users["a"].email]


# ---- the stop link ---------------------------------------------------------

def _sent_token(world):
    world.switch(daily_scrape_enabled=True)
    world.switch(label="b")
    world.evaluate()
    assert world.deliver() is True
    return _token(world.sender.sent[0])


def test_stop_link_works_without_login_and_changes_one_setting(world):
    token = _sent_token(world)
    anonymous = TestClient(world.app)
    assert anonymous.get(STOP, params={"token": token}).status_code == 405
    assert world.enabled() is True
    # What a mail provider posts for one-click unsubscribe; it may post twice.
    header = world.sender.sent[0].headers
    assert header["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    url = header["List-Unsubscribe"].strip("<>")
    assert url.startswith(f"{PUBLIC}{STOP}?token=")
    for _ in range(2):
        response = anonymous.post(url.removeprefix(PUBLIC), data={"List-Unsubscribe": "One-Click"})
        assert response.status_code == 200 and response.json() == {"data": {"stopped": True}}
    assert world.enabled() is False and world.enabled("b") is True
    data = world.client().get("/api/user/v1/auto-apply").json()["data"]
    assert data["daily_scrape_enabled"] is True


def test_stop_token_is_hashed_random_and_good_for_nothing_else(world):
    token = _sent_token(world)

    async def rows():
        async with world.database.transaction() as session:
            return list(await session.scalars(
                select(AccountToken).where(AccountToken.workspace_id == world.users["a"].space)))
    [record] = asyncio.run(rows())
    assert len(token) >= 43 and token not in (record.token_hash, record.id)
    anonymous = TestClient(world.app)
    assert anonymous.post("/api/user/v1/auth/verify-email", json={"token": token}).status_code == 400
    assert anonymous.post("/api/user/v1/auth/password-reset/confirm", json={
        "token": token, "password": "Another-pass-12345"}).status_code == 400

    async def other_purpose():
        async with world.database.transaction() as session:
            user = world.users["a"]
            return await issue_account_token(
                session, account_id=user.account, workspace_id=user.space, purpose="reset_password", ttl_hours=1)
    for bad in (asyncio.run(other_purpose()), "wrong", world.users["a"].space):
        assert anonymous.post(STOP, params={"token": bad}).status_code == 400
    assert anonymous.post(STOP).status_code == 422
    assert world.enabled() is True


def test_expired_stop_token_is_refused(world):
    token = _sent_token(world)

    async def expire():
        async with world.database.transaction() as session:
            await session.execute(update(AccountToken).where(
                AccountToken.workspace_id == world.users["a"].space
            ).values(expires_at=utc_now() - timedelta(minutes=1)))
    asyncio.run(expire())
    assert TestClient(world.app).post(STOP, params={"token": token}).status_code == 400
    assert world.enabled() is True


# ---- settings --------------------------------------------------------------

def test_saving_other_settings_leaves_the_switch_alone(world):
    """An open dashboard tab must not undo a stop link."""
    world.switch()
    assert world.switch(None).status_code == 200 and world.enabled() is True
    world.switch(False)
    assert world.switch(None).status_code == 200 and world.enabled() is False


# ---- senders ---------------------------------------------------------------

MESSAGE = {"email": "x@example.test", "subject": "2 new job matches", "text": "plain", "html": "<p>rich</p>",
           "headers": {"List-Unsubscribe": f"<https://app.example.test/x?token={'t' * 120}>"}}


def test_local_mode_prints_the_email(capsys):
    asyncio.run(LocalLinkSender("http://localhost:8000").send_message(**MESSAGE))
    printed = capsys.readouterr().out
    assert "x@example.test" in printed and "2 new job matches" in printed and "plain" in printed


def test_smtp_sends_both_parts_and_headers(monkeypatch):
    sent: list[EmailMessage] = []
    sender = SMTPEmailSender(host="h", port=587, username="", password="", sender="me@example.test", public_url=PUBLIC)
    monkeypatch.setattr(sender, "_transmit", sent.append)
    asyncio.run(sender.send_message(**MESSAGE))
    [message] = sent
    assert b"\r\nList-Unsubscribe: " + MESSAGE["headers"]["List-Unsubscribe"].encode() + b"\r\n" in message.as_bytes()
    assert message.get_body(("plain",)).get_content().strip() == "plain"
    assert message.get_body(("html",)).get_content().strip() == "<p>rich</p>"


def test_oci_sends_both_parts_and_headers():
    seen = []
    client = types.SimpleNamespace(submit_email=lambda **kwargs: seen.append(kwargs["submit_email_details"]))
    record = lambda **kwargs: types.SimpleNamespace(**kwargs)
    models = types.SimpleNamespace(SubmitEmailDetails=record, Sender=record, EmailAddress=record, Recipients=record)
    sender = OCIEmailSender(client=client, sender_address="me@example.test", compartment_id="c",
                            public_url=PUBLIC, retry_strategy=None, models=models)
    asyncio.run(sender.send_message(**MESSAGE))
    assert (seen[0].subject, seen[0].body_text, seen[0].body_html) == ("2 new job matches", "plain", "<p>rich</p>")
    assert seen[0].header_fields == MESSAGE["headers"]
