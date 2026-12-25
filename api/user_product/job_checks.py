"""Whether a saved job is still open, asked of the four supported company boards.

``closed`` needs a definite answer from the board. Everything else, such as an
error, a refusal or a redirect, is ``unknown`` and never replaces a known answer.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from time import monotonic
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlsplit

import requests
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_product.ats import _MAX_FEED_BYTES, _SLUG, detect_platform
from api.user_product.database import UserDatabase
from api.user_product.models import (
    JobApplication, JobCheck, JobObservation, MatchEvidence, utc_now,
)
from api.user_product.scraper_adapters import ScrapeSourceError, _read_json

CHECKS_PER_TURN = 5
SECONDS_PER_TURN = 60  # for all workspaces together
RECHECK_AFTER = timedelta(hours=24)

_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_POSTING_ID = {
    "greenhouse": re.compile(r"[0-9]{1,20}"), "lever": _UUID, "ashby": _UUID,
    "workable": re.compile(r"[A-Za-z0-9]{1,40}"),
}
# Greenhouse and Lever answer for one posting; the other two only list a board.
_POSTINGS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}",
    "lever": "https://api.lever.co/v0/postings/{slug}/{id}",
    "lever_eu": "https://api.eu.lever.co/v0/postings/{slug}/{id}",
}
# A renamed or removed board also answers 404 for each posting, so it is confirmed.
_CONFIRM = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json&limit=1",
    "lever_eu": "https://api.eu.lever.co/v0/postings/{slug}?mode=json&limit=1",
}
_BOARDS = {
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{slug}", "id"),
    "workable": ("https://apply.workable.com/api/v1/widget/accounts/{slug}", "shortcode"),
}


class Target(NamedTuple):
    platform: str
    slug: str
    posting_id: str
    eu: bool


def posting_target(url: str | None) -> Target | None:
    """Read the board and posting id from a saved link; the link is never fetched.

    Case is kept, unlike ``posting_key``, because a board may treat names exactly.
    """
    platform = detect_platform(url)
    if platform is None:
        return None
    parsed = urlsplit(url or "")
    parts = [part for part in parsed.path.split("/") if part]
    query = parse_qs(parsed.query)
    if platform == "greenhouse" and query.get("for") and query.get("token"):
        slug, posting_id = query["for"][0], query["token"][0]
    elif platform in ("greenhouse", "workable"):
        marker = "jobs" if platform == "greenhouse" else "j"
        if len(parts) < 3 or parts[1] != marker:
            return None
        slug, posting_id = parts[0], parts[2]
    elif len(parts) >= 2:
        slug, posting_id = parts[:2]
    else:
        return None
    if not _SLUG.fullmatch(slug) or not _POSTING_ID[platform].fullmatch(posting_id):
        return None
    return Target(platform, slug, posting_id, ".eu." in (parsed.hostname or ""))


class Turn:
    """What one worker turn shares between workspaces: silent hosts and the time left."""

    def __init__(self) -> None:
        self.down: set[str] = set()
        self._ends: float | None = None

    def seconds_left(self) -> float:
        """Count from the first call, because other steps run before the checks."""
        if self._ends is None:
            self._ends = monotonic() + SECONDS_PER_TURN
        return self._ends - monotonic()


def _region(target: Target) -> str:
    return "lever_eu" if target.platform == "lever" and target.eu else target.platform


def _address(target: Target) -> str:
    if target.platform in _BOARDS:
        return _BOARDS[target.platform][0].format(slug=target.slug)
    return _POSTINGS[_region(target)].format(slug=target.slug, id=target.posting_id)


def _host(target: Target) -> str:
    return urlsplit(_address(target)).netloc


def _read(target: Target, down: set[str], url: str | None = None, **options: Any) -> Any:
    """Read ``url`` or the target's address, noting a host that is silent or says 429."""
    try:
        return _read_json(url or _address(target), **options)
    except ScrapeSourceError as exc:
        silent = exc.status is None and isinstance(exc.__cause__, requests.RequestException)
        if silent or exc.status == 429:
            down.add(_host(target))
        raise


def _board_answers(target: Target, down: set[str]) -> bool:
    try:
        payload = _read(target, down, _CONFIRM[_region(target)].format(slug=target.slug))
    except ScrapeSourceError:
        return False
    if target.platform == "greenhouse":
        return isinstance(payload, dict) and bool(payload.get("name"))
    return isinstance(payload, list) and bool(payload)


def _check_one(target: Target, boards: dict[tuple[str, str], Any], down: set[str]) -> str:
    """Ask for exactly this posting, and for its board when the posting is missing."""
    try:
        payload = _read(target, down)
    except ScrapeSourceError as exc:
        # Greenhouse's EU boards may be missing from the main API while still open.
        if exc.status not in (404, 410) or (target.platform == "greenhouse" and target.eu):
            return "unknown"
        key = (_region(target), target.slug)
        if key not in boards:
            boards[key] = _board_answers(target, down)
        return "closed" if boards[key] else "unknown"
    found = payload.get("id") if isinstance(payload, dict) else None
    return "open" if str(found).casefold() == target.posting_id.casefold() else "unknown"


def _board_ids(target: Target, down: set[str]) -> set[str] | None:
    """Return every posting id on a board, or None if any part was unreadable."""
    try:
        payload = _read(target, down, max_bytes=_MAX_FEED_BYTES)
    except ScrapeSourceError:
        return None
    rows = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        return None
    field = _BOARDS[target.platform][1]
    ids = [row.get(field) if isinstance(row, dict) else None for row in rows]
    if not all(isinstance(value, str) and value for value in ids):
        return None
    return {value.casefold() for value in ids}


def check_posting(
    url: str | None,
    boards: dict[tuple[str, str], Any] | None = None,
    down: set[str] | None = None,
) -> str:
    """Return ``open``, ``closed`` or ``unknown``.

    ``boards`` reuses boards already read; ``down`` collects hosts to leave alone.
    """
    boards = {} if boards is None else boards
    down = set() if down is None else down
    target = posting_target(url)
    if target is None:
        return "unknown"
    if target.platform in _POSTINGS:
        return _check_one(target, boards, down)
    key = (target.platform, target.slug)
    if key not in boards:
        boards[key] = _board_ids(target, down)
    if boards[key] is None:
        return "unknown"
    return "open" if target.posting_id.casefold() in boards[key] else "closed"


def closed_jobs(workspace_id: str):
    """Select the ids of this workspace's jobs known to be closed."""
    return select(JobCheck.job_id).where(
        JobCheck.workspace_id == workspace_id, JobCheck.state == "closed"
    )


async def open_states(session: AsyncSession, workspace_id: str) -> dict[str, tuple[str, datetime]]:
    """Return each checked job's state and when that answer was obtained."""
    rows = await session.execute(
        select(JobCheck.job_id, JobCheck.state, JobCheck.checked_at)
        .where(JobCheck.workspace_id == workspace_id)
    )
    return {job_id: (state, checked_at) for job_id, state, checked_at in rows}


async def due_jobs(session: AsyncSession, workspace_id: str) -> list[tuple[str, str]]:
    """Pick a few checkable jobs not yet applied to, newest matches first."""
    matched = (
        select(MatchEvidence.job_id, func.max(MatchEvidence.created_at).label("at"))
        .where(MatchEvidence.workspace_id == workspace_id)
        .group_by(MatchEvidence.job_id)
        .subquery()
    )
    done = select(JobApplication.job_id).where(
        JobApplication.workspace_id == workspace_id, JobApplication.stage != "saved"
    )
    rows = await session.execute(
        select(JobObservation.id, JobObservation.url)
        .outerjoin(matched, matched.c.job_id == JobObservation.id)
        .outerjoin(JobCheck, (JobCheck.job_id == JobObservation.id)
                   & (JobCheck.workspace_id == workspace_id))
        .where(
            JobObservation.workspace_id == workspace_id,
            JobObservation.url.is_not(None),
            JobObservation.id.not_in(done),
            or_(JobCheck.id.is_(None), JobCheck.tried_at <= utc_now() - RECHECK_AFTER),
        )
        .order_by(matched.c.at.desc().nulls_last(), JobObservation.observed_at.desc())
    )
    due = []
    for job_id, url in rows:
        if posting_target(url) is not None:
            due.append((job_id, url))
            if len(due) == CHECKS_PER_TURN:
                break
    return due


async def recheck_jobs(database: UserDatabase, workspace_id: str, turn: Turn) -> None:
    """Check a few jobs. No transaction is open while a board is being asked.

    ``turn`` is shared by every workspace, so a host that hangs costs one wait and
    the whole step has one time budget. Jobs not reached stay due for a later turn.
    """
    if turn.seconds_left() <= 0:
        return
    async with database.transaction(workspace_id) as session:
        due = await due_jobs(session, workspace_id)
    if not due:
        return
    boards: dict[tuple[str, str], Any] = {}
    results: dict[str, str] = {}
    for job_id, url in due:
        if _host(posting_target(url)) in turn.down:
            continue
        seconds = turn.seconds_left()
        if seconds <= 0:
            break
        try:
            # The request's own timeouts restart with every byte; this one does not.
            results[job_id] = await asyncio.wait_for(
                asyncio.to_thread(check_posting, url, boards, turn.down), seconds
            )
        except Exception as exc:
            # Recorded as tried, so one odd posting cannot hold up the others.
            print(f"[user-worker] posting check failed: {type(exc).__name__}", flush=True)
            results[job_id] = "unknown"
    if not results:
        return
    now = utc_now()
    async with database.transaction(workspace_id) as session:
        saved = {row.job_id: row for row in await session.scalars(
            select(JobCheck).where(
                JobCheck.workspace_id == workspace_id, JobCheck.job_id.in_(results)
            )
        )}
        for job_id, state in results.items():
            record = saved.get(job_id)
            if record is None:
                session.add(JobCheck(
                    workspace_id=workspace_id, job_id=job_id, state=state,
                    checked_at=now, tried_at=now,
                ))
                continue
            record.tried_at = now
            if state != "unknown" or record.state == "unknown":
                record.state, record.checked_at = state, now
