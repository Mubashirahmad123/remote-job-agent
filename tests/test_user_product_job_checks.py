"""Offline coverage for the "still open?" check of saved jobs. HTTP is always faked."""

import asyncio
import json
import time
import types
from datetime import timedelta

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update

import user_worker
from api.routers import user_jobs
from api.user_product import apply_service, job_checks, scraper_adapters
from api.user_product.accounts import create_account_workspace
from api.user_product.auth import issue_session
from api.user_product.database import UserDatabase
from api.user_product.models import (
    ApplyAttempt, Base, JobApplication, JobCheck, WorkspaceAutomation, utc_now,
)
from api.user_product.profiles import WorkspaceProfileRepository
from api.user_product.records import WorkspaceRecordsRepository

UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
OTHER = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
GREENHOUSE = "https://boards.greenhouse.io/Acme/jobs/123"
LEVER = f"https://jobs.lever.co/Acme/{UUID}"
ASHBY = f"https://jobs.ashbyhq.com/Acme/{UUID}/application"
WORKABLE = "https://apply.workable.com/acme/j/AB12CD34EF/"
ALL = (GREENHOUSE, LEVER, ASHBY, WORKABLE)
OPEN = {
    GREENHOUSE: {"id": 123}, LEVER: {"id": UUID},
    ASHBY: {"jobs": [{"id": OTHER}, {"id": UUID}]},
    WORKABLE: {"jobs": [{"shortcode": "AB12CD34EF"}]},
}


class Response:
    def __init__(self, status=200, payload=None, body=None):
        self.status_code = status
        self._body = json.dumps(payload).encode() if body is None else body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError("no", response=self)

    def iter_content(self, chunk_size):
        yield self._body


BOARDS = {
    "https://boards-api.greenhouse.io/v1/boards/acme": {"name": "Acme", "content": ""},
    "https://api.lever.co/v0/postings/acme?mode=json&limit=1": [{"id": OTHER}],
}


def _gone(url):
    """The posting is gone, but its company's board still answers."""
    board = BOARDS.get(url.replace("Acme", "acme"))
    return Response(404) if board is None else Response(payload=board)


@pytest.fixture
def http(monkeypatch):
    """Answer every request with ``http.answer`` and record what was asked."""
    fake = types.SimpleNamespace(answer=Response(500), calls=[])

    def get(url, **kwargs):
        fake.calls.append((url, kwargs))
        answer = fake.answer(url) if callable(fake.answer) else fake.answer
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(scraper_adapters.requests, "get", get)
    return fake


# ---- one posting ----------------------------------------------------------

@pytest.mark.parametrize(("url", "asked"), [
    (GREENHOUSE, "https://boards-api.greenhouse.io/v1/boards/Acme/jobs/123"),
    ("https://boards.greenhouse.io/embed/job_app?for=Acme&token=123",
     "https://boards-api.greenhouse.io/v1/boards/Acme/jobs/123"),
    (LEVER, f"https://api.lever.co/v0/postings/Acme/{UUID}"),
    (LEVER.replace("jobs.", "jobs.eu."), f"https://api.eu.lever.co/v0/postings/Acme/{UUID}"),
    (ASHBY, "https://api.ashbyhq.com/posting-api/job-board/Acme"),
    (WORKABLE, "https://apply.workable.com/api/v1/widget/accounts/acme"),
])
def test_an_open_posting_is_asked_for_on_a_fixed_host(http, url, asked):
    http.answer = Response(payload=next(
        body for known, body in OPEN.items()
        if job_checks.detect_platform(known) == job_checks.detect_platform(url)))
    assert job_checks.check_posting(url) == "open"
    [(requested, options)] = http.calls
    assert requested == asked
    assert options["allow_redirects"] is False and options["timeout"] == scraper_adapters.REQUEST_TIMEOUT


@pytest.mark.parametrize("url", [GREENHOUSE, LEVER])
@pytest.mark.parametrize("status", [404, 410])
def test_a_posting_missing_from_a_live_board_is_closed(http, url, status):
    http.answer = lambda asked: _gone(asked) if _gone(asked).status_code == 200 else Response(status)
    assert job_checks.check_posting(url) == "closed"


@pytest.mark.parametrize("url", [GREENHOUSE, LEVER])
@pytest.mark.parametrize("board", [
    Response(404), Response(410), Response(302, body=b""), Response(403), Response(429), Response(500),
    Response(payload=[]), Response(payload={}), Response(body=b"<html>"), requests.Timeout("slow"),
], ids=lambda value: getattr(value, "status_code", "timeout"))
def test_a_missing_posting_is_unknown_unless_its_board_answers(http, url, board):
    """A renamed or removed board makes every one of its postings a 404."""
    http.answer = lambda asked: Response(404) if _gone(asked).status_code == 404 else board
    assert job_checks.check_posting(url) == "unknown"
    assert len(http.calls) == 2


@pytest.mark.parametrize(("url", "payload"), [
    (ASHBY, {"jobs": [{"id": OTHER}]}), (WORKABLE, {"jobs": [{"shortcode": "ZZ"}]}),
])
def test_absent_from_a_read_board_is_closed(http, url, payload):
    http.answer = Response(payload=payload)
    assert job_checks.check_posting(url) == "closed"


@pytest.mark.parametrize("url", ALL)
@pytest.mark.parametrize("answer", [
    Response(301, payload={"jobs": [{"id": OTHER, "shortcode": "ZZ"}]}), Response(302, body=b""),
    Response(401), Response(403), Response(429), Response(500), Response(503),
    Response(body=b"<html>"), Response(payload=None), Response(payload=[]), Response(payload={}),
    Response(payload={"jobs": []}), Response(payload={"jobs": "x"}), Response(payload={"jobs": [1]}),
    Response(payload={"jobs": [{"title": "no id"}]}), Response(payload={"id": "another"}),
    Response(body=b"x" * (scraper_adapters.MAX_RESPONSE_BYTES + 1)),
    requests.Timeout("slow"), requests.ConnectionError("down"),
], ids=lambda value: getattr(value, "status_code", type(value).__name__))
def test_nothing_but_a_definite_answer_says_closed(http, url, answer):
    http.answer = answer
    assert job_checks.check_posting(url) == "unknown"


@pytest.mark.parametrize("url", [ASHBY, WORKABLE])
def test_a_missing_board_does_not_close_its_postings(http, url):
    http.answer = Response(404)
    assert job_checks.check_posting(url) == "unknown"


def test_the_eu_greenhouse_site_is_never_closed_by_the_main_api(http):
    http.answer = Response(404)
    assert job_checks.check_posting(GREENHOUSE.replace("boards.", "boards.eu.")) == "unknown"


@pytest.mark.parametrize("url", [
    None, "", "https://www.linkedin.com/jobs/1", "http://127.0.0.1/acme/jobs/1",
    "https://boards.greenhouse.io.evil.test/acme/jobs/1", "https://x@jobs.lever.co/acme/" + UUID,
    "https://boards.greenhouse.io/acme/jobs/1x", "https://boards.greenhouse.io/acme",
    "https://boards.greenhouse.io/..%2f..%2fadmin/jobs/1", "https://boards.greenhouse.io/../jobs/1",
    "https://jobs.lever.co/acme/1", "https://jobs.lever.co/acme/../" + UUID,
    "https://jobs.ashbyhq.com/acme", "https://apply.workable.com/j/AB12", "https://[bad/a",
])
def test_other_sites_and_odd_links_are_never_requested(http, url):
    assert job_checks.posting_target(url) is None
    assert job_checks.check_posting(url) == "unknown"
    assert http.calls == []


# ---- the worker's turn ----------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("USER_AUTO_APPLY_ENABLED", "false")
    database = UserDatabase(f"sqlite+aiosqlite:///{tmp_path / 'u.db'}")
    app = FastAPI()
    app.state.user_product_database = database
    app.include_router(user_jobs.router)

    async def setup():
        async with database.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        made = {}
        for label in ("a", "b"):
            async with database.transaction() as session:
                account, workspace = await create_account_workspace(
                    session, email=f"{label}@example.test", password_hash="x")
                raw, _ = await issue_session(session, account=account, workspace=workspace)
                profile = await WorkspaceProfileRepository(session, workspace.id).create_version({})
                made[label] = (workspace.id, raw, profile.id)
        return made

    made = asyncio.run(setup())
    spaces = {label: values[0] for label, values in made.items()}

    def run(action, label="a"):
        async def inside():
            async with database.transaction(spaces[label]) as session:
                return await action(session, spaces[label])
        return asyncio.run(inside())

    def add_job(url, label="a", *, matched=None, stage=None):
        """``matched`` is how many hours ago the job was evaluated."""
        async def insert(session, space):
            repo = WorkspaceRecordsRepository(session, space)
            job = await repo.add_job(title="T", company="C", url=url, description=None, facts={})
            if matched is not None:
                evaluation = await repo.create_run(profile_version_id=made[label][2])
                match = await repo.add_match(
                    run_id=evaluation.id, job_id=job.id, profile_version_id=made[label][2],
                    eligibility="pass", eligibility_reasons=[], fit_score=90, fit_reasons=[])
                match.created_at = utc_now() - timedelta(hours=matched)
            if stage:
                session.add(JobApplication(workspace_id=space, job_id=job.id, stage=stage))
            return job.id
        return run(insert, label)

    def known(job_id, state, *, hours=48, label="a"):
        when = utc_now() - timedelta(hours=hours)

        async def insert(session, space):
            session.add(JobCheck(
                workspace_id=space, job_id=job_id, state=state, checked_at=when, tried_at=when))
        run(insert, label)

    def rows(label="a"):
        async def read(session, space):
            return {row.job_id: row for row in await session.scalars(
                select(JobCheck).where(JobCheck.workspace_id == space))}
        return run(read, label)

    def turn():
        asyncio.run(user_worker.run_once(database, adapters={}))

    def client(label="a"):
        made_client = TestClient(app)
        made_client.cookies.set("rja_user_session", made[label][1])
        made_client.cookies.set("rja_user_csrf", "t")
        made_client.headers["X-CSRF-Token"] = "t"
        return made_client

    yield types.SimpleNamespace(database=database, spaces=spaces, run=run, add_job=add_job,
                                known=known, rows=rows, turn=turn, client=client)
    asyncio.run(database.dispose())


def _link(number):
    return f"https://boards.greenhouse.io/acme/jobs/{number}"


def _asked(http):
    return [int(url.rsplit("/", 1)[1]) for url, _ in http.calls if "/jobs/" in url]


def test_a_turn_checks_five_newest_matches_and_each_only_once_a_day(world, http):
    http.answer = _gone
    world.add_job(_link(100))  # never evaluated, so last
    for number in range(1, 8):
        world.add_job(_link(number), matched=number)
    world.add_job("https://www.linkedin.com/jobs/1", matched=0)
    world.turn()
    assert _asked(http) == [1, 2, 3, 4, 5]
    world.turn()
    assert _asked(http)[5:] == [6, 7, 100]
    world.turn()
    assert len(_asked(http)) == 8
    # The board itself is confirmed once in each of the two turns that asked.
    assert len(http.calls) == 10
    assert {row.state for row in world.rows().values()} == {"closed"}


def test_a_job_is_checked_again_after_a_day(world, http):
    recent, old = world.add_job(_link(1)), world.add_job(_link(2))
    world.known(recent, "open", hours=23)
    world.known(old, "closed", hours=25)
    http.answer = Response(payload={"id": 2})
    world.turn()
    assert _asked(http) == [2]
    assert world.rows()[old].state == "open"


def test_jobs_already_applied_to_are_not_checked(world, http):
    for number, stage in enumerate(("applied", "rejected", "saved"), 1):
        world.add_job(_link(number), stage=stage)
    world.turn()
    assert _asked(http) == [3]


@pytest.mark.parametrize("state", ["open", "closed"])
def test_a_failed_check_keeps_the_known_answer_and_waits_a_day(world, http, state):
    job_id = world.add_job(_link(1))
    world.known(job_id, state)
    before = world.rows()[job_id].checked_at
    http.answer = Response(429)
    world.turn()
    world.turn()
    after = world.rows()[job_id]
    assert (after.state, after.checked_at) == (state, before)
    assert len(http.calls) == 1


def test_a_failed_first_check_is_unknown(world, http):
    job_id = world.add_job(_link(1))
    http.answer = requests.Timeout("slow")
    world.turn()
    assert world.rows()[job_id].state == "unknown"


def test_one_board_is_read_once_per_turn(world, http):
    ids = [world.add_job(f"https://jobs.ashbyhq.com/acme/{posting}") for posting in (UUID, OTHER)]
    http.answer = Response(payload={"jobs": [{"id": UUID}]})
    world.turn()
    assert len(http.calls) == 1
    assert [world.rows()[job_id].state for job_id in ids] == ["open", "closed"]


def test_no_transaction_is_open_while_a_site_is_asked(world, http, monkeypatch):
    world.add_job(_link(1))
    depth, during = [0], []
    original = world.database.transaction

    def transaction(*args):
        context = original(*args)

        class Counted:
            async def __aenter__(self):
                depth[0] += 1
                return await context.__aenter__()

            async def __aexit__(self, *error):
                depth[0] -= 1
                return await context.__aexit__(*error)
        return Counted()

    monkeypatch.setattr(world.database, "transaction", transaction)
    http.answer = lambda url: during.append(depth[0]) or _gone(url)
    world.turn()
    assert during == [0, 0]


def test_workspaces_are_separate_and_one_failure_stops_no_one(world, http, monkeypatch):
    mine, theirs = world.add_job(_link(1)), world.add_job(_link(1), "b")
    http.answer = _gone
    original = job_checks.due_jobs

    async def due_jobs(session, workspace_id):
        if workspace_id == world.spaces["a"]:
            raise RuntimeError("broken")
        return await original(session, workspace_id)

    monkeypatch.setattr(job_checks, "due_jobs", due_jobs)
    world.turn()
    assert world.rows() == {} and list(world.rows("b")) == [theirs]
    listed = {label: world.client(label).get("/api/user/v1/jobs").json()["data"] for label in "ab"}
    assert [(job["id"], job["open_state"]) for job in listed["a"]] == [(mine, "unknown")]
    assert [(job["id"], job["open_state"]) for job in listed["b"]] == [(theirs, "closed")]


def test_an_unexpected_error_on_one_posting_does_not_block_the_rest(world, monkeypatch):
    bad, good = world.add_job(_link(1), matched=1), world.add_job(_link(2), matched=2)

    def check(url, *_):
        if url == _link(1):
            raise RuntimeError("bug")
        return "closed"

    monkeypatch.setattr(job_checks, "check_posting", check)
    world.turn()
    assert {key: row.state for key, row in world.rows().items()} == {bad: "unknown", good: "closed"}


@pytest.mark.parametrize("failure", [requests.Timeout("slow"), requests.ConnectionError("read timed out")])
def test_a_host_that_does_not_answer_is_skipped_for_the_rest_of_the_turn(world, http, failure):
    slow = [world.add_job(_link(number), matched=number) for number in (1, 2)]
    other = world.add_job(LEVER, matched=3)
    theirs = [world.add_job(_link(3), "b"), world.add_job(LEVER, "b")]
    http.answer = lambda url: failure if "greenhouse" in url else _gone(url)
    world.turn()
    assert sum("greenhouse" in url for url, _ in http.calls) == 1
    assert {key: row.state for key, row in world.rows().items()} == {slow[0]: "unknown", other: "closed"}
    assert list(world.rows("b")) == [theirs[1]]
    # A skipped job was not tried, so the next turn asks for it.
    http.answer = _gone
    world.turn()
    assert world.rows()[slow[1]].state == "closed" and world.rows("b")[theirs[0]].state == "closed"


def test_a_host_that_refuses_is_still_asked_for_other_jobs(world, http):
    for number in (1, 2):
        world.add_job(_link(number), matched=number)
    http.answer = lambda url: Response(500) if url.endswith("/1") else _gone(url)
    world.turn()
    assert _asked(http) == [1, 2]


def test_checks_never_delay_anyones_application(world, http, monkeypatch):
    order = []
    for label in ("a", "b"):
        world.add_job(_link(1), label)

    async def apply(*_args, **_kwargs):
        order.append("apply")

    async def queue(*_args):
        return 0

    monkeypatch.setenv("USER_AUTO_APPLY_ENABLED", "true")
    monkeypatch.setattr(user_worker, "queue_matches", queue)
    monkeypatch.setattr(user_worker, "run_next_attempt", apply)
    http.answer = lambda url: order.append("check") or _gone(url)
    world.turn()
    assert order == ["apply"] * 2 + ["check"] * 4


def test_a_host_that_says_slow_down_is_skipped_for_the_rest_of_the_turn(world, http):
    for number in (1, 2):
        world.add_job(_link(number), matched=number)
    world.add_job(_link(3), "b")
    http.answer = Response(429)
    world.turn()
    assert _asked(http) == [1]


def test_the_check_step_has_a_time_budget_for_all_workspaces(world, http, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(job_checks, "monotonic", lambda: clock[0], raising=False)
    for number in range(1, 6):
        world.add_job(_link(number), matched=number)
    theirs = world.add_job(_link(9), "b")

    def slow(url):
        clock[0] += 25
        return Response(payload={"id": int(url.rsplit("/", 1)[1])})

    http.answer = slow
    world.turn()
    assert _asked(http) == [1, 2, 3]  # started at 0, 25 and 50 seconds
    assert len(world.rows()) == 3 and world.rows("b") == {}
    world.turn()
    assert _asked(http)[3:] == [4, 5, 9]
    assert world.rows("b")[theirs].state == "open"


def test_a_board_that_drips_is_cut_off_by_the_budget(world, monkeypatch):
    job_id = world.add_job(_link(1))
    monkeypatch.setattr(job_checks, "SECONDS_PER_TURN", 0.2, raising=False)
    monkeypatch.setattr(job_checks, "check_posting", lambda *_: time.sleep(1) or "closed")
    world.turn()
    assert world.rows()[job_id].state == "unknown"


# ---- Auto-Apply and the API -----------------------------------------------

def test_known_closed_jobs_are_not_queued_or_sent(world):
    ids = {state: world.add_job(_link(number), matched=1)
           for number, state in enumerate(("closed", "open", "unknown", "never"), 1)}
    for state in ("closed", "open", "unknown"):
        world.known(ids[state], state)

    async def enable(session, space):
        session.add(WorkspaceAutomation(workspace_id=space, auto_apply_enabled=True, daily_limit=9))
    world.run(enable)
    assert world.run(apply_service.queue_matches) == 3

    async def queued(session, _space):
        return set(await session.scalars(select(ApplyAttempt.job_id)))
    assert world.run(queued) == {ids["open"], ids["unknown"], ids["never"]}

    async def all_close_then_take_next(session, space):
        await session.execute(update(JobCheck).values(state="closed"))
        settings = await apply_service.automation(session, space)
        return (await apply_service._next_queued(session, space, settings))[1]
    assert world.run(all_close_then_take_next).id == ids["never"]


def test_the_job_list_keeps_closed_jobs_and_says_when_they_were_checked(world):
    job_id, new = world.add_job(_link(1)), world.add_job(_link(2))
    world.known(job_id, "closed")
    jobs = {job["id"]: job for job in world.client().get("/api/user/v1/jobs").json()["data"]}
    assert jobs[job_id]["open_state"] == "closed" and jobs[job_id]["open_checked_at"]
    assert (jobs[new]["open_state"], jobs[new]["open_checked_at"]) == ("unknown", None)
    created = world.client().post("/api/user/v1/jobs", json={"title": "T", "company": "C", "facts": {}})
    assert created.status_code == 201, created.text
    assert created.json()["data"]["open_state"] == "unknown"
