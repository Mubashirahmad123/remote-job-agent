"""Offline coverage for Auto-Apply, tracker, keys, email and the worker."""

import asyncio
import base64
import json
import threading
import types
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update

import user_worker
from api.routers import (
    user_auto_apply, user_materials, user_scrapes, user_settings, user_tracker,
)
from api.user_product import apply_service, ats, cv_files, cv_router, draft_check, llm
from api.user_product.accounts import create_account_workspace
from api.user_product.apply_browser import ApplyResult, question_key
from api.user_product.auth import issue_session
from api.user_product.database import UserDatabase
from api.user_product.email import UserProductEmailUnavailable
from api.user_product.local_custody import LocalEncryptedCustody, SecretUnavailable
from api.user_product.models import (
    ApplyAttempt, Base, JobApplication, JobObservation, ProfileVersion, UserCV, WorkspaceIntegration, utc_now,
)
from api.user_product.profiles import WorkspaceProfileRepository
from api.user_product.records import WorkspaceRecordsRepository
from api.user_product.smtp_email import LocalLinkSender, SMTPEmailSender, create_email_sender

AUTO = "/api/user/v1/auto-apply"
APPLICANT = {"first_name": "Asha", "last_name": "Rao", "email": "a@example.test", "phone": "12345678"}
GOOD_URL = "https://jobs.lever.co/acme/1"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("USER_CV_DIR", str(tmp_path / "cvs"))
    monkeypatch.setenv("USER_AUTO_APPLY_ENABLED", "true")
    for module, name in ((user_materials, "_generation_limiter"),
                         (user_settings, "_validation_limiter"), (cv_router, "_upload_limiter"),
                         (user_scrapes, "_scrape_limiter")):
        limiter = getattr(module, name)
        monkeypatch.setattr(module, name, type(limiter)(limit=1000, window_seconds=60))
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'u.db'}")
    app = FastAPI()
    app.state.user_product_database = database
    app.state.user_product_secret_custody = custody = LocalEncryptedCustody(b"k" * 32)
    for module in (user_auto_apply, user_tracker, user_settings, user_materials, user_scrapes, cv_router):
        app.include_router(module.router)

    async def setup():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        out = {}
        for label in ("a", "b"):
            async with database.transaction() as session:
                account, workspace = await create_account_workspace(
                    session, email=f"{label}@example.test", password_hash="x")
                raw, _ = await issue_session(session, account=account, workspace=workspace)
                key = f"{workspace.id}.pdf"
                session.add(UserCV(
                    workspace_id=workspace.id, filename=f"{label}.pdf", object_storage_key=key,
                    size_bytes=4, extracted_text=f"CV of {label}", is_active=True,
                    **CV_EXTRA))
                profile = await WorkspaceProfileRepository(session, workspace.id).create_version(
                    {"profession": "software_it", "confirmed_skills": ["Python"]})
                out[label] = (raw, workspace.id, profile.id, key)
        return out

    clients, spaces, profiles = {}, {}, {}
    for label, (raw, workspace_id, profile_id, key) in asyncio.run(setup()).items():
        client = TestClient(app, raise_server_exceptions=False)
        client.cookies.set("rja_user_session", raw)
        client.cookies.set("rja_user_csrf", "t")
        client.headers["X-CSRF-Token"] = "t"
        clients[label], spaces[label], profiles[label] = client, workspace_id, profile_id
    monkeypatch.setattr(cv_files, "path_for", lambda key: _cv_file(tmp_path))

    def add_job(label="a", url=GOOD_URL, eligibility="pass", fit=90):
        async def insert():
            async with database.transaction(spaces[label]) as session:
                repo = WorkspaceRecordsRepository(session, spaces[label])
                job = await repo.add_job(title="Engineer", company="Acme", url=url,
                                         description="Python role", facts={})
                run = await repo.create_run(profile_version_id=profiles[label])
                match = await repo.add_match(
                    run_id=run.id, job_id=job.id, profile_version_id=profiles[label],
                    eligibility=eligibility, eligibility_reasons=[], fit_score=fit, fit_reasons=[])
                return job.id, match.id
        return asyncio.run(insert())

    def evaluate_again(job_id, eligibility="pass", fit=90, label="a"):
        async def insert():
            async with database.transaction(spaces[label]) as session:
                repo = WorkspaceRecordsRepository(session, spaces[label])
                run = await repo.create_run(profile_version_id=profiles[label])
                await repo.add_match(
                    run_id=run.id, job_id=job_id, profile_version_id=profiles[label],
                    eligibility=eligibility, eligibility_reasons=[], fit_score=fit, fit_reasons=[])
        asyncio.run(insert())

    def enable(label="a", **changes):
        body = {"auto_apply_enabled": True, "daily_scrape_enabled": False,
                "applicant": APPLICANT, "authorize_submission": True, **changes}
        return clients[label].put(f"{AUTO}/settings", json=body)

    def work(result=ApplyResult("submitted"), click=True, label="a"):
        calls = []

        def submit(url, *, before_click, **kwargs):
            calls.append({"url": url, **kwargs})
            if click and not before_click():
                return ApplyResult("failed", "cancelled")
            return result

        async def turn():
            async with database.transaction(spaces[label]) as session:
                await apply_service.queue_matches(session, spaces[label])
            return await apply_service.run_next_attempt(database, None, spaces[label], submit=submit)
        return asyncio.run(turn()), calls

    yield types.SimpleNamespace(database=database, clients=clients, spaces=spaces, custody=custody,
                                add_job=add_job, evaluate_again=evaluate_again, enable=enable, work=work, app=app)
    asyncio.run(database.dispose())


CV_EXTRA = {"content_type": "application/pdf"} if hasattr(UserCV, "content_type") else {}


def _cv_file(tmp_path):
    path = tmp_path / "stored.pdf"
    path.write_bytes(b"%PDF")
    return path


def _attempts(world, label="a"):
    return world.clients[label].get(AUTO).json()["data"]["attempts"]


# ---- switching on ---------------------------------------------------------

def test_auto_apply_starts_off_and_needs_setup_and_consent(world):
    assert world.clients["a"].get(AUTO).json()["data"]["auto_apply_enabled"] is False
    missing = world.enable(applicant={**APPLICANT, "phone": ""})
    assert missing.status_code == 409 and "phone" in missing.json()["detail"]
    assert world.enable(authorize_submission=False).status_code == 409
    assert world.enable().status_code == 200
    # Consent is asked once, when it is switched on.
    assert world.enable(authorize_submission=False).status_code == 200


def test_nothing_is_queued_or_sent_while_off(world):
    world.add_job()
    outcome, calls = world.work()
    assert outcome is None and calls == [] and _attempts(world) == []


def test_server_switch_stops_the_worker(world, monkeypatch):
    world.add_job()
    world.enable()
    calls = []
    submit = lambda *a, **k: calls.append(1) or ApplyResult("submitted")
    monkeypatch.setenv("USER_AUTO_APPLY_ENABLED", "false")
    asyncio.run(user_worker.run_once(world.database, adapters={}, submit=submit))
    assert calls == []
    monkeypatch.setenv("USER_AUTO_APPLY_ENABLED", "true")
    asyncio.run(user_worker.run_once(world.database, adapters={}, submit=submit))
    assert calls == [1]


# ---- choosing jobs --------------------------------------------------------

@pytest.mark.parametrize(("job", "settings", "queued"), [
    ({}, {}, True),
    ({"eligibility": "fail"}, {"include_unknown": True}, False),
    ({"eligibility": "unknown"}, {}, False),
    ({"eligibility": "unknown"}, {"include_unknown": True}, True),
    ({"fit": 40}, {}, False),
    ({"url": "https://www.linkedin.com/jobs/1"}, {}, False),
    ({"url": None}, {}, False),
])
def test_only_suitable_supported_jobs_are_queued(world, job, settings, queued):
    world.add_job(**job)
    world.enable(**settings)
    assert (world.work()[0] == "submitted") is queued


@pytest.mark.parametrize("newer", [{"fit": 40}, {"eligibility": "fail"}])
def test_only_the_latest_evaluation_of_a_job_counts(world, newer):
    job_id, _ = world.add_job()
    world.enable()

    async def queue():
        async with world.database.transaction(world.spaces["a"]) as session:
            await apply_service.queue_matches(session, world.spaces["a"])
    asyncio.run(queue())
    assert _attempts(world)[0]["status"] == "queued"
    world.evaluate_again(job_id, **newer)
    assert world.work() == (None, [])
    assert _attempts(world) == []
    world.evaluate_again(job_id)
    assert world.work()[0] == "submitted"


def test_daily_limit_counts_every_click(world):
    for index in range(3):
        world.add_job(url=f"{GOOD_URL}{index}")
    world.enable(daily_limit=2)
    assert [world.work(ApplyResult("unconfirmed"))[0] for _ in range(3)] == [
        "unconfirmed", "unconfirmed", None]
    assert world.clients["a"].get(AUTO).json()["data"]["sent_today"] == 2


# ---- outcomes -------------------------------------------------------------

def test_submitted_application_reaches_the_tracker_and_is_never_repeated(world):
    world.add_job()
    world.enable()
    outcome, calls = world.work()
    assert outcome == "submitted"
    assert calls[0]["applicant"]["full_name"] == "Asha Rao"
    entry = world.clients["a"].get("/api/user/v1/tracker").json()["data"][0]
    assert entry["stage"] == "applied" and entry["applied_at"]
    assert world.work() == (None, [])


def test_questions_are_answered_once_and_retried(world):
    world.add_job()
    world.enable()
    question = {"label": "Notice period?*", "type": "text", "options": []}
    assert world.work(ApplyResult("needs_user", "questions", [question]), click=False)[0] == "needs_user"
    attempt = _attempts(world)[0]
    assert attempt["questions"] == [question]
    url = f"{AUTO}/attempts/{attempt['id']}/retry"
    body = {"answers": {"Notice period?*": "30 days"}}
    assert world.clients["b"].post(url, json=body).status_code == 404
    assert world.clients["a"].post(url, json=body).status_code == 202
    outcome, calls = world.work()
    assert outcome == "submitted" and calls[0]["answers"] == {"notice period": "30 days"}


def test_unconfirmed_application_cannot_be_retried(world):
    world.add_job()
    world.enable()
    world.work(ApplyResult("unconfirmed", "no_confirmation"))
    attempt = _attempts(world)[0]
    path = f"{AUTO}/attempts/{attempt['id']}"
    assert world.clients["a"].post(f"{path}/retry", json={"answers": {}}).status_code == 409
    assert world.clients["a"].post(f"{path}/cancel").status_code == 409


@pytest.mark.parametrize(("status", "expected"), [("running", "queued"), ("submitting", "unconfirmed")])
def test_crashed_worker_repeats_only_work_that_never_clicked(world, status, expected):
    job_id, _ = world.add_job()

    async def crash():
        space = world.spaces["a"]
        async with world.database.transaction(space) as session:
            session.add(ApplyAttempt(workspace_id=space, job_id=job_id, posting_key="k", status=status, tries=1,
                                     lease_expires_at=utc_now() - timedelta(minutes=1)))
        async with world.database.transaction(space) as session:
            await apply_service.recover_attempts(session, space)
        async with world.database.transaction(space) as session:
            return (await session.scalar(select(ApplyAttempt))).status

    assert asyncio.run(crash()) == expected


def test_switching_off_mid_attempt_prevents_the_click(world):
    world.add_job()
    world.enable()

    def submit(url, *, before_click, **_):
        assert world.enable(auto_apply_enabled=False).status_code == 200
        return ApplyResult("submitted" if before_click() else "failed", None)

    async def turn():
        space = world.spaces["a"]
        async with world.database.transaction(space) as session:
            await apply_service.queue_matches(session, space)
        return await apply_service.run_next_attempt(world.database, None, space, submit=submit)

    assert asyncio.run(turn()) == "failed"
    assert world.clients["a"].get(AUTO).json()["data"]["sent_today"] == 0


# ---- isolation ------------------------------------------------------------

def test_other_workspace_cannot_see_queue_or_track(world):
    job_id, _ = world.add_job("a")
    world.enable("b")
    other = world.clients["b"]
    assert other.post(f"{AUTO}/jobs/{job_id}").status_code == 404
    assert other.put(f"/api/user/v1/tracker/{job_id}", json={"stage": "applied"}).status_code == 404
    assert other.get(AUTO).json()["data"]["attempts"] == []
    assert world.clients["a"].put(f"/api/user/v1/tracker/{job_id}", json={"stage": "offer"}).status_code == 200
    assert other.get("/api/user/v1/tracker").json()["data"] == []
    assert other.delete(f"/api/user/v1/tracker/{job_id}").status_code == 404


def test_moving_a_stage_keeps_notes(world):
    job_id, _ = world.add_job()
    path = f"/api/user/v1/tracker/{job_id}"
    world.clients["a"].put(path, json={"stage": "applied", "notes": "Call Priya"})
    assert world.clients["a"].put(path, json={"stage": "interview"}).json()["data"]["notes"] == "Call Priya"


# ---- follow-up reminders --------------------------------------------------

TRACKER = "/api/user/v1/tracker"
NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)


def _application(applied, changed=None, stage="applied"):
    """An application made, and last changed, this long before NOW."""
    return JobApplication(stage=stage, applied_at=NOW - applied,
                          updated_at=NOW - (applied if changed is None else changed))


@pytest.mark.parametrize("applied, changed, due", [
    (timedelta(days=6, hours=23), None, False),
    (timedelta(days=7), None, True),
    (timedelta(days=30), None, True),
    (timedelta(days=30, seconds=1), None, False),
    (timedelta(days=20), timedelta(days=6, hours=23), False),
    (timedelta(days=20), timedelta(days=7), True),
])
def test_follow_up_is_due_from_7_quiet_days_until_30_days_after_applying(applied, changed, due):
    assert user_tracker.follow_up(_application(applied, changed), NOW)["follow_up_due"] is due


def test_follow_up_date_is_7_days_after_the_last_change():
    assert user_tracker.follow_up(_application(timedelta(days=3)), NOW) == {
        "follow_up_due": False, "follow_up_on": NOW.date() + timedelta(days=4)}
    changed = _application(timedelta(days=10), timedelta(days=1))
    assert user_tracker.follow_up(changed, NOW)["follow_up_on"] == NOW.date() + timedelta(days=6)


def test_no_follow_up_date_past_30_days_after_applying():
    nothing = {"follow_up_due": False, "follow_up_on": None}
    assert user_tracker.follow_up(_application(timedelta(days=31)), NOW) == nothing
    # Changed on day 25, so the next reminder would fall on day 32.
    assert user_tracker.follow_up(_application(timedelta(days=26), timedelta(days=1)), NOW) == nothing


@pytest.mark.parametrize("stage", ["saved", "interview", "offer", "rejected", "withdrawn"])
def test_only_the_applied_stage_needs_a_follow_up(stage):
    record = _application(timedelta(days=10), stage=stage)
    assert user_tracker.follow_up(record, NOW) == {"follow_up_due": False, "follow_up_on": None}


def test_follow_up_reads_naive_datetimes_as_utc():
    record = _application(timedelta(days=7))
    record.applied_at = record.applied_at.replace(tzinfo=None)
    assert user_tracker.follow_up(record, NOW)["follow_up_due"] is True
    record.updated_at = record.updated_at.replace(tzinfo=None)
    assert user_tracker.follow_up(record, NOW)["follow_up_due"] is True


def test_follow_up_without_an_applied_date_is_never_due():
    record = JobApplication(stage="applied", applied_at=None, updated_at=NOW - timedelta(days=10))
    assert user_tracker.follow_up(record, NOW) == {"follow_up_due": False, "follow_up_on": None}


def _applied_days_ago(world, days, label="a", notes="Call Priya"):
    """Track a new job, then move its dates into the past."""
    job_id, _ = world.add_job(label)
    path = f"{TRACKER}/{job_id}"
    assert world.clients[label].put(path, json={"stage": "applied", "notes": notes}).status_code == 200

    async def age():
        past = utc_now() - timedelta(days=days)
        async with world.database.transaction(world.spaces[label]) as session:
            await session.execute(update(JobApplication).where(JobApplication.job_id == job_id)
                                  .values(applied_at=past, updated_at=past))
    asyncio.run(age())
    return path


def _tracked(world, label="a"):
    return world.clients[label].get(TRACKER).json()["data"]


# The second body saves the note unchanged, which is still a save.
@pytest.mark.parametrize("body", [
    {"stage": "applied", "notes": "Followed up"}, {"stage": "applied", "notes": "Call Priya"}])
def test_saving_a_note_moves_the_follow_up_date(world, body):
    path = _applied_days_ago(world, 8)
    before = _tracked(world)[0]
    assert before["follow_up_due"] is True
    saved = world.clients["a"].put(path, json=body).json()["data"]
    for entry in (saved, _tracked(world)[0]):
        assert entry["follow_up_due"] is False
        assert entry["follow_up_on"] > before["follow_up_on"]
        assert entry["applied_at"][:19] == before["applied_at"][:19]


def test_changing_the_stage_clears_the_follow_up(world):
    path = _applied_days_ago(world, 8)
    world.clients["a"].put(path, json={"stage": "interview"})
    assert _tracked(world)[0]["follow_up_due"] is False
    # Back to applied: that change is recent, so the reminder does not return at once.
    world.clients["a"].put(path, json={"stage": "applied"})
    assert _tracked(world)[0]["follow_up_due"] is False


def test_follow_up_in_one_workspace_does_not_affect_another(world):
    path = _applied_days_ago(world, 8, "a")
    _applied_days_ago(world, 8, "b")
    assert world.clients["b"].put(path, json={"stage": "applied", "notes": "x"}).status_code == 404
    assert _tracked(world, "a")[0]["follow_up_due"] is True
    world.clients["a"].put(path, json={"stage": "applied", "notes": "Followed up"})
    assert _tracked(world, "a")[0]["follow_up_due"] is False
    assert _tracked(world, "b")[0]["follow_up_due"] is True


def test_long_question_matches_its_displayed_label():
    label = "* " + "why " * 200
    assert question_key(label) == question_key(label[:300])


def test_mutations_need_csrf_and_login(world):
    del world.clients["a"].headers["X-CSRF-Token"]
    assert world.enable().status_code == 403
    assert world.clients["a"].delete("/api/user/v1/settings/integrations/groq").status_code == 403
    assert TestClient(world.app).get(AUTO).status_code == 401


# ---- user's own provider key ---------------------------------------------

def _save_key(world, label="a", value="user-key-123456"):
    return world.clients[label].put(
        "/api/user/v1/settings/integrations/groq", json={"secret": value})


def test_material_uses_only_this_users_key_and_cv(world, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "owner-key")
    _, match_id = world.add_job()
    seen = []

    def post(self, system, user):
        seen.append((self.provider, self.key, user))
        return "Dear Acme"

    monkeypatch.setattr(llm.ProviderClient, "_post", post)
    body = {"kind": "cover_letter", "match_id": match_id}
    generate = lambda: world.clients["a"].post("/api/user/v1/materials/generate", json=body)
    assert generate().status_code == 409 and seen == []
    assert _save_key(world, "b").status_code in (200, 201)
    assert generate().status_code == 409 and seen == []
    assert _save_key(world).status_code in (200, 201)
    made = generate()
    assert made.status_code in (200, 201), made.text
    assert seen[0][:2] == ("groq", "user-key-123456")
    assert "CV of a" in seen[0][2] and "CV of b" not in seen[0][2]
    assert world.clients["a"].delete("/api/user/v1/settings/integrations/groq").status_code == 204
    assert generate().status_code == 409 and len(seen) == 1


# ---- drafts are checked against the CV ------------------------------------

BAD_LETTER = "Dear Acme, I have used Kubernetes for 9 years."
GOOD_LETTER = "Dear Acme, I write Python."


def _send_with(world, monkeypatch, answer):
    """Run one attempt with the user's key; ``answer`` is the AI's text or error."""
    asked, calls = [], []

    def post(self, system, user):
        asked.append(1)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def submit(url, *, before_click, **kwargs):
        calls.append(kwargs)
        return ApplyResult("submitted" if before_click() else "failed", None)

    monkeypatch.setattr(llm.ProviderClient, "_post", post)

    async def turn():
        space = world.spaces["a"]
        async with world.database.transaction(space) as session:
            await apply_service.queue_matches(session, space)
        return await apply_service.run_next_attempt(world.database, world.custody, space, submit=submit)

    assert asyncio.run(turn()) == "submitted"
    return calls[0]["cover_letter"], len(asked)


def _save_letter(world, match_id, content):
    saved = world.clients["a"].post("/api/user/v1/materials", json={
        "kind": "cover_letter", "title": "Letter", "content": content, "match_id": match_id})
    assert saved.status_code == 201


def test_drafts_carry_their_warnings(world, monkeypatch):
    _, match_id = world.add_job()
    _save_key(world)
    monkeypatch.setattr(llm.ProviderClient, "_post", lambda *a: BAD_LETTER)
    client = world.clients["a"]
    made = client.post("/api/user/v1/materials/generate", json={"kind": "cover_letter", "match_id": match_id})
    assert made.status_code == 201
    draft = made.json()["data"]
    assert draft["content"] == BAD_LETTER
    assert [item["type"] for item in draft["warnings"]] == ["experience", "skill"]
    assert client.get("/api/user/v1/materials").json()["data"][0]["warnings"] == draft["warnings"]
    assert client.get(f"/api/user/v1/materials/{draft['id']}").json()["data"]["warnings"] == draft["warnings"]
    # Without a CV nothing was checked, which is not the same as "no warnings".
    client.delete(f"/api/user/v1/cv/{_cvs(world, 'a')[0]['id']}")
    assert client.get("/api/user/v1/materials").json()["data"][0]["warnings"] is None


def test_drafts_are_checked_after_the_database_is_released(world, monkeypatch):
    _, match_id = world.add_job()
    seen = []

    def check(*args, **kwargs):
        seen.append((world.database.engine.pool.checkedout(), threading.current_thread().name))
        return []

    monkeypatch.setattr(draft_check, "unsupported_claims", check)
    _save_letter(world, match_id, GOOD_LETTER)
    material = world.clients["a"].get("/api/user/v1/materials").json()["data"][0]
    world.clients["a"].get(f"/api/user/v1/materials/{material['id']}")
    assert len(seen) == 3
    assert all(busy == 0 and name.startswith("user-draft-check") for busy, name in seen)


def test_a_draft_that_breaks_the_check_is_still_saved_and_listed(world, monkeypatch):
    _, match_id = world.add_job()
    real = draft_check.unsupported_claims

    def check(draft, *args, **kwargs):
        if draft == "odd":
            raise ValueError(draft)
        return real(draft, *args, **kwargs)

    monkeypatch.setattr(draft_check, "unsupported_claims", check)
    _save_letter(world, match_id, "odd")
    _save_letter(world, match_id, BAD_LETTER)
    drafts = {item["content"]: item["warnings"]
              for item in world.clients["a"].get("/api/user/v1/materials").json()["data"]}
    assert drafts["odd"] is None and drafts[BAD_LETTER]


def test_auto_apply_never_sends_a_letter_with_unsupported_claims(world, monkeypatch, capsys):
    world.add_job()
    world.enable()
    _save_key(world)
    assert _send_with(world, monkeypatch, BAD_LETTER) == ("", 1)
    attempt = _attempts(world)[0]
    assert (attempt["status"], attempt["reason_code"], attempt["letter_code"]) == (
        "submitted", None, "letter_unsupported")
    # The user can still read the unused letter, and see why.
    assert world.clients["a"].get("/api/user/v1/materials").json()["data"][0]["warnings"]
    assert "Kubernetes" not in "".join(capsys.readouterr())


def test_auto_apply_checks_a_stored_letter_too(world, monkeypatch):
    _, match_id = world.add_job()
    world.enable()
    _save_key(world)
    _save_letter(world, match_id, BAD_LETTER)
    assert _send_with(world, monkeypatch, GOOD_LETTER) == ("", 0)
    assert _attempts(world)[0]["letter_code"] == "letter_unsupported"


def test_auto_apply_never_sends_a_letter_it_could_not_check(world, monkeypatch):
    _, match_id = world.add_job()
    world.enable()
    _save_letter(world, match_id, (GOOD_LETTER + "\n") * (21_000 // len(GOOD_LETTER)))
    assert _send_with(world, monkeypatch, GOOD_LETTER) == ("", 0)
    assert _attempts(world)[0]["letter_code"] == "letter_unsupported"


def test_auto_apply_sends_a_supported_letter(world, monkeypatch):
    world.add_job()
    world.enable()
    _save_key(world)
    assert _send_with(world, monkeypatch, GOOD_LETTER) == (GOOD_LETTER, 1)
    assert _attempts(world)[0]["letter_code"] is None


@pytest.mark.parametrize(("status_code", "code"), [
    (409, "letter_key"), (429, "letter_quota"), (502, "letter_failed")])
def test_a_provider_failure_is_visible_on_the_attempt(world, monkeypatch, status_code, code):
    world.add_job()
    world.enable()
    _save_key(world)
    assert _send_with(world, monkeypatch, llm.ProviderError("x", status_code=status_code)) == ("", 1)
    assert _attempts(world)[0]["letter_code"] == code


def test_a_stopped_attempt_keeps_both_reasons(world):
    _, match_id = world.add_job()
    world.enable()
    _save_letter(world, match_id, BAD_LETTER)
    question = {"label": "Cover letter*", "type": "textarea", "options": []}
    world.work(ApplyResult("needs_user", "questions", [question]), click=False)
    attempt = _attempts(world)[0]
    assert (attempt["reason_code"], attempt["letter_code"]) == ("questions", "letter_unsupported")
    world.clients["a"].post(f"{AUTO}/attempts/{attempt['id']}/retry", json={"answers": {"Cover letter*": "Hi"}})
    assert _attempts(world)[0]["letter_code"] is None


def test_key_is_encrypted_and_bound_to_its_workspace(world):
    _save_key(world)

    async def stored():
        async with world.database.transaction(world.spaces["a"]) as session:
            return (await session.scalar(select(WorkspaceIntegration))).vault_secret_ref

    reference = asyncio.run(stored())
    assert "user-key" not in reference
    read = lambda space: asyncio.run(world.custody.read_provider_secret(
        workspace_id=space, provider="groq", reference=reference))
    assert read(world.spaces["a"]) == "user-key-123456"
    with pytest.raises(SecretUnavailable):
        read(world.spaces["b"])


def test_provider_errors_never_leak_the_key(monkeypatch):
    response = types.SimpleNamespace(status_code=401, text="bad key SECRET")
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: response)
    with pytest.raises(llm.ProviderError) as error:
        llm.ProviderClient("groq", "SECRET")._post("s", "u")
    assert "SECRET" not in str(error.value) and "SECRET" not in repr(llm.ProviderClient("groq", "SECRET"))


# ---- active CV ------------------------------------------------------------

def test_active_cv_is_switched_only_inside_the_workspace(world):
    async def second():
        async with world.database.transaction(world.spaces["a"]) as session:
            cv = UserCV(workspace_id=world.spaces["a"], filename="new.pdf", object_storage_key="n",
                        size_bytes=1, extracted_text="x", is_active=False, **CV_EXTRA)
            session.add(cv)
            await session.flush()
            return cv.id

    cv_id = asyncio.run(second())
    assert world.clients["b"].put(f"/api/user/v1/cv/{cv_id}/active").status_code == 404
    assert world.clients["a"].put(f"/api/user/v1/cv/{cv_id}/active").status_code == 200
    active = lambda label: [cv["filename"] for cv in _cvs(world, label) if cv["is_active"]]
    assert active("a") == ["new.pdf"] and active("b") == ["b.pdf"]


def _cvs(world, label):
    body = world.clients[label].get("/api/user/v1/cv").json()
    return body["data"] if isinstance(body, dict) else body


# ---- platforms ------------------------------------------------------------

@pytest.mark.parametrize(("url", "platform"), [
    ("https://jobs.lever.co/a/1", "lever"), ("https://jobs.ashbyhq.com/a/1", "ashby"),
    ("https://apply.workable.com/a/j/1", "workable"),
    ("https://job-boards.greenhouse.io/a/jobs/1", "greenhouse"),
    ("http://jobs.lever.co/a/1", None), ("https://jobs.lever.co.evil.test/a", None),
    ("https://jobs.lever.co@evil.test/a", None), ("https://evil.test/jobs.lever.co", None),
    ("https://www.linkedin.com/jobs/1", None), (None, None),
])
def test_platform_needs_the_exact_https_host(url, platform):
    assert ats.detect_platform(url) == platform


def test_company_board_links(world):
    assert ats.parse_company_board("https://jobs.lever.co/acme/123") == "lever:acme"
    for bad in ("https://evil.test/acme", "lever:../x", "https://jobs.lever.co/"):
        with pytest.raises(ValueError):
            ats.parse_company_board(bad)
    assert world.enable(company_boards=["https://evil.test/acme"]).status_code == 422


def test_board_feed_keeps_only_confirmed_skills_named_in_the_posting(monkeypatch):
    rows = [{"text": "Engineer", "hostedUrl": GOOD_URL, "description": "<p>Python and Go</p>",
             "workplaceType": "remote", "categories": {"location": "India"}},
            {"text": "Trap", "hostedUrl": "https://evil.test/1", "description": "Python"}]
    monkeypatch.setattr(ats, "_read_json", lambda url, **_: rows)
    jobs = ats.fetch_company_board("lever:acme", {"confirmed_skills": ["Python", "Rust"]})
    assert [job["title"] for job in jobs] == ["Engineer"]
    assert jobs[0]["facts"]["skills"] == ["Python"] and jobs[0]["facts"]["is_remote"] is True
    assert jobs[0]["facts"]["remote_work_countries"] == ["India"]


# ---- email ----------------------------------------------------------------

def test_email_modes_fail_closed(capsys):
    local = {"USER_PRODUCT_LOCAL_MODE": "true", "USER_PRODUCT_PUBLIC_URL": "http://localhost:8000"}
    sender = create_email_sender(local)
    assert isinstance(sender, LocalLinkSender)
    asyncio.run(sender.send_verification(email="x@example.test", raw_token="t+1"))
    assert "http://localhost:8000/user-verify-email.html?token=t%2B1" in capsys.readouterr().out
    with pytest.raises(UserProductEmailUnavailable):
        create_email_sender({**local, "USER_PRODUCT_PUBLIC_URL": "https://app.example.test"})
    assert create_email_sender({}) is None
    smtp = {"USER_SMTP_HOST": "smtp.example.test", "USER_SMTP_FROM": "a@example.test"}
    with pytest.raises(UserProductEmailUnavailable):
        create_email_sender({**smtp, "USER_PRODUCT_PUBLIC_URL": "http://app.example.test"})
    assert isinstance(
        create_email_sender({**smtp, "USER_PRODUCT_PUBLIC_URL": "https://app.example.test"}),
        SMTPEmailSender)


# ---- worker scrape --------------------------------------------------------

def test_daily_scrape_runs_once_per_day_and_only_when_enabled(world):
    calls = []
    turn = lambda: asyncio.run(user_worker.run_once(
        world.database, adapters={"fake": lambda profile: calls.append(1) or []},
        submit=lambda *a, **k: ApplyResult("submitted")))
    turn()
    assert calls == []
    world.enable(auto_apply_enabled=False, daily_scrape_enabled=True)
    turn(), turn()
    assert calls == [1]


# ---- independent review, 2026-12-25 ---------------------------------------

@pytest.mark.parametrize("links", [
    ("https://boards.greenhouse.io/acme/jobs/1?gh_src=abc", "https://job-boards.greenhouse.io/acme/jobs/1"),
    ("https://jobs.lever.co/acme/ab-1/apply", "https://jobs.lever.co/Acme/ab-1?lever-source=x"),
    ("https://jobs.ashbyhq.com/acme/ab-1/application", "https://jobs.ashbyhq.com/acme/ab-1"),
    ("https://apply.workable.com/acme/j/AB1/apply/", "https://apply.workable.com/j/AB1"),
])
def test_one_posting_saved_under_two_links_is_sent_once(world, links):
    jobs = [world.add_job(url=link)[0] for link in links]
    world.enable()
    assert world.work()[0] == "submitted"
    assert world.work() == (None, [])
    sent = _attempts(world)[0]["job_id"]
    other = next(job for job in jobs if job != sent)
    assert world.clients["a"].post(f"{AUTO}/jobs/{other}").status_code == 409


def test_different_postings_have_different_keys():
    urls = [f"https://job-boards.greenhouse.io/{path}" for path in ("a/jobs/1", "a/jobs/2", "b/jobs/1")]
    assert len({ats.posting_key(url) for url in urls}) == 3


def _start(world, submit):
    async def turn():
        space = world.spaces["a"]
        async with world.database.transaction(space) as session:
            await apply_service.queue_matches(session, space)
        return await apply_service.run_next_attempt(world.database, None, space, submit=submit)
    return asyncio.run(turn())


def test_job_the_user_marked_applied_is_not_sent(world):
    job_id, _ = world.add_job()
    world.enable()
    track = lambda: world.clients["a"].put(f"/api/user/v1/tracker/{job_id}", json={"stage": "applied"})
    # Marked while the form is being filled in.
    outcome = _start(world, lambda url, *, before_click, **_: (
        track(), ApplyResult("submitted" if before_click() else "failed", "cancelled"))[1])
    assert outcome == "failed"
    # Marked while it waits in the queue.
    attempt = _attempts(world)[0]["id"]
    assert world.clients["a"].post(f"{AUTO}/attempts/{attempt}/retry", json={"answers": {}}).status_code == 202
    assert world.work() == (None, [])
    assert _attempts(world)[0]["reason_code"] == "already_applied"


def test_a_cancelled_and_retried_attempt_belongs_to_one_worker(world):
    """Two workers fill the same form; only the current claim may click."""
    world.add_job()
    world.enable()
    clicks = []

    def first(url, *, before_click, **_):
        path = f"{AUTO}/attempts/{_attempts(world)[0]['id']}"
        assert world.clients["a"].post(f"{path}/cancel").status_code == 200
        assert world.clients["a"].post(f"{path}/retry", json={"answers": {}}).status_code == 202

        def second(url, *, before_click, **_):
            clicks.append(("first", first_click()))  # the second form is still open
            clicks.append(("second", before_click()))
            return ApplyResult("submitted")

        first_click = before_click
        assert _start(world, second) == "submitted"
        return ApplyResult("failed", "cancelled")

    _start(world, first)  # submit runs in a thread, so it can start a second worker
    assert clicks == [("first", False), ("second", True)]
    assert _attempts(world)[0]["status"] == "submitted"


@pytest.mark.parametrize("change", [{"min_fit_score": 95}, {"include_unknown": False}])
def test_tightened_settings_drop_jobs_already_queued(world, change):
    world.add_job(eligibility="unknown", fit=90)
    world.enable(include_unknown=True)

    async def queue():
        async with world.database.transaction(world.spaces["a"]) as session:
            return await apply_service.queue_matches(session, world.spaces["a"])

    assert asyncio.run(queue()) == 1
    world.enable(**{"include_unknown": True, **change})
    assert world.work() == (None, [])
    assert _attempts(world) == []


def test_saved_answers_can_be_read_corrected_and_removed(world):
    client = world.clients["a"]
    saved = lambda who="a": world.clients[who].get(AUTO).json()["data"]["answers"]
    client.put(f"{AUTO}/answers", json={"answers": {"Need sponsorship?*": "Yes", "Notice": "30 days"}})
    assert saved() == {"need sponsorship": "Yes", "notice": "30 days"} and saved("b") == {}
    client.put(f"{AUTO}/answers", json={"answers": {"need sponsorship": "No", "notice": " "}})
    assert saved() == {"need sponsorship": "No"}


def test_database_errors_do_not_contain_cv_text(world):
    async def clash():
        async with world.database.transaction(world.spaces["a"]) as session:
            for _ in range(2):
                session.add(UserCV(id="same", workspace_id=world.spaces["a"], filename="x", object_storage_key="k",
                                   size_bytes=1, extracted_text="PRIVATE CV", **CV_EXTRA))

    with pytest.raises(Exception) as error:
        asyncio.run(clash())
    assert "PRIVATE CV" not in str(error.value)


@pytest.mark.parametrize("url", ["https://jobs.lever.co:99999/a/1", "https://jobs.lever.co:abc/a", "https://[bad/a"])
def test_malformed_scraped_link_breaks_nothing(world, url):
    from api.user_product.scraper_adapters import _job_url

    assert _job_url(url, "https://x.example/") is None
    world.add_job(url=url)
    world.enable()
    assert world.clients["a"].get(AUTO).status_code == 200
    assert world.work() == (None, [])


def test_large_feed_cleans_only_postings_that_can_match(monkeypatch):
    rows = [{"text": f"Chef {n}", "hostedUrl": f"{GOOD_URL}{n}", "description": "<p>Cook</p>"} for n in range(500)]
    rows += [{"text": f"Python dev {n}", "hostedUrl": f"{GOOD_URL}p{n}", "description": "x"} for n in range(500)]
    cleaned, real = [], ats._clean_text
    monkeypatch.setattr(ats, "_read_json", lambda url, **_: rows)
    monkeypatch.setattr(ats, "_clean_text", lambda v, n: cleaned.append(n) or real(v, n))
    jobs = ats.fetch_company_board("lever:acme", {"target_roles": ["Python"], "confirmed_skills": []})
    assert len(jobs) == ats.MAX_JOBS_PER_SOURCE == cleaned.count(30000)


def test_emails_go_out_before_anyones_slow_search(world, monkeypatch):
    order = []

    async def deliver(database, sender, *, workspace_id, max_messages):
        order.append("email")

    async def scrape(database, workspace_id, adapters):
        order.append("scrape")

    monkeypatch.setattr(user_worker, "deliver_lifecycle_email_outbox", deliver)
    monkeypatch.setattr(user_worker, "_daily_scrape", scrape)
    asyncio.run(user_worker.run_once(world.database, sender=object(), adapters={}))
    assert order == ["email", "email", "scrape", "scrape"]


def test_worker_survives_a_database_outage(monkeypatch):
    turns = []

    async def run_once(*args, **kwargs):
        turns.append(1)
        if len(turns) == 1:
            raise ConnectionError("down")
        raise KeyboardInterrupt

    class Database:
        async def dispose(self):
            pass

    monkeypatch.setattr(user_worker, "UserDatabase", Database)
    monkeypatch.setattr(user_worker, "run_once", run_once)
    monkeypatch.setattr(user_worker, "POLL_SECONDS", 0)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(user_worker.main(once=False))
    assert len(turns) == 2
