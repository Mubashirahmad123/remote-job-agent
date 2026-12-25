"""Auto-Apply's optional review before sending, and the record of what was sent."""

import asyncio
import contextlib
import os
import subprocess
import sys
import threading
import types
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import user_worker
from api.routers import user_auto_apply
from api.user_product import apply_service, draft_check, llm
from api.user_product.account_data import delete_account
from api.user_product.accounts import create_account_workspace
from api.user_product.apply_browser import ApplyResult
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.models import (
    ApplyAttempt, JobCheck, MaterialRecord, UserCV, utc_now,
)
from api.user_product.profiles import WorkspaceProfileRepository
from api.user_product.records import WorkspaceRecordsRepository
from api.user_product.schemas import ApproveApplicationRequest
from tests.test_user_product_automation_api import (  # noqa: F401 (world is a fixture)
    APPLICANT, AUTO, BAD_LETTER, CV_EXTRA, GOOD_LETTER, GOOD_URL, _attempts, world,
)

ADMIN_URL = os.getenv("USER_PRODUCT_TEST_ADMIN_URL")


def _run(world, action, label="a"):
    async def go():
        async with world.database.transaction(world.spaces[label]) as session:
            return await action(session, world.spaces[label])
    return asyncio.run(go())


def _letter(world, match_id, content="Dear Acme"):
    async def add(session, space):
        session.add(MaterialRecord(workspace_id=space, kind="cover_letter", title="Letter",
                                   content=content, match_id=match_id))
    _run(world, add)


def _await_review(world, **job):
    """One matching job waiting for the user's decision; returns its attempt."""
    job_id, match_id = world.add_job(**job)
    _letter(world, match_id)
    assert world.enable(review_before_send=True).status_code == 200
    assert world.work() == (None, [])
    attempt = next(item for item in _attempts(world) if item["job_id"] == job_id)
    assert attempt["status"] == "awaiting_review"
    return attempt


def _path(attempt, action):
    return f"{AUTO}/attempts/{attempt['id']}/{action}"


def _review(world, attempt, label="a"):
    return world.clients[label].get(_path(attempt, "review"))


def _approve(world, attempt, label="a", **changes):
    shown = _review(world, attempt).json()["data"]
    body = {"cv_id": shown["cv"]["id"] if shown["cv"] else "none", "cover_letter": shown["cover_letter"],
            "applicant": shown["applicant"], "answers": shown["answers"], **changes}
    return world.clients[label].post(_path(attempt, "approve"), json=body)


def _add_cv(world, name="new.pdf", active=True):
    async def add(session, space):
        if active:
            for cv in await session.scalars(select(UserCV).where(UserCV.workspace_id == space)):
                cv.is_active = False
            await session.flush()
        cv = UserCV(workspace_id=space, filename=name, object_storage_key=name, size_bytes=1,
                    extracted_text="x", is_active=active, **CV_EXTRA)
        session.add(cv)
        await session.flush()
        return cv.id
    return _run(world, add)


# ---- the setting ----------------------------------------------------------

def test_review_is_off_by_default_and_sending_stays_automatic(world):
    assert world.clients["a"].get(AUTO).json()["data"]["review_before_send"] is False
    world.add_job()
    world.enable()
    assert world.work()[0] == "submitted"


def test_a_page_that_does_not_know_the_setting_leaves_it_alone(world):
    world.enable(review_before_send=True)
    world.enable()
    assert world.clients["a"].get(AUTO).json()["data"]["review_before_send"] is True
    assert world.clients["b"].get(AUTO).json()["data"]["review_before_send"] is False


# ---- before approval ------------------------------------------------------

def test_nothing_is_sent_without_approval(world):
    attempt = _await_review(world)
    assert world.work() == (None, []) and world.work() == (None, [])
    # Turning the setting off does not decide for applications already shown.
    world.enable(review_before_send=False)
    assert world.work() == (None, [])
    data = world.clients["a"].get(AUTO).json()["data"]
    assert data["sent_today"] == 0 and data["attempts"][0]["id"] == attempt["id"]


def test_review_shows_everything_that_would_be_sent(world):
    attempt = _await_review(world)
    world.clients["a"].put(f"{AUTO}/answers", json={"answers": {"Notice": "30 days"}})
    data = _review(world, attempt).json()["data"]
    assert (data["title"], data["company"], data["url"]) == ("Engineer", "Acme", GOOD_URL)
    assert data["fit_score"] == 90 and data["fit_reasons"] == []
    assert data["cv"]["filename"] == "a.pdf"
    assert data["applicant"]["first_name"] == "Asha"
    assert data["answers"] == {"notice": "30 days"} and data["cover_letter"] == "Dear Acme"


def test_a_job_the_user_picked_waits_for_review_too(world):
    job_id, _ = world.add_job(fit=10)
    world.enable(review_before_send=True)
    assert world.clients["a"].post(f"{AUTO}/jobs/{job_id}").json()["data"]["status"] == "awaiting_review"
    assert world.work() == (None, [])
    assert _approve(world, _attempts(world)[0]).status_code == 202
    assert world.work()[0] == "submitted"


def test_switching_review_on_holds_what_was_already_queued(world):
    world.add_job()
    world.enable()
    _run(world, apply_service.queue_matches)
    assert _attempts(world)[0]["status"] == "queued"
    world.enable(review_before_send=True)
    assert world.work() == (None, [])
    assert _attempts(world)[0]["status"] == "awaiting_review"


def test_switching_review_on_while_a_form_is_open_prevents_the_click(world):
    world.add_job()
    world.enable()
    clicked = []

    def submit(url, *, before_click, **_):
        world.enable(review_before_send=True)
        clicked.append(before_click())
        return ApplyResult("submitted" if clicked[0] else "failed", "cancelled")

    _run(world, apply_service.queue_matches)
    asyncio.run(apply_service.run_next_attempt(world.database, None, world.spaces["a"], submit=submit))
    assert clicked == [False]
    attempt = _attempts(world)[0]
    assert attempt["status"] == "awaiting_review" and attempt["reason_code"] is None


def test_waiting_reviews_are_bounded_and_do_not_use_the_daily_limit(world, monkeypatch):
    monkeypatch.setattr(apply_service, "MAX_AWAITING_REVIEW", 3)
    for index in range(5):
        world.add_job(url=f"{GOOD_URL}{index}")
    world.enable(review_before_send=True, daily_limit=1)
    world.work(), world.work()
    waiting = _attempts(world)
    assert [item["status"] for item in waiting] == ["awaiting_review"] * 3
    attempted = {item["job_id"] for item in waiting}
    left = next(job["id"] for job in _jobs(world) if job["id"] not in attempted)
    assert world.clients["a"].post(f"{AUTO}/jobs/{left}").status_code == 409
    # The limit still applies when they are sent.
    assert [_approve(world, item).status_code for item in waiting[:2]] == [202, 202]
    assert [world.work()[0], world.work()[0]] == ["submitted", None]


def _jobs(world):
    from api.user_product.models import JobObservation

    async def read(session, space):
        return [{"id": key} for key in await session.scalars(
            select(JobObservation.id).where(JobObservation.workspace_id == space))]
    return _run(world, read)


def test_jobs_that_stop_matching_leave_the_review_list(world):
    attempt = _await_review(world)
    world.evaluate_again(attempt["job_id"], fit=10)
    assert _approve(world, attempt).status_code == 409
    world.work()
    assert _attempts(world) == []


def test_a_job_marked_applied_leaves_the_review_list(world):
    attempt = _await_review(world)
    world.clients["a"].put(f"/api/user/v1/tracker/{attempt['job_id']}", json={"stage": "applied"})
    assert _approve(world, attempt).status_code == 409
    world.work()
    assert (_attempts(world)[0]["status"], _attempts(world)[0]["reason_code"]) == ("cancelled", "already_applied")


# ---- approval -------------------------------------------------------------

def test_exactly_the_approved_version_is_sent_after_later_edits(world):
    attempt = _await_review(world)
    world.clients["a"].put(f"{AUTO}/answers", json={"answers": {"Notice": "30 days"}})
    assert _approve(world, attempt, cover_letter="My own words").status_code == 202
    _add_cv(world)
    world.enable(review_before_send=True, applicant={**APPLICANT, "first_name": "Changed"})
    world.clients["a"].put(f"{AUTO}/answers", json={"answers": {"Notice": "90 days"}})
    outcome, calls = world.work()
    assert outcome == "submitted"
    assert calls[0]["cv_path"].name == "a.pdf" and calls[0]["cover_letter"] == "My own words"
    assert calls[0]["applicant"]["full_name"] == "Asha Rao"
    assert calls[0]["answers"] == {"notice": "30 days"}


def test_approving_twice_sends_once(world):
    attempt = _await_review(world)
    body = {"cv_id": _review(world, attempt).json()["data"]["cv"]["id"], "cover_letter": "",
            "applicant": APPLICANT, "answers": {}}
    codes = [world.clients["a"].post(_path(attempt, "approve"), json=body).status_code for _ in range(2)]
    assert codes == [202, 409]
    assert world.work()[0] == "submitted"
    assert world.clients["a"].post(_path(attempt, "approve"), json=body).status_code == 409
    assert world.work() == (None, [])


def test_an_approved_empty_letter_is_not_replaced_by_a_generated_one(world, monkeypatch):
    async def write(*args):
        raise AssertionError("wrote a letter the user did not approve")
    monkeypatch.setattr(apply_service, "_write_cover_letter", write)
    attempt = _await_review(world)
    assert _approve(world, attempt, cover_letter="").status_code == 202
    outcome, calls = world.work()
    assert outcome == "submitted" and calls[0]["cover_letter"] == ""


def test_deleted_cv_returns_the_application_to_review(world):
    attempt = _await_review(world)
    assert _approve(world, attempt, cover_letter="My own words").status_code == 202
    _add_cv(world)

    async def remove(session, space):
        await session.execute(delete(UserCV).where(UserCV.workspace_id == space, UserCV.filename == "a.pdf"))
    _run(world, remove)
    assert world.work() == (None, []) and world.work() == (None, [])
    back = _attempts(world)[0]
    assert (back["status"], back["reason_code"]) == ("awaiting_review", "cv_deleted")
    shown = _review(world, attempt).json()["data"]
    assert shown["cv"]["filename"] == "new.pdf" and shown["cover_letter"] == "My own words"
    assert _approve(world, attempt).status_code == 202
    assert world.work()[1][0]["cv_path"].name == "new.pdf"


def test_changed_match_returns_the_application_to_review(world):
    attempt = _await_review(world)
    assert _approve(world, attempt).status_code == 202
    world.evaluate_again(attempt["job_id"], eligibility="fail")
    assert world.work() == (None, []) and world.work() == (None, [])
    back = _attempts(world)[0]
    assert (back["status"], back["reason_code"]) == ("awaiting_review", "match_changed")
    assert _approve(world, attempt).status_code == 409
    world.evaluate_again(attempt["job_id"])
    assert _approve(world, attempt).status_code == 202
    assert world.work()[0] == "submitted"


@pytest.mark.parametrize(("changes", "code"), [
    ({"cv_id": "missing"}, 409), ({"applicant": {**APPLICANT, "phone": " "}}, 409),
    ({"applicant": {**APPLICANT, "admin": "x"}}, 422), ({"cover_letter": "x" * 50001}, 422),
])
def test_incomplete_approval_is_refused(world, changes, code):
    attempt = _await_review(world)
    assert _approve(world, attempt, **changes).status_code == code
    assert world.work() == (None, [])


def test_another_workspaces_cv_cannot_be_approved(world):
    attempt = _await_review(world)

    async def cv_of_b(session, space):
        return await session.scalar(select(UserCV.id).where(UserCV.workspace_id == space))
    assert _approve(world, attempt, cv_id=_run(world, cv_of_b, "b")).status_code == 409


def test_approval_needs_auto_apply_to_be_on(world):
    attempt = _await_review(world)
    world.enable(auto_apply_enabled=False)
    assert _approve(world, attempt).status_code == 409


def test_answers_to_new_questions_join_the_approved_version(world):
    attempt = _await_review(world)
    assert _approve(world, attempt, cover_letter="My own words").status_code == 202
    question = {"label": "Notice?*", "type": "text", "options": []}
    assert world.work(ApplyResult("needs_user", "questions", [question]), click=False)[0] == "needs_user"
    world.enable(applicant={**APPLICANT, "first_name": "Changed"})
    assert world.clients["a"].post(
        _path(attempt, "retry"), json={"answers": {"Notice?*": "30 days"}}).status_code == 202
    outcome, calls = world.work()
    assert outcome == "submitted" and calls[0]["answers"] == {"notice": "30 days"}
    assert calls[0]["cover_letter"] == "My own words" and calls[0]["applicant"]["first_name"] == "Asha"


def test_cancelling_withdraws_the_approval(world):
    attempt = _await_review(world)
    assert _approve(world, attempt).status_code == 202
    assert world.clients["a"].post(_path(attempt, "cancel")).status_code == 200
    assert world.clients["a"].post(_path(attempt, "retry"), json={"answers": {}}).status_code == 202
    assert _attempts(world)[0]["status"] == "awaiting_review"
    assert world.work() == (None, [])


def test_skipping_is_final(world):
    attempt = _await_review(world)
    client = world.clients["a"]
    assert client.post(_path(attempt, "skip")).status_code == 200
    assert client.post(_path(attempt, "skip")).status_code == 409
    assert _attempts(world)[0]["reason_code"] == "skipped"
    assert client.post(_path(attempt, "retry"), json={"answers": {}}).status_code == 409
    assert client.post(f"{AUTO}/jobs/{attempt['job_id']}").status_code == 409
    world.enable(review_before_send=False)
    assert world.work() == (None, [])


def _close(world, job_id, state="closed"):
    async def add(session, space):
        session.add(JobCheck(workspace_id=space, job_id=job_id, state=state))
    _run(world, add)


@pytest.mark.parametrize("picked", [False, True])
@pytest.mark.parametrize(("state", "code"), [("closed", 409), ("unknown", 202), ("open", 202)])
def test_a_job_known_to_be_closed_cannot_be_approved(world, picked, state, code):
    if picked:
        job_id, _ = world.add_job(fit=10)
        world.enable(review_before_send=True)
        attempt = world.clients["a"].post(f"{AUTO}/jobs/{job_id}").json()["data"]
    else:
        attempt = _await_review(world)
    _close(world, attempt["job_id"], state)
    answer = _approve(world, attempt)
    assert answer.status_code == code
    if code == 409:
        assert "closed" in answer.json()["detail"]
        assert world.work() == (None, [])


@pytest.mark.parametrize("picked", [False, True])
def test_a_job_that_closes_after_approval_comes_back_saying_so(world, picked):
    if picked:
        job_id, _ = world.add_job(fit=10)
        world.enable(review_before_send=True)
        attempt = world.clients["a"].post(f"{AUTO}/jobs/{job_id}").json()["data"]
    else:
        attempt = _await_review(world)
    assert _approve(world, attempt).status_code == 202
    _close(world, attempt["job_id"])
    assert world.work() == (None, [])
    assert (_attempts(world)[0]["status"], _attempts(world)[0]["reason_code"]) == ("awaiting_review", "job_closed")


# ---- the letter, written before the review -------------------------------

def _worker_turn(world):
    calls = []

    def submit(url, *, before_click, **kwargs):
        calls.append(kwargs)
        return ApplyResult("submitted" if before_click() else "failed", "cancelled")
    asyncio.run(user_worker.run_once(world.database, custody=world.custody, adapters={}, submit=submit))
    return calls


@pytest.fixture
def writer(world, monkeypatch):
    """A fake AI provider. It proves no transaction is open while it answers."""
    state = types.SimpleNamespace(calls=0, answer="Dear Acme, written for you", open=0)
    real = world.database.transaction

    @contextlib.asynccontextmanager
    async def counted(*args):
        async with real(*args) as session:
            state.open += 1
            try:
                yield session
            finally:
                state.open -= 1

    async def complete(self, system, user):
        state.calls += 1
        assert state.open == 0, "a database transaction is open during the AI call"
        if isinstance(state.answer, Exception):
            raise state.answer
        return state.answer
    monkeypatch.setattr(world.database, "transaction", counted)
    monkeypatch.setattr(llm.ProviderClient, "complete", complete)
    return state


def _key(world):
    assert world.clients["a"].put(
        "/api/user/v1/settings/integrations/groq", json={"secret": "user-key-123456"}).status_code in (200, 201)


def test_the_letter_is_written_before_the_review_and_sent_as_read(world, writer):
    world.add_job()
    world.enable(review_before_send=True)
    _key(world)
    assert _worker_turn(world) == [] and writer.calls == 1
    attempt = _attempts(world)[0]
    shown = _review(world, attempt).json()["data"]
    assert shown["cover_letter"] == writer.answer
    assert shown["letter"] == {"state": "ready", "warnings": []}
    assert _approve(world, attempt).status_code == 202
    writer.answer = "Another letter"
    assert _worker_turn(world)[0]["cover_letter"] == "Dear Acme, written for you"
    assert writer.calls == 1


def test_a_flagged_letter_is_shown_with_its_warnings_and_sent_once_approved(world, writer):
    world.add_job()
    world.enable(review_before_send=True)
    _key(world)
    writer.answer = BAD_LETTER
    _worker_turn(world)
    attempt = _attempts(world)[0]
    assert (attempt["reason_code"], attempt["letter_code"]) == (None, None)
    shown = _review(world, attempt).json()["data"]
    assert shown["cover_letter"] == BAD_LETTER and shown["letter"]["state"] == "ready"
    assert [item["type"] for item in shown["letter"]["warnings"]] == ["experience", "skill"]
    assert all(item["message"] and item["quote"] for item in shown["letter"]["warnings"])
    assert _approve(world, attempt).status_code == 202
    assert _worker_turn(world)[0]["cover_letter"] == BAD_LETTER
    assert (_attempts(world)[0]["status"], _attempts(world)[0]["letter_code"]) == ("submitted", None)


def test_the_same_flagged_letter_is_never_sent_without_review(world, writer):
    world.add_job()
    world.enable()
    _key(world)
    writer.answer = BAD_LETTER
    assert _worker_turn(world)[0]["cover_letter"] == ""
    assert _attempts(world)[0]["letter_code"] == "letter_unsupported"


def test_a_flagged_letter_approved_before_is_not_sent_after_cancelling_and_leaving_review(world):
    attempt = _await_review(world)
    assert _approve(world, attempt, cover_letter=BAD_LETTER).status_code == 202
    world.clients["a"].post(_path(attempt, "cancel"))
    world.enable(review_before_send=False)
    world.clients["a"].post(_path(attempt, "retry"), json={"answers": {}})
    assert world.work()[1][0]["cover_letter"] == ""


def test_the_review_is_checked_after_the_database_is_released(world, writer, monkeypatch):
    attempt = _await_review(world)
    seen, real = [], draft_check.unsupported_claims

    def check(*args, **kwargs):
        seen.append((writer.open, threading.current_thread().name))
        return real(*args, **kwargs)
    monkeypatch.setattr(draft_check, "unsupported_claims", check)
    assert _review(world, attempt).json()["data"]["letter"]["warnings"] == []
    assert len(seen) == 1 and seen[0][0] == 0 and seen[0][1].startswith("user-draft-check")


def test_without_a_cv_the_letter_counts_as_not_checked(world):
    attempt = _await_review(world)

    async def remove(session, space):
        await session.execute(delete(UserCV).where(UserCV.workspace_id == space))
    _run(world, remove)
    shown = _review(world, attempt).json()["data"]
    assert shown["cv"] is None and shown["letter"] == {"state": "ready", "warnings": None}


def test_a_letter_that_cannot_be_checked_says_so_and_the_user_may_still_approve_it(world, monkeypatch):
    attempt = _await_review(world)

    def broken(*args, **kwargs):
        raise RuntimeError("the check failed")
    monkeypatch.setattr(draft_check, "unsupported_claims", broken)
    shown = _review(world, attempt).json()["data"]
    assert shown["cover_letter"] == "Dear Acme" and shown["letter"]["warnings"] is None
    assert _approve(world, attempt).status_code == 202
    assert world.work()[1][0]["cover_letter"] == "Dear Acme"


@pytest.mark.parametrize(("status_code", "code"), [
    (409, "letter_key"), (429, "letter_quota"), (502, "letter_failed")])
def test_the_review_keeps_why_a_letter_failed_and_still_leaves_when_stale(world, writer, status_code, code):
    job_id, _ = world.add_job()
    world.enable(review_before_send=True)
    _key(world)
    writer.answer = llm.ProviderError("x", status_code=status_code)
    _worker_turn(world)
    attempt = _attempts(world)[0]
    assert (attempt["reason_code"], attempt["letter_code"]) == (None, code)
    writer.answer = GOOD_LETTER
    _worker_turn(world)
    assert _attempts(world)[0]["letter_code"] is None
    writer.answer = llm.ProviderError("x", status_code=status_code)
    world.evaluate_again(job_id, fit=10)
    _worker_turn(world)
    assert _attempts(world) == []


def test_one_letter_is_written_per_turn(world, writer):
    for index in range(3):
        world.add_job(url=f"{GOOD_URL}{index}")
    world.enable(review_before_send=True)
    _key(world)
    counts = []
    for _ in range(4):
        _worker_turn(world)
        counts.append(writer.calls)
    assert counts == [1, 2, 3, 3]


def test_a_letter_that_cannot_be_written_is_said_and_not_tried_forever(world, writer):
    world.add_job()
    world.enable(review_before_send=True)
    _key(world)
    writer.answer = llm.ProviderError("down")
    state = lambda: _review(world, _attempts(world)[0]).json()["data"]["letter"]["state"]
    _worker_turn(world)
    assert state() == "preparing"
    for _ in range(4):
        _worker_turn(world)
    assert writer.calls == 3 and state() == "failed"
    assert _approve(world, _attempts(world)[0], cover_letter="Mine").status_code == 202
    assert _worker_turn(world)[0]["cover_letter"] == "Mine"


def test_without_a_key_the_review_says_why_there_is_no_letter(world, writer):
    world.add_job()
    world.enable(review_before_send=True)
    _worker_turn(world)
    attempt = _attempts(world)[0]
    assert _review(world, attempt).json()["data"]["letter"]["state"] == "no_key"
    assert writer.calls == 0


def test_a_letter_the_user_removed_is_not_written_again(world, writer):
    world.add_job()
    world.enable(review_before_send=True)
    _key(world)
    _worker_turn(world)
    attempt = _attempts(world)[0]
    assert _approve(world, attempt, cover_letter="").status_code == 202
    world.evaluate_again(attempt["job_id"], fit=10)
    _worker_turn(world), _worker_turn(world)
    shown = _review(world, attempt).json()["data"]
    assert (shown["cover_letter"], shown["letter"]["state"], writer.calls) == ("", "none", 1)


def test_two_workers_do_not_write_the_same_letter(world, writer, monkeypatch):
    world.add_job()
    world.enable(review_before_send=True)
    _key(world)
    _run(world, apply_service.queue_matches)
    prepare = lambda: apply_service.prepare_review(world.database, world.custody, world.spaces["a"])
    first = llm.ProviderClient.complete

    async def second_worker_arrives(self, system, user):
        letter = await first(self, system, user)
        await prepare()
        return letter
    monkeypatch.setattr(llm.ProviderClient, "complete", second_worker_arrives)
    asyncio.run(prepare())
    assert writer.calls == 1


@pytest.mark.parametrize("letter", ["My own words", ""])
def test_an_old_saved_cover_letter_is_never_part_of_an_approval(world, letter):
    attempt = _await_review(world)
    saved = {"Cover letter*": "Old letter", "Notice": "30 days"}
    world.clients["a"].put(f"{AUTO}/answers", json={"answers": saved})
    assert _review(world, attempt).json()["data"]["answers"] == {"notice": "30 days"}
    assert _approve(world, attempt, cover_letter=letter, answers=saved).status_code == 202
    outcome, calls = world.work()
    assert outcome == "submitted"
    assert calls[0]["cover_letter"] == letter and calls[0]["answers"] == {"notice": "30 days"}


COVER_QUESTION = {"label": "Cover letter*", "type": "textarea", "options": []}


@pytest.mark.parametrize("letter", ["My own words", ""])
def test_a_letter_given_when_the_form_asks_is_used_for_that_application(world, letter):
    attempt = _await_review(world)
    assert _approve(world, attempt, cover_letter=letter).status_code == 202
    world.work(ApplyResult("needs_user", "questions", [COVER_QUESTION]), click=False)
    assert world.clients["a"].post(
        _path(attempt, "retry"), json={"answers": {"Cover letter*": "Asked for"}}).status_code == 202
    outcome, calls = world.work()
    assert outcome == "submitted" and calls[0]["cover_letter"] == "Asked for"


def test_a_letter_typed_for_one_employer_never_reaches_another(world):
    world.add_job()
    world.enable()
    world.work(ApplyResult("needs_user", "questions", [COVER_QUESTION]), click=False)
    world.clients["a"].post(_path(_attempts(world)[0], "retry"), json={
        "answers": {"Cover letter*": BAD_LETTER, "Notice": "30 days"}})
    assert world.clients["a"].get(AUTO).json()["data"]["answers"] == {"notice": "30 days"}
    # The user's own words are sent as typed; the draft check is for unread AI letters.
    outcome, calls = world.work()
    assert (outcome, calls[0]["cover_letter"]) == ("submitted", BAD_LETTER)
    world.add_job(url="https://boards.greenhouse.io/other/jobs/99")
    calls = world.work()[1]
    assert calls[0]["cover_letter"] == "" and calls[0]["answers"] == {"notice": "30 days"}


def test_a_letter_saved_as_an_answer_long_ago_is_not_sent(world):
    world.add_job()
    world.enable()
    world.clients["a"].put(f"{AUTO}/answers", json={"answers": {
        "Cover letter*": "Dear Other Company", "Will you send a cover letter?": "Yes", "Notice": "30 days"}})
    calls = world.work()[1]
    assert calls[0]["answers"] == {"will you send a cover letter": "Yes", "notice": "30 days"}


def test_a_yes_no_answer_about_a_letter_does_not_become_the_letter(world):
    attempt = _await_review(world)
    assert _approve(world, attempt).status_code == 202
    question = {"label": "Will you send a cover letter?", "type": "select", "options": ["Yes", "No"]}
    world.work(ApplyResult("needs_user", "questions", [question]), click=False)
    world.clients["a"].post(_path(attempt, "retry"), json={"answers": {question["label"]: "Yes"}})
    calls = world.work()[1]
    assert calls[0]["cover_letter"] == "Dear Acme"
    assert calls[0]["answers"] == {"will you send a cover letter": "Yes"}


def test_a_letter_given_before_review_was_switched_on_is_shown_in_the_review(world):
    world.add_job()
    world.enable()
    world.work(ApplyResult("needs_user", "questions", [COVER_QUESTION]), click=False)
    world.enable(review_before_send=True)
    attempt = _attempts(world)[0]
    world.clients["a"].post(_path(attempt, "retry"), json={"answers": {"Cover letter*": "Asked for"}})
    assert _review(world, attempt).json()["data"]["cover_letter"] == "Asked for"


@pytest.mark.parametrize("paused_by", ["user", "server"])
def test_no_letter_is_written_or_promised_while_applications_are_paused(world, writer, monkeypatch, paused_by):
    world.add_job()
    world.enable(review_before_send=True)
    _key(world)
    _run(world, apply_service.queue_matches)
    if paused_by == "user":
        world.enable(auto_apply_enabled=False)
    else:
        monkeypatch.setenv("USER_AUTO_APPLY_ENABLED", "false")
    _worker_turn(world)
    assert writer.calls == 0
    assert _review(world, _attempts(world)[0]).json()["data"]["letter"]["state"] == "paused"


# ---- the record -----------------------------------------------------------

@pytest.mark.parametrize("review", [False, True])
@pytest.mark.parametrize("result", ["submitted", "unconfirmed"])
def test_every_click_keeps_what_was_sent(world, review, result):
    if review:
        assert _approve(world, _await_review(world)).status_code == 202
    else:
        _letter(world, world.add_job()[1])
        world.enable()
    assert world.work(ApplyResult(result))[0] == result
    world.enable(applicant={**APPLICANT, "first_name": "Changed"})
    attempt = _attempts(world)[0]
    assert attempt["has_sent_record"] is True and attempt["submitted_at"]
    sent = world.clients["a"].get(_path(attempt, "sent")).json()["data"]
    assert sent["cv_name"] == "a.pdf" and sent["cover_letter"] == "Dear Acme"
    assert sent["applicant"]["first_name"] == "Asha" and sent["answers"] == {}
    assert sent["sent_at"] == attempt["submitted_at"]


def test_the_record_holds_only_what_the_form_took(world):
    world.add_job()
    world.enable()

    def submit(url, *, before_click, written, **_):
        written.update(applicant={"Email": "a@example.test"}, answers={"Notice?": "30 days"}, cover_letter="")
        return ApplyResult("submitted" if before_click() else "failed")

    _run(world, apply_service.queue_matches)
    asyncio.run(apply_service.run_next_attempt(world.database, None, world.spaces["a"], submit=submit))
    sent = world.clients["a"].get(_path(_attempts(world)[0], "sent")).json()["data"]
    assert sent["applicant"] == {"Email": "a@example.test"} and sent["answers"] == {"Notice?": "30 days"}


def test_an_attempt_that_never_clicked_has_no_record(world):
    world.add_job()
    world.enable()
    world.work(ApplyResult("needs_user", "captcha"), click=False)
    attempt = _attempts(world)[0]
    assert attempt["has_sent_record"] is False
    assert world.clients["a"].get(_path(attempt, "sent")).status_code == 404


# ---- isolation ------------------------------------------------------------

def test_another_workspace_gets_404_and_writes_need_csrf(world):
    attempt = _await_review(world)
    other = world.clients["b"]
    assert _review(world, attempt, "b").status_code == 404
    assert _approve(world, attempt, "b").status_code == 404
    assert other.post(_path(attempt, "skip")).status_code == 404
    assert other.get(_path(attempt, "sent")).status_code == 404
    assert _attempts(world)[0]["status"] == "awaiting_review"
    del world.clients["a"].headers["X-CSRF-Token"]
    assert _approve(world, attempt).status_code == 403
    assert world.clients["a"].post(_path(attempt, "skip")).status_code == 403


# ---- PostgreSQL -----------------------------------------------------------

needs_postgres = pytest.mark.skipif(not ADMIN_URL, reason="USER_PRODUCT_TEST_ADMIN_URL is not configured")


async def _as_admin(*statements, database=None):
    """Run statements one by one, outside a transaction; return the last rows."""
    engine = create_async_engine(
        make_url(ADMIN_URL).set(database=database) if database else ADMIN_URL,
        isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            for statement in statements:
                result = await connection.exec_driver_sql(statement)
            return list(result) if result.returns_rows else []
    finally:
        await engine.dispose()


@needs_postgres
def test_two_approvals_at_once_queue_one_application():
    """SQLite cannot run these side by side. The app's own kind of login is used."""
    role, secret = f"up_race_{uuid.uuid4().hex}", uuid.uuid4().hex

    async def scenario():
        await _as_admin(
            f"CREATE ROLE {role} LOGIN PASSWORD '{secret}' NOSUPERUSER NOBYPASSRLS",
            f"GRANT USAGE ON SCHEMA public TO {role}",
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}")
        database = UserDatabase(make_url(ADMIN_URL).set(
            username=role, password=secret).render_as_string(hide_password=False))
        account = workspace = None
        try:
            async with database.transaction() as session:
                account, workspace = await create_account_workspace(
                    session, email=f"{role}@example.test", password_hash="x")
            space = workspace.id
            async with database.transaction(space) as session:
                profile = await WorkspaceProfileRepository(session, space).create_version({"profession": "software_it"})
                repo = WorkspaceRecordsRepository(session, space)
                job = await repo.add_job(title="T", company="C", url=GOOD_URL, description="", facts={})
                run = await repo.create_run(profile_version_id=profile.id)
                await repo.add_match(run_id=run.id, job_id=job.id, profile_version_id=profile.id, eligibility="pass",
                                     eligibility_reasons=[], fit_score=90, fit_reasons=[])
                cv = UserCV(workspace_id=space, filename="a.pdf", object_storage_key="k", size_bytes=1,
                            is_active=True, **CV_EXTRA)
                session.add(cv)
                settings = await apply_service.automation(session, space)
                settings.auto_apply_enabled = settings.review_before_send = True
                await session.flush()
                assert await apply_service.queue_matches(session, space) == 1
                attempt = await session.scalar(select(ApplyAttempt).where(ApplyAttempt.workspace_id == space))
                assert attempt.status == "awaiting_review"
            identity = SessionIdentity(account.id, space, "", True, utc_now(), "")
            body = ApproveApplicationRequest(cv_id=cv.id, cover_letter="", applicant=APPLICANT, answers={})
            results = await asyncio.gather(*(
                user_auto_apply.approve_attempt(attempt.id, body, None, identity, database) for _ in range(4)
            ), return_exceptions=True)
            refused = [item for item in results if isinstance(item, HTTPException)]
            assert len(refused) == 3 and {item.status_code for item in refused} == {409}
        finally:
            try:
                if workspace is not None:
                    async with database.transaction(workspace.id) as session:
                        await delete_account(session, account_id=account.id, workspace_id=workspace.id)
            finally:
                await database.dispose()
                await _as_admin(f"DROP OWNED BY {role}", f"DROP ROLE {role}")
    asyncio.run(scenario())


@needs_postgres
def test_downgrade_never_sends_what_was_waiting_or_approved():
    """The older code ignores approvals, so unsent ones are stopped. Uses its own database."""
    name = f"up_downgrade_{uuid.uuid4().hex}"
    url = make_url(ADMIN_URL).set(database=name).render_as_string(hide_password=False)

    def alembic(*arguments):
        done = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic-user.ini", *arguments],
            cwd=Path(__file__).resolve().parents[1], env={**os.environ, "USER_DATABASE_URL": url},
            capture_output=True, text=True)
        assert done.returncode == 0, done.stderr

    asyncio.run(_as_admin(f"CREATE DATABASE {name}"))
    try:
        alembic("upgrade", "0013_review_before_send")
        rows = [("awaiting_review", "null"), ("queued", "now()"), ("running", "now()"), ("submitting", "now()"),
                ("submitted", "now()"), ("queued", "null")]
        asyncio.run(_as_admin(
            "INSERT INTO user_accounts(id, email, password_hash) VALUES ('x', 'x@example.test', 'x')",
            "INSERT INTO workspaces(id, account_id) VALUES ('w', 'x')",
            "INSERT INTO workspace_automation(workspace_id, auto_apply_enabled, review_before_send) "
            "VALUES ('w', true, true)",
            *(statement for n, (status, approved) in enumerate(rows) for statement in (
                "INSERT INTO job_observations(id, workspace_id, title, company, facts_json) "
                f"VALUES ('{n}', 'w', 't', 'c', '{{}}')",
                "INSERT INTO apply_attempts(id, workspace_id, job_id, posting_key, status, approved_at) "
                f"VALUES ('{n}', 'w', '{n}', '{n}', '{status}', {approved})")),
            database=name))
        alembic("downgrade", "-1")
        left = asyncio.run(_as_admin("SELECT status FROM apply_attempts ORDER BY id", database=name))
        assert [row[0] for row in left] == [
            "cancelled", "cancelled", "cancelled", "submitting", "submitted", "queued"]
        assert asyncio.run(_as_admin(
            "SELECT auto_apply_enabled FROM workspace_automation", database=name))[0][0] is False
        assert all(row[0] for row in asyncio.run(_as_admin(
            "SELECT relforcerowsecurity FROM pg_class WHERE relname IN ('apply_attempts', 'workspace_automation')",
            database=name)))
        alembic("upgrade", "0013_review_before_send")
    finally:
        asyncio.run(_as_admin(f"DROP DATABASE {name} WITH (FORCE)"))
