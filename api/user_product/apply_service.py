"""Workspace Auto-Apply queue: choosing jobs, claiming work and recording outcomes."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from api.user_product import cv_files
from api.user_product.apply_browser import ApplyResult, submit_application, without_letters
from api.user_product.ats import detect_platform, posting_key
from api.user_product.database import UserDatabase
from api.user_product.draft_check import check_off_loop
from api.user_product.job_checks import closed_jobs
from api.user_product.llm import PROVIDERS, MaterialGenerator, ProviderError, workspace_provider
from api.user_product.models import (
    ApplyAttempt,
    JobApplication,
    JobCheck,
    JobObservation,
    MatchEvidence,
    MaterialRecord,
    ProfileVersion,
    UserCV,
    WorkspaceAutomation,
    WorkspaceIntegration,
    utc_now,
)
from api.user_product.profiles import WorkspaceProfileRepository
from api.user_product.secrets import SecretCustody

_LEASE = timedelta(minutes=10)
_MAX_TRIES = 3
MAX_AWAITING_REVIEW = 25
_APPLICANT_REQUIRED = ("first_name", "last_name", "email", "phone")


async def automation(session: AsyncSession, workspace_id: str) -> WorkspaceAutomation:
    """Return this workspace's settings, creating the all-off defaults once."""
    record = await session.scalar(
        select(WorkspaceAutomation).where(WorkspaceAutomation.workspace_id == workspace_id)
    )
    if record is None:
        record = WorkspaceAutomation(workspace_id=workspace_id)
        session.add(record)
        await session.flush()
    return record


async def active_cv(session: AsyncSession, workspace_id: str) -> UserCV | None:
    return await session.scalar(
        select(UserCV).where(UserCV.workspace_id == workspace_id, UserCV.is_active)
    )


async def owned_cv(session: AsyncSession, workspace_id: str, cv_id: str) -> UserCV | None:
    return await session.scalar(
        select(UserCV).where(UserCV.workspace_id == workspace_id, UserCV.id == cv_id)
    )


async def candidate_facts(session: AsyncSession, workspace_id: str) -> tuple[str | None, dict[str, Any]]:
    """What a draft may state now: the active CV's text, if any, and the newest profile."""
    cv = await active_cv(session, workspace_id)
    profile = await WorkspaceProfileRepository(session, workspace_id).latest()
    return (cv.extracted_text or None) if cv else None, json.loads(profile.policy_json) if profile else {}


def draft_job(job: JobObservation) -> dict[str, Any]:
    """The parts of a posting that a letter is checked against."""
    return {"title": job.title, "company": job.company, "description": job.description}


def missing_details(applicant: dict[str, str]) -> list[str]:
    return [name for name in _APPLICANT_REQUIRED if not applicant.get(name, "").strip()]


async def missing_setup(session: AsyncSession, workspace_id: str, applicant: dict[str, str]) -> list[str]:
    """Name what Auto-Apply still needs before it may be switched on."""
    missing = missing_details(applicant)
    if await active_cv(session, workspace_id) is None:
        missing.append("active_cv")
    return missing


async def sent_today(session: AsyncSession, workspace_id: str) -> int:
    """Count every attempt whose submit was clicked today (UTC), confirmed or not."""
    midnight = utc_now().replace(hour=0, minute=0, second=0, microsecond=0)
    return await session.scalar(
        select(func.count()).select_from(ApplyAttempt).where(
            ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.clicked_at >= midnight
        )
    ) or 0


async def material_context(
    session: AsyncSession, workspace_id: str, match: MatchEvidence
) -> dict[str, Any] | None:
    """Collect the exact job and profile version behind one match."""
    job = await session.scalar(
        select(JobObservation).where(
            JobObservation.workspace_id == workspace_id, JobObservation.id == match.job_id
        )
    )
    profile = await session.scalar(
        select(ProfileVersion).where(
            ProfileVersion.workspace_id == workspace_id,
            ProfileVersion.id == match.profile_version_id,
        )
    )
    if job is None or profile is None:
        return None
    return {
        "profile": json.loads(profile.policy_json),
        "job": {
            "id": job.id,
            "title": job.title,
            "company": job.company,
            "description": job.description,
            "facts": json.loads(job.facts_json),
        },
        "match": {
            "id": match.id,
            "eligibility": match.eligibility,
            "eligibility_reasons": json.loads(match.eligibility_reasons_json),
            "fit_score": match.fit_score,
            "fit_reasons": json.loads(match.fit_reasons_json),
        },
    }


def _suitable(settings: WorkspaceAutomation, workspace_id: str):
    """Select job, URL and score for matches the current settings and profile allow.

    ``fail`` never qualifies; ``unknown`` only when the user chose to include it.
    Only a job's latest evaluation counts, so an older, higher score cannot win.
    """
    newest = (
        select(ProfileVersion.id)
        .where(ProfileVersion.workspace_id == workspace_id)
        .order_by(ProfileVersion.version.desc())
        .limit(1)
        .scalar_subquery()
    )
    other = aliased(MatchEvidence)
    latest = (
        select(other.id)
        .where(
            other.workspace_id == workspace_id,
            other.job_id == JobObservation.id,
            other.profile_version_id == newest,
        )
        .order_by(other.created_at.desc(), other.id.desc())
        .limit(1)
        .correlate(JobObservation)
        .scalar_subquery()
    )
    allowed = ["pass", "unknown"] if settings.include_unknown else ["pass"]
    return (
        select(JobObservation.id, JobObservation.url)
        .join(MatchEvidence, MatchEvidence.job_id == JobObservation.id)
        .where(
            JobObservation.workspace_id == workspace_id,
            JobObservation.id.not_in(closed_jobs(workspace_id)),
            MatchEvidence.workspace_id == workspace_id,
            MatchEvidence.id == latest,
            MatchEvidence.eligibility.in_(allowed),
            MatchEvidence.fit_score >= settings.min_fit_score,
        )
        .order_by(MatchEvidence.fit_score.desc())
    )


async def applied_postings(session: AsyncSession, workspace_id: str) -> set[str]:
    """Postings the tracker already shows as applied to, by any of their links."""
    urls = await session.scalars(
        select(JobObservation.url)
        .join(JobApplication, JobApplication.job_id == JobObservation.id)
        .where(
            JobObservation.workspace_id == workspace_id,
            JobApplication.workspace_id == workspace_id,
            JobApplication.stage != "saved",
        )
    )
    return {posting_key(url) for url in urls if detect_platform(url)}


async def still_matches(
    session: AsyncSession, workspace_id: str, settings: WorkspaceAutomation, attempt: ApplyAttempt
) -> bool:
    """Whether this job still qualifies; one the user picked always does."""
    return attempt.requested_by == "user" or await session.scalar(
        _suitable(settings, workspace_id).where(JobObservation.id == attempt.job_id).limit(1)
    ) is not None


async def is_closed(session: AsyncSession, workspace_id: str, job_id: str) -> bool:
    return await session.scalar(
        closed_jobs(workspace_id).where(JobCheck.job_id == job_id).limit(1)
    ) is not None


async def awaiting_review(session: AsyncSession, workspace_id: str) -> int:
    return await session.scalar(
        select(func.count()).select_from(ApplyAttempt).where(
            ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.status == "awaiting_review"
        )
    ) or 0


async def review_material(
    session: AsyncSession, workspace_id: str, job_id: str
) -> tuple[MatchEvidence | None, str]:
    """Return a job's latest evaluation and its latest cover letter, if any."""
    match = await session.scalar(
        select(MatchEvidence)
        .where(MatchEvidence.workspace_id == workspace_id, MatchEvidence.job_id == job_id)
        .order_by(MatchEvidence.created_at.desc())
        .limit(1)
    )
    letter = await session.scalar(
        select(MaterialRecord.content)
        .join(MatchEvidence, MatchEvidence.id == MaterialRecord.match_id)
        .where(
            MaterialRecord.workspace_id == workspace_id,
            MaterialRecord.kind == "cover_letter",
            MatchEvidence.job_id == job_id,
        )
        .order_by(MaterialRecord.created_at.desc())
        .limit(1)
    )
    return match, letter or ""


def _back_to_review(attempt: ApplyAttempt, reason: str | None) -> None:
    """Withdraw the approval but keep its text, so an edited letter is not lost."""
    attempt.status, attempt.reason_code, attempt.approved_at = "awaiting_review", reason, None
    attempt.tries, attempt.lease_expires_at = 0, None


async def letter_state(
    session: AsyncSession, workspace_id: str, attempt: ApplyAttempt, match: MatchEvidence | None, letter: str
) -> str:
    """Say whether the letter in this review is final, still coming or not possible."""
    if letter:
        return "ready"
    if attempt.approved_json != "{}":
        return "none"  # the user approved it without a letter before
    if match is None:
        return "no_evaluation"
    if await session.scalar(
        select(WorkspaceIntegration.id).where(
            WorkspaceIntegration.workspace_id == workspace_id, WorkspaceIntegration.provider.in_(PROVIDERS)
        ).limit(1)
    ) is None:
        return "no_key"
    return "failed" if attempt.tries >= _MAX_TRIES else "preparing"


async def prepare_review(database: UserDatabase, custody: SecretCustody | None, workspace_id: str) -> None:
    """Write at most one missing letter, so the user reads it before approving.

    While an attempt awaits review, ``tries`` and the lease belong to its letter.
    The transaction ends before the AI call. The caller checks the server switch.
    """
    if custody is None:
        return
    async with database.transaction(workspace_id) as session:
        cv = await active_cv(session, workspace_id)
        if cv is None or not (await automation(session, workspace_id)).auto_apply_enabled:
            return
        attempts = await session.scalars(
            select(ApplyAttempt)
            .where(
                ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.status == "awaiting_review",
                ApplyAttempt.approved_json == "{}", ApplyAttempt.tries < _MAX_TRIES,
                or_(ApplyAttempt.lease_expires_at.is_(None), ApplyAttempt.lease_expires_at <= utc_now()),
            )
            # Untried ones first, so one failing letter does not hold up the rest.
            .order_by(ApplyAttempt.tries, ApplyAttempt.created_at)
            .with_for_update(skip_locked=True)
        )
        for attempt in list(attempts):
            match, letter = await review_material(session, workspace_id, attempt.job_id)
            if await letter_state(session, workspace_id, attempt, match, letter) == "preparing":
                break
        else:
            return
        attempt.tries += 1
        attempt.lease_expires_at = lease = utc_now() + _LEASE
        attempt_id = attempt.id
        cv_text, profile = await candidate_facts(session, workspace_id)
        job = await session.scalar(select(JobObservation).where(
            JobObservation.workspace_id == workspace_id, JobObservation.id == attempt.job_id
        ))
        work = {
            "cover_letter": "", "cv_text": cv_text or "", "match_id": match.id,
            "profile": profile, "job": draft_job(job),
            "context": await material_context(session, workspace_id, match),
        }
    # A flagged letter is still kept, and the review shows it with its warnings.
    _, code = await _cover_letter(database, custody, workspace_id, work)
    if code == "letter_unsupported":
        code = None
    async with database.transaction(workspace_id) as session:
        await session.execute(
            update(ApplyAttempt)
            .where(
                ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.id == attempt_id,
                ApplyAttempt.status == "awaiting_review", ApplyAttempt.lease_expires_at == lease,
            )
            # Untouched attempts have no reason yet, so this column holds only the letter's.
            .values(lease_expires_at=None, reason_code=code)
        )


async def _drop_stale_reviews(
    session: AsyncSession, workspace_id: str, settings: WorkspaceAutomation
) -> None:
    """Take jobs that no longer qualify off the review list, so they free their place.

    One that was approved and sent back has a reason; it stays until the user decides.
    """
    applied = await applied_postings(session, workspace_id)
    for attempt in list(await session.scalars(
        select(ApplyAttempt)
        .where(ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.status == "awaiting_review")
        .with_for_update(skip_locked=True)
    )):
        if attempt.posting_key in applied:
            attempt.status, attempt.reason_code = "cancelled", "already_applied"
        elif split_reason(attempt.reason_code)[0] is None and not await still_matches(
            session, workspace_id, settings, attempt
        ):
            await session.delete(attempt)
    await session.flush()


async def queue_matches(session: AsyncSession, workspace_id: str) -> int:
    """Queue suitable matches on supported sites that were never attempted.

    With review on they wait for the user instead, and nothing is opened or sent.
    """
    settings = await automation(session, workspace_id)
    if not settings.auto_apply_enabled:
        return 0
    await _drop_stale_reviews(session, workspace_id, settings)
    taken = await applied_postings(session, workspace_id) | set(await session.scalars(
        select(ApplyAttempt.posting_key).where(ApplyAttempt.workspace_id == workspace_id)
    ))
    # Attempts made before posting keys existed are known only by their job.
    attempted = set(await session.scalars(
        select(ApplyAttempt.job_id).where(ApplyAttempt.workspace_id == workspace_id)
    ))
    rows = await session.execute(_suitable(settings, workspace_id))
    waiting = await session.scalar(
        select(func.count()).select_from(ApplyAttempt).where(
            ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.status == "queued"
        )
    ) or 0
    room = settings.daily_limit - await sent_today(session, workspace_id) - waiting
    status = "queued"
    if settings.review_before_send:
        status, room = "awaiting_review", MAX_AWAITING_REVIEW - await awaiting_review(session, workspace_id)
    queued = 0
    for job_id, url in rows:
        if queued >= room:
            break
        if job_id in attempted or detect_platform(url) is None or posting_key(url) in taken:
            continue
        session.add(ApplyAttempt(
            workspace_id=workspace_id, job_id=job_id, posting_key=posting_key(url), status=status
        ))
        taken.add(posting_key(url))
        queued += 1
    return queued


async def _next_queued(session: AsyncSession, workspace_id: str, settings: WorkspaceAutomation):
    """Return the oldest queued attempt that should still be sent, and its job."""
    applied = await applied_postings(session, workspace_id)
    while True:
        row = (await session.execute(
            select(ApplyAttempt, JobObservation)
            .join(JobObservation, JobObservation.id == ApplyAttempt.job_id)
            .where(
                ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.status == "queued",
                JobObservation.workspace_id == workspace_id,
            )
            .order_by(ApplyAttempt.created_at)
            .limit(1)
            .with_for_update(of=ApplyAttempt, skip_locked=True)
        )).first()
        if row is None:
            return None, None
        attempt, job = row
        if detect_platform(job.url) and posting_key(job.url) in applied:
            attempt.status, attempt.reason_code = "cancelled", "already_applied"
        elif not await still_matches(session, workspace_id, settings, attempt):
            # Settings or profile changed since it was queued; it may qualify again later.
            if attempt.approved_at is None:
                await session.delete(attempt)
            else:
                closed = await is_closed(session, workspace_id, job.id)
                _back_to_review(attempt, "job_closed" if closed else "match_changed")
        elif attempt.approved_at is None and settings.review_before_send:
            _back_to_review(attempt, None)
        elif attempt.approved_at is not None and await owned_cv(
            session, workspace_id, json.loads(attempt.approved_json)["cv_id"]
        ) is None:
            _back_to_review(attempt, "cv_deleted")
        elif attempt.approved_at is not None and await is_closed(session, workspace_id, job.id):
            _back_to_review(attempt, "job_closed")  # one the user picked always "matches"
        else:
            return attempt, job
        await session.flush()


async def recover_attempts(session: AsyncSession, workspace_id: str) -> None:
    """Settle work left by a stopped worker.

    ``running`` had not clicked, so it is safe to repeat. ``submitting`` may have
    been sent, so it is reported to the user and never repeated.
    """
    owned = (ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.lease_expires_at <= utc_now())
    await session.execute(
        update(ApplyAttempt).where(*owned, ApplyAttempt.status == "submitting")
        .values(status="unconfirmed", reason_code="worker_interrupted", lease_expires_at=None)
    )
    await session.execute(
        update(ApplyAttempt)
        .where(*owned, ApplyAttempt.status == "running", ApplyAttempt.tries >= _MAX_TRIES)
        .values(status="failed", reason_code="worker_interrupted", lease_expires_at=None)
    )
    await session.execute(
        update(ApplyAttempt).where(*owned, ApplyAttempt.status == "running")
        .values(status="queued", lease_expires_at=None)
    )


async def _claim(database: UserDatabase, workspace_id: str) -> dict[str, Any] | None:
    async with database.transaction(workspace_id) as session:
        await recover_attempts(session, workspace_id)
        settings = await automation(session, workspace_id)
        if not settings.auto_apply_enabled:
            return None
        if await sent_today(session, workspace_id) >= settings.daily_limit:
            return None
        attempt, job = await _next_queued(session, workspace_id, settings)
        if attempt is None:
            return None
        match, letter = await review_material(session, workspace_id, attempt.job_id)
        approved = json.loads(attempt.approved_json) if attempt.approved_at is not None else None
        typed = False  # the user wrote this letter when the form asked for one
        if approved is not None:
            applicant, answers, letter = (
                approved["applicant"], approved["answers"], approved["cover_letter"])
            cv = await owned_cv(session, workspace_id, approved["cv_id"])
        else:
            applicant, answers = json.loads(settings.applicant_json), without_letters(json.loads(settings.answers_json))
            # A letter the user wrote for this very application comes first.
            own = json.loads(attempt.approved_json)
            letter, typed = own.get("cover_letter") or letter, own.get("typed", False)
            cv = await active_cv(session, workspace_id)
            if await missing_setup(session, workspace_id, applicant):
                attempt.status, attempt.reason_code = "needs_user", "setup_incomplete"
                return None
        cv_text, profile = await candidate_facts(session, workspace_id)
        attempt.status = "running"
        attempt.reason_code = None
        attempt.tries += 1
        attempt.claim_id = str(uuid.uuid4())
        attempt.lease_expires_at = utc_now() + _LEASE
        applicant["full_name"] = f"{applicant['first_name']} {applicant['last_name']}"
        return {
            "id": attempt.id, "claim_id": attempt.claim_id, "job_id": job.id, "url": job.url or "",
            "applicant": applicant, "answers": answers, "approved": approved is not None, "typed": typed,
            "cv_key": cv.object_storage_key, "cv_name": cv.filename, "cv_text": cv_text or "",
            "profile": profile, "job": draft_job(job),
            "cover_letter": letter, "match_id": match.id if match else None,
            "context": await material_context(session, workspace_id, match) if match else None,
        }


async def _mark_submitting(database: UserDatabase, workspace_id: str, work: dict[str, Any]) -> bool:
    """Last check before the click: still ours, wanted, unsent and under the limit."""
    async with database.transaction(workspace_id) as session:
        settings = await session.scalar(
            select(WorkspaceAutomation)
            .where(WorkspaceAutomation.workspace_id == workspace_id)
            .with_for_update()
        )
        if settings is None or not settings.auto_apply_enabled:
            return False
        if await sent_today(session, workspace_id) >= settings.daily_limit:
            return False
        if posting_key(work["url"]) in await applied_postings(session, workspace_id):
            return False
        ours = update(ApplyAttempt).where(
            ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.id == work["id"],
            ApplyAttempt.status == "running", ApplyAttempt.claim_id == work["claim_id"],
        )
        if settings.review_before_send and not work["approved"]:
            # Review was switched on while the form was being filled in.
            await session.execute(ours.values(
                status="awaiting_review", reason_code=None, claim_id=None, lease_expires_at=None, tries=0
            ))
            return False
        result = await session.execute(ours.values(
            status="submitting", clicked_at=utc_now(), lease_expires_at=utc_now() + _LEASE,
            sent_json=json.dumps({"cv_name": work["cv_name"], **work["written"]}),
        ))
        return result.rowcount == 1


async def _finish(database: UserDatabase, workspace_id: str, work: dict[str, Any], result: ApplyResult) -> None:
    async with database.transaction(workspace_id) as session:
        changed = await session.execute(
            update(ApplyAttempt)
            .where(
                ApplyAttempt.workspace_id == workspace_id, ApplyAttempt.id == work["id"],
                ApplyAttempt.status.in_(("running", "submitting")),
                ApplyAttempt.claim_id == work["claim_id"],
            )
            .values(
                status=result.status,
                reason_code="+".join(filter(None, (result.reason, work.get("letter_code")))) or None,
                questions_json=json.dumps(result.questions), lease_expires_at=None,
            )
        )
        if changed.rowcount == 1 and result.status == "submitted":
            await set_stage(session, workspace_id, work["job_id"], "applied")


async def set_stage(
    session: AsyncSession, workspace_id: str, job_id: str, stage: str, notes: str | None = None
) -> JobApplication:
    """Create or move this job's tracker entry."""
    record = await session.scalar(
        select(JobApplication).where(
            JobApplication.workspace_id == workspace_id, JobApplication.job_id == job_id
        )
    )
    if record is None:
        record = JobApplication(workspace_id=workspace_id, job_id=job_id)
        session.add(record)
    record.stage = stage
    if notes is not None:
        record.notes = notes
    if stage not in ("saved", "withdrawn") and record.applied_at is None:
        record.applied_at = utc_now()
    # onupdate skips a save that changes no column, but any save counts as activity.
    record.updated_at = utc_now()
    await session.flush()
    return record


def split_reason(stored: str | None) -> tuple[str | None, str | None]:
    """Return why an attempt stopped, and why its cover letter was not used.

    Both share one column, as in ``questions+letter_key``.
    """
    codes = (stored or "").split("+")
    letter = next((code for code in codes if code.startswith("letter_")), None)
    return next((code for code in codes if code and code != letter), None), letter


async def _write_cover_letter(database, custody, workspace_id, work) -> tuple[str, str | None]:
    """Return a letter that may be sent unread, or no letter and the reason.

    Without one the form decides if it is needed. A stored letter is checked too:
    it may be an earlier one that was refused, or written before the CV changed.
    """
    letter = work["cover_letter"]
    if not letter:
        if custody is None or work["context"] is None:
            return "", None
        try:
            letter = await _generate_cover_letter(database, custody, workspace_id, work)
        except ProviderError as exc:
            return "", {409: "letter_key", 429: "letter_quota"}.get(exc.status_code, "letter_failed")
    warnings, = await check_off_loop(
        workspace_id, [(letter, work["job"], "cover_letter")], work["cv_text"], work["profile"]
    )
    if warnings is None or warnings:  # one that could not be checked is not sent either
        return "", "letter_unsupported"
    return letter, None


async def _generate_cover_letter(database, custody, workspace_id, work) -> str:
    """Write a letter with the user's own key and keep it for the user to read."""
    client = await workspace_provider(database, custody, workspace_id)
    letter = await MaterialGenerator(client, work["cv_text"]).generate_material(
        kind="cover_letter", **work["context"]
    )
    async with database.transaction(workspace_id) as session:
        session.add(MaterialRecord(
            workspace_id=workspace_id, kind="cover_letter", title=letter["title"],
            content=letter["content"], match_id=work["match_id"],
        ))
    return letter["content"]


async def _cover_letter(database, custody, workspace_id, work) -> tuple[str, str | None]:
    """The only caller of ``_write_cover_letter``, for sending and for reviews."""
    if work.get("approved") or work.get("typed"):
        # Sent as it was shown or typed, even without a letter or with warnings.
        return work["cover_letter"], None
    return await _write_cover_letter(database, custody, workspace_id, work)


async def run_next_attempt(
    database: UserDatabase,
    custody: SecretCustody | None,
    workspace_id: str,
    *,
    submit: Callable[..., ApplyResult] = submit_application,
) -> str | None:
    """Run at most one queued attempt and return its outcome."""
    work = await _claim(database, workspace_id)
    if work is None:
        return None
    try:
        cover_letter, work["letter_code"] = await _cover_letter(database, custody, workspace_id, work)
        # The browser replaces these with the values the form really took.
        work["written"] = {
            "applicant": work["applicant"], "answers": work["answers"], "cover_letter": cover_letter,
        }
        loop = asyncio.get_running_loop()

        def before_click() -> bool:
            return asyncio.run_coroutine_threadsafe(
                _mark_submitting(database, workspace_id, work), loop
            ).result(timeout=30)

        # Employers see the user's own file name, not the storage ID.
        with tempfile.TemporaryDirectory() as folder:
            name = re.sub(r"[^A-Za-z0-9._ -]", "_", work["cv_name"]).strip(". ") or "cv.pdf"
            cv_path = Path(folder) / name
            await asyncio.to_thread(shutil.copyfile, cv_files.path_for(work["cv_key"]), cv_path)
            result = await asyncio.to_thread(
                submit, work["url"], applicant=work["applicant"], answers=work["answers"],
                cv_path=cv_path, cover_letter=cover_letter, before_click=before_click,
                written=work["written"],
            )
    except Exception as exc:
        # The row stays leased; recovery decides from its state whether a click happened.
        print(f"[user-apply] attempt stopped: {type(exc).__name__}", flush=True)
        return "interrupted"
    await _finish(database, workspace_id, work, result)
    return result.status
