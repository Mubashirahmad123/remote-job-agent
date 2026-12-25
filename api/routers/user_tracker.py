"""Workspace-owned application tracker."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import delete, select

from api.user_product.apply_service import set_stage
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.models import JobApplication, JobObservation
from api.user_product.schemas import TrackerRequest
from api.user_product.security import require_csrf

router = APIRouter(
    prefix="/api/user/v1/tracker",
    tags=["user-tracker"],
    dependencies=[Depends(require_user_identity)],
)


def _entry(record: JobApplication, job: JobObservation) -> dict:
    return {
        "job_id": job.id, "title": job.title, "company": job.company, "url": job.url,
        "stage": record.stage, "notes": record.notes,
        "applied_at": record.applied_at, "updated_at": record.updated_at,
    }


@router.get("")
async def list_entries(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        rows = await session.execute(
            select(JobApplication, JobObservation)
            .join(JobObservation, JobObservation.id == JobApplication.job_id)
            .where(
                JobApplication.workspace_id == identity.workspace_id,
                JobObservation.workspace_id == identity.workspace_id,
            )
            .order_by(JobApplication.updated_at.desc())
        )
        return {"data": [_entry(record, job) for record, job in rows]}


@router.put("/{job_id}")
async def save_entry(
    job_id: str,
    body: TrackerRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        job = await session.scalar(
            select(JobObservation).where(
                JobObservation.workspace_id == identity.workspace_id, JobObservation.id == job_id
            )
        )
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        record = await set_stage(session, identity.workspace_id, job_id, body.stage, body.notes)
        return {"data": _entry(record, job)}


@router.delete("/{job_id}", status_code=204)
async def remove_entry(
    job_id: str,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> Response:
    async with database.transaction(identity.workspace_id) as session:
        result = await session.execute(
            delete(JobApplication).where(
                JobApplication.workspace_id == identity.workspace_id, JobApplication.job_id == job_id
            )
        )
    if not result.rowcount:
        raise HTTPException(status_code=404, detail="Tracker entry not found")
    return Response(status_code=204)
