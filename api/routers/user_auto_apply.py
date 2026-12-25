"""Auto-Apply settings, queue and the user's answers to application questions."""

from __future__ import annotations

import json
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from api.user_product.apply_browser import asks_for_letter, question_key
from api.user_product import apply_service
from api.user_product.apply_service import (
    active_cv, applied_postings, automation, awaiting_review, candidate_facts, draft_job, is_closed,
    letter_state, missing_details, missing_setup, owned_cv, review_material, sent_today, split_reason,
    still_matches,
)
from api.user_product.ats import detect_platform, posting_key
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.draft_check import check_off_loop
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.models import ApplyAttempt, JobObservation, utc_now
from api.user_product.schemas import (
    ApplyAnswersRequest, ApproveApplicationRequest, AutomationRequest,
)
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
        "submitted_at": record.clicked_at, "has_sent_record": record.sent_json != "{}",
        "updated_at": record.updated_at,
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
            # Decisions the user still has to make are never pushed off the list.
            .order_by((ApplyAttempt.status == "awaiting_review").desc(), ApplyAttempt.updated_at.desc())
            .limit(100)
        )
        return {"data": {
            "server_enabled": server_enabled(),
            "auto_apply_enabled": settings.auto_apply_enabled,
            "daily_scrape_enabled": settings.daily_scrape_enabled,
            "include_unknown": settings.include_unknown,
            "review_before_send": settings.review_before_send,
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
        if body.review_before_send is not None:
            settings.review_before_send = body.review_before_send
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
    """Queue one job the user picked, whatever its fit score.

    With review on it waits for approval like any other application.
    """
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
        settings = await automation(session, identity.workspace_id)
        if not settings.auto_apply_enabled:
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
        review = settings.review_before_send
        limit = apply_service.MAX_AWAITING_REVIEW
        if review and await awaiting_review(session, identity.workspace_id) >= limit:
            raise HTTPException(
                status_code=409,
                detail=f"You already have {limit} applications to review. Approve or skip some first.",
            )
        record = ApplyAttempt(
            workspace_id=identity.workspace_id, job_id=job_id,
            posting_key=posting_key(job.url), requested_by="user",
            status="awaiting_review" if review else "queued",
        )
        session.add(record)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise duplicate from exc
        return {"data": _attempt(record, job)}


async def _readable(
    session, identity: SessionIdentity, attempt_id: str
) -> tuple[ApplyAttempt, JobObservation]:
    row = (await session.execute(
        select(ApplyAttempt, JobObservation)
        .join(JobObservation, JobObservation.id == ApplyAttempt.job_id)
        .where(
            ApplyAttempt.workspace_id == identity.workspace_id, ApplyAttempt.id == attempt_id,
            JobObservation.workspace_id == identity.workspace_id,
        )
    )).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return row[0], row[1]


async def _owned(session, identity: SessionIdentity, attempt_id: str) -> ApplyAttempt:
    record = await session.scalar(
        select(ApplyAttempt)
        .where(ApplyAttempt.workspace_id == identity.workspace_id, ApplyAttempt.id == attempt_id)
        .with_for_update()
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return record


def _without_letters(answers: dict[str, str]) -> dict[str, str]:
    """Drop saved cover-letter answers: a review has its own letter, or none on purpose."""
    return {key: text for key, text in answers.items() if not asks_for_letter(key)}


@router.get("/attempts/{attempt_id}/review")
async def review_attempt(
    attempt_id: str,
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Show everything this application would send, before the user decides."""
    async with database.transaction(identity.workspace_id) as session:
        record, job = await _readable(session, identity, attempt_id)
        if record.status != "awaiting_review":
            raise HTTPException(status_code=409, detail="This application is not waiting for review.")
        settings = await automation(session, identity.workspace_id)
        cv = await active_cv(session, identity.workspace_id)
        match, letter = await review_material(session, identity.workspace_id, job.id)
        # An earlier approval that came back keeps the letter as the user edited it.
        letter = json.loads(record.approved_json).get("cover_letter", letter)
        state = await letter_state(session, identity.workspace_id, record, match, letter)
        if state == "preparing" and not (server_enabled() and settings.auto_apply_enabled):
            state = "paused"  # the worker writes nothing until applications run again
        cv_text, profile = await candidate_facts(session, identity.workspace_id)
        data = {
            **_attempt(record, job),
            "eligibility": match.eligibility if match else None,
            "eligibility_reasons": json.loads(match.eligibility_reasons_json) if match else [],
            "fit_score": match.fit_score if match else None,
            "fit_reasons": json.loads(match.fit_reasons_json) if match else [],
            "cv": {"id": cv.id, "filename": cv.filename} if cv else None,
            "applicant": json.loads(settings.applicant_json),
            "answers": _without_letters(json.loads(settings.answers_json)),
            "cover_letter": letter,
        }
        draft = (letter, draft_job(job), "cover_letter") if letter and cv_text else None
    # After the transaction: the check is slow and needs no database.
    warnings, = await check_off_loop(identity.workspace_id, [draft], cv_text or "", profile)
    # Null means a letter that was not checked, which is not the same as no warnings.
    data["letter"] = {"state": state, "warnings": warnings if letter else []}
    return {"data": data}


@router.post("/attempts/{attempt_id}/approve", status_code=202)
async def approve_attempt(
    attempt_id: str,
    body: ApproveApplicationRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Store exactly what the user saw and let the worker send that version."""
    def refuse(detail: str) -> HTTPException:
        return HTTPException(status_code=409, detail=detail)

    async with database.transaction(identity.workspace_id) as session:
        record = await _owned(session, identity, attempt_id)
        if record.status != "awaiting_review":
            raise refuse("This application is not waiting for review.")
        settings = await automation(session, identity.workspace_id)
        if not settings.auto_apply_enabled:
            raise refuse("Switch Auto-Apply on first.")
        if record.posting_key in await applied_postings(session, identity.workspace_id):
            raise refuse("You marked this job as applied, so it will not be sent.")
        if await is_closed(session, identity.workspace_id, record.job_id):
            raise refuse("This job is closed, so it will not be sent. Skip it.")
        if not await still_matches(session, identity.workspace_id, settings, record):
            raise refuse("This job no longer matches your profile or settings. Skip it, or evaluate it again.")
        applicant = body.applicant.model_dump()
        missing = missing_details(applicant)
        if missing:
            raise refuse("Add these details in Settings first: " + ", ".join(missing).replace("_", " ") + ".")
        cv = await owned_cv(session, identity.workspace_id, body.cv_id)
        if cv is None:
            raise refuse("That CV was deleted. Check the CV shown now, then approve again.")
        record.approved_json = json.dumps({
            "cv_id": cv.id, "cv_name": cv.filename, "cover_letter": body.cover_letter.strip(),
            "applicant": applicant,
            "answers": _without_letters(
                {question_key(k): v.strip() for k, v in body.answers.items() if v.strip()}
            ),
        })
        record.approved_at = utc_now()
        record.status, record.reason_code = "queued", None
        record.questions_json, record.tries, record.claim_id = "[]", 0, None
        record.lease_expires_at = None
    return {"data": {"queued": True}}


@router.post("/attempts/{attempt_id}/skip")
async def skip_attempt(
    attempt_id: str,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Decide against this job for good; it is never queued or retried again."""
    async with database.transaction(identity.workspace_id) as session:
        record = await _owned(session, identity, attempt_id)
        if record.status != "awaiting_review":
            raise HTTPException(status_code=409, detail="This application is not waiting for review.")
        record.status, record.reason_code = "cancelled", "skipped"
    return {"data": {"skipped": True}}


@router.get("/attempts/{attempt_id}/sent")
async def sent_record(
    attempt_id: str,
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Return what was on the form when submit was clicked."""
    async with database.transaction(identity.workspace_id) as session:
        record, _ = await _readable(session, identity, attempt_id)
        if record.sent_json == "{}":
            raise HTTPException(status_code=404, detail="Nothing was sent for this application.")
        return {"data": {**json.loads(record.sent_json), "sent_at": record.clicked_at}}


@router.post("/attempts/{attempt_id}/retry", status_code=202)
async def answer_and_retry(
    attempt_id: str,
    body: ApplyAnswersRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Save answers for every future form, then queue this application again.

    A cover letter is written for one employer, so it stays with this application.
    """
    async with database.transaction(identity.workspace_id) as session:
        record = await _owned(session, identity, attempt_id)
        if record.status not in ("needs_user", "failed", "cancelled") or split_reason(
            record.reason_code
        )[0] == "skipped":
            raise HTTPException(status_code=409, detail="This application cannot be retried.")
        settings = await automation(session, identity.workspace_id)
        new = {question_key(label): text.strip() for label, text in body.answers.items() if text.strip()}
        kinds = {question_key(item["label"]): item["type"] for item in json.loads(record.questions_json)}
        letters = [key for key in new if asks_for_letter(key, kinds.get(key, ""))]
        general = {key: text for key, text in new.items() if key not in letters}
        settings.answers_json = json.dumps(json.loads(settings.answers_json) | general)
        # What the user has just given belongs to this application, approved or not.
        own = json.loads(record.approved_json)
        if letters:
            own["cover_letter"], own["typed"] = new[letters[0]], True
        if record.approved_at is not None:
            own["answers"] |= general
        record.approved_json = json.dumps(own)
        review = settings.review_before_send and record.approved_at is None
        record.status, record.reason_code = "awaiting_review" if review else "queued", None
        record.questions_json, record.tries, record.claim_id = "[]", 0, None
        # The user asked for this one, so later setting changes do not drop it.
        record.requested_by = "user"
    return {"data": {"queued": not review}}


@router.post("/attempts/{attempt_id}/cancel")
async def cancel_attempt(
    attempt_id: str,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        record = await _owned(session, identity, attempt_id)
        if record.status not in ("queued", "running", "needs_user", "failed", "awaiting_review"):
            raise HTTPException(status_code=409, detail="This application was already sent.")
        record.status, record.reason_code, record.lease_expires_at = "cancelled", None, None
        record.approved_at = None  # trying again needs a new approval
    return {"data": {"cancelled": True}}
