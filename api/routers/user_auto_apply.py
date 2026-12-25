"""Auto-Apply settings, queue and the user's answers to application questions."""

from __future__ import annotations

import json
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from api.user_product.apply_browser import question_key
from api.user_product.apply_service import (
    applied_postings, automation, missing_setup, sent_today, split_reason,
)
from api.user_product.ats import detect_platform, posting_key
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.models import ApplyAttempt, JobObservation, utc_now
from api.user_product.schemas import ApplyAnswersRequest, AutomationRequest
from api.user_product.security import require_csrf

router = APIRouter(
    prefix="/api/user/v1/auto-apply",
    tags=["user-auto-apply"],
    dependencies=[Depends(require_user_identity)],
)


def server_enabled() -> bool:
    """Deployment-wide stop switch for user submissions; off unless exactly true."""
    return (os.getenv("USER_AUTO_APPLY_ENABLED") or "").strip().lower() == "true"


def _attempt(record: ApplyAttempt, job: JobObservation) -> dict:
    reason_code, letter_code = split_reason(record.reason_code)
    return {
        "id": record.id, "job_id": job.id, "title": job.title, "company": job.company,
        "url": job.url, "platform": detect_platform(job.url), "status": record.status,
        "reason_code": reason_code, "letter_code": letter_code,
        "questions": json.loads(record.questions_json),
        "submitted_at": record.clicked_at, "updated_at": record.updated_at,
    }


@router.get("")
async def overview(
    request: Request,
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        settings = await automation(session, identity.workspace_id)
        applicant = json.loads(settings.applicant_json)
        rows = await session.execute(
            select(ApplyAttempt, JobObservation)
            .join(JobObservation, JobObservation.id == ApplyAttempt.job_id)
            .where(
                ApplyAttempt.workspace_id == identity.workspace_id,
                JobObservation.workspace_id == identity.workspace_id,
            )
            .order_by(ApplyAttempt.updated_at.desc())
            .limit(100)
        )
        return {"data": {
            "server_enabled": server_enabled(),
            "auto_apply_enabled": settings.auto_apply_enabled,
            "daily_scrape_enabled": settings.daily_scrape_enabled,
            "include_unknown": settings.include_unknown,
            "match_digest_enabled": settings.match_digest_enabled,
            "email_ready": getattr(request.app.state, "user_product_email_sender", None) is not None,
            "daily_limit": settings.daily_limit,
            "min_fit_score": settings.min_fit_score,
            "applicant": applicant,
            "answers": json.loads(settings.answers_json),
            "company_boards": json.loads(settings.company_boards_json),
            "missing": await missing_setup(session, identity.workspace_id, applicant),
            "sent_today": await sent_today(session, identity.workspace_id),
            "attempts": [_attempt(record, job) for record, job in rows],
        }}


@router.put("/settings")
async def save_settings(
    body: AutomationRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    applicant = body.applicant.model_dump()
    async with database.transaction(identity.workspace_id) as session:
        settings = await automation(session, identity.workspace_id)
        if body.auto_apply_enabled:
            missing = await missing_setup(session, identity.workspace_id, applicant)
            if missing:
                raise HTTPException(
                    status_code=409,
                    detail="Finish setup first: " + ", ".join(missing).replace("_", " ") + ".",
                )
            if not settings.auto_apply_enabled:
                if not body.authorize_submission:
                    raise HTTPException(
                        status_code=409,
                        detail="Confirm that Auto-Apply may send applications for you.",
                    )
                settings.consented_at = utc_now()
        if body.match_digest_enabled and not settings.match_digest_enabled:
            if not identity.is_email_verified:
                raise HTTPException(
                    status_code=409, detail="Confirm your email address before turning on new-match emails."
                )
            settings.match_digest_since = utc_now()
        if body.match_digest_enabled is not None:
            settings.match_digest_enabled = body.match_digest_enabled
        settings.auto_apply_enabled = body.auto_apply_enabled
        settings.daily_scrape_enabled = body.daily_scrape_enabled
        settings.include_unknown = body.include_unknown
        settings.daily_limit = body.daily_limit
        settings.min_fit_score = body.min_fit_score
        settings.applicant_json = json.dumps(applicant)
        settings.company_boards_json = json.dumps(body.company_boards)
    return {"data": {"saved": True}}


@router.put("/answers")
async def replace_answers(
    body: ApplyAnswersRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Replace every saved answer; one that is blank or left out is forgotten."""
    answers = {question_key(label): text.strip() for label, text in body.answers.items() if text.strip()}
    async with database.transaction(identity.workspace_id) as session:
        (await automation(session, identity.workspace_id)).answers_json = json.dumps(answers)
    return {"data": {"answers": answers}}


@router.post("/jobs/{job_id}", status_code=202)
async def queue_job(
    job_id: str,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Queue one job the user picked, whatever its fit score."""
    async with database.transaction(identity.workspace_id) as session:
        job = await session.scalar(
            select(JobObservation).where(
                JobObservation.workspace_id == identity.workspace_id, JobObservation.id == job_id
            )
        )
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if detect_platform(job.url) is None:
            raise HTTPException(
                status_code=409,
                detail="This site cannot be automated. Open the job, apply there, then mark it applied.",
            )
        if not (await automation(session, identity.workspace_id)).auto_apply_enabled:
            raise HTTPException(status_code=409, detail="Switch Auto-Apply on first.")
        existing = await session.scalar(
            select(ApplyAttempt.id).where(
                ApplyAttempt.workspace_id == identity.workspace_id,
                or_(ApplyAttempt.job_id == job_id, ApplyAttempt.posting_key == posting_key(job.url)),
            )
        )
        duplicate = HTTPException(status_code=409, detail="This job is already queued or applied to.")
        if existing is not None or posting_key(job.url) in await applied_postings(
            session, identity.workspace_id
        ):
            raise duplicate
        record = ApplyAttempt(
            workspace_id=identity.workspace_id, job_id=job_id,
            posting_key=posting_key(job.url), requested_by="user",
        )
        session.add(record)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise duplicate from exc
        return {"data": _attempt(record, job)}


async def _owned(session, identity: SessionIdentity, attempt_id: str) -> ApplyAttempt:
    record = await session.scalar(
        select(ApplyAttempt)
        .where(ApplyAttempt.workspace_id == identity.workspace_id, ApplyAttempt.id == attempt_id)
        .with_for_update()
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return record


@router.post("/attempts/{attempt_id}/retry", status_code=202)
async def answer_and_retry(
    attempt_id: str,
    body: ApplyAnswersRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Save answers for every future form, then queue this application again."""
    async with database.transaction(identity.workspace_id) as session:
        record = await _owned(session, identity, attempt_id)
        if record.status not in ("needs_user", "failed", "cancelled"):
            raise HTTPException(status_code=409, detail="This application cannot be retried.")
        settings = await automation(session, identity.workspace_id)
        answers = json.loads(settings.answers_json)
        for label, text in body.answers.items():
            if text.strip():
                answers[question_key(label)] = text.strip()
        settings.answers_json = json.dumps(answers)
        record.status, record.reason_code = "queued", None
        record.questions_json, record.tries, record.claim_id = "[]", 0, None
        # The user asked for this one, so later setting changes do not drop it.
        record.requested_by = "user"
    return {"data": {"queued": True}}


@router.post("/attempts/{attempt_id}/cancel")
async def cancel_attempt(
    attempt_id: str,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        record = await _owned(session, identity, attempt_id)
        if record.status not in ("queued", "running", "needs_user", "failed"):
            raise HTTPException(status_code=409, detail="This application was already sent.")
        record.status, record.reason_code, record.lease_expires_at = "cancelled", None, None
    return {"data": {"cancelled": True}}
