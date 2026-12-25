"""Synchronous profile-driven evaluation of a user's own stored jobs."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from api.errors import failure
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.job_matching import evaluate_job, skill_gap, stored_job_payload
from api.user_product.models import ProfileVersion, utc_now
from api.user_product.records import WorkspaceRecordsRepository
from api.user_product.schemas import EvaluateJobsRequest
from api.user_product.security import require_csrf

router = APIRouter(
    prefix="/api/user/v1/runs",
    tags=["user-runs"],
    dependencies=[Depends(require_user_identity)],
)


def _run_payload(run) -> dict:
    return {
        "id": run.id,
        "profile_version_id": run.profile_version_id,
        "status": run.status,
        "evaluated_jobs": run.evaluated_jobs,
        "error_code": run.error_code,
        "created_at": run.created_at,
        "completed_at": run.completed_at,
    }


@router.post("/evaluate", status_code=201)
async def evaluate_stored_jobs(
    body: EvaluateJobsRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    if body.job_ids is not None and len(set(body.job_ids)) != len(body.job_ids):
        raise HTTPException(status_code=422, detail="job_ids must not contain duplicates")

    async with database.transaction(identity.workspace_id) as session:
        repository = WorkspaceRecordsRepository(session, identity.workspace_id)
        profile = await session.scalar(
            select(ProfileVersion)
            .where(ProfileVersion.workspace_id == identity.workspace_id)
            .order_by(ProfileVersion.version.desc())
            .limit(1)
        )
        if profile is None:
            raise HTTPException(status_code=409, detail="Save a profile before evaluating jobs")
        jobs = await repository.jobs(body.job_ids)
        if body.job_ids is not None and len(jobs) != len(body.job_ids):
            raise HTTPException(status_code=404, detail="One or more stored jobs were not found")
        profile_id = profile.id
        profile_policy = json.loads(profile.policy_json)
        job_inputs = [
            {"id": job.id, "title": job.title, "company": job.company,
             "description": job.description, "facts": json.loads(job.facts_json)}
            for job in jobs
        ]
        run = await repository.create_run(profile_version_id=profile_id)
        run_id = run.id

    try:
        async with database.transaction(identity.workspace_id) as session:
            repository = WorkspaceRecordsRepository(session, identity.workspace_id)
            for job in job_inputs:
                decision = evaluate_job(profile_policy, job)
                await repository.add_match(
                    run_id=run_id,
                    job_id=job["id"],
                    profile_version_id=profile_id,
                    eligibility=decision["eligibility"],
                    eligibility_reasons=decision["eligibility_reasons"],
                    fit_score=decision["fit_score"],
                    fit_reasons=decision["fit_reasons"],
                )
            run = await repository.run(run_id)
            if run is None:
                raise RuntimeError("run disappeared within its workspace")
            run.status = "completed"
            run.evaluated_jobs = len(job_inputs)
            run.completed_at = utc_now()
            payload = _run_payload(run)
    except Exception as exc:
        # The running record was committed separately. Mark failure in a fresh
        # transaction, without returning exception details or partial results.
        try:
            async with database.transaction(identity.workspace_id) as session:
                run = await WorkspaceRecordsRepository(
                    session, identity.workspace_id
                ).run(run_id)
                if run is not None:
                    run.status = "failed"
                    run.error_code = type(exc).__name__[:64]
                    run.completed_at = utc_now()
        except Exception as persist_error:
            # A database outage can prevent recording the failure. Do not mask
            # the original failure with a second persistence error.
            failure("Persist failed user job run", persist_error, status_code=500)
        raise failure("User job evaluation", exc, status_code=500) from exc

    return {"data": payload}


@router.get("")
async def list_runs(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        runs = await WorkspaceRecordsRepository(
            session, identity.workspace_id
        ).runs()
    return {"data": [_run_payload(run) for run in runs]}


@router.get("/{run_id}/matches")
async def run_matches(
    run_id: str,
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        repository = WorkspaceRecordsRepository(session, identity.workspace_id)
        if await repository.run(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")
        matches = await repository.matches(run_id)
        jobs = {job.id: job for job in await repository.jobs([m.job_id for m in matches])}
        profiles = await session.scalars(
            select(ProfileVersion).where(
                ProfileVersion.workspace_id == identity.workspace_id,
                ProfileVersion.id.in_({match.profile_version_id for match in matches}),
            )
        )
        policies = {profile.id: json.loads(profile.policy_json) for profile in profiles}
        data = [
            {
                "id": match.id,
                "run_id": match.run_id,
                "profile_version_id": match.profile_version_id,
                "job_observation_id": match.job_id,
                "job_title": jobs[match.job_id].title,
                "company": jobs[match.job_id].company,
                "eligibility": match.eligibility,
                "eligibility_reasons": json.loads(match.eligibility_reasons_json),
                "fit_score": match.fit_score,
                "fit_reasons": json.loads(match.fit_reasons_json),
                "created_at": match.created_at,
            }
            for match in matches
            if match.job_id in jobs
        ]
        job_inputs = {job_id: stored_job_payload(job) for job_id, job in jobs.items()}

    def add_skill_gaps() -> None:
        for item in data:
            item["skill_gap"] = skill_gap(
                policies[item["profile_version_id"]], job_inputs[item["job_observation_id"]]
            )

    # Reading many long postings is CPU work; keep it off the event loop.
    await asyncio.to_thread(add_skill_gaps)
    return {"data": data}
