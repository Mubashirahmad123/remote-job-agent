"""Workspace-owned application tracker."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import delete, select

from api.user_product.apply_service import set_stage
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.models import JobApplication, JobObservation, utc_now
from api.user_product.schemas import TrackerRequest
from api.user_product.security import require_csrf

router = APIRouter(
    prefix="/api/user/v1/tracker",
    tags=["user-tracker"],
    dependencies=[Depends(require_user_identity)],
)

FOLLOW_UP_AFTER = timedelta(days=7)
# No reminder later than this after applying.
FOLLOW_UP_UNTIL = timedelta(days=30)


def _utc(value: datetime) -> datetime:
    """SQLite returns naive datetimes; they are stored as UTC."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def follow_up(record: JobApplication, now: datetime) -> dict:
    """When to follow up: 7 days after applying or the last change to the entry.

    ``follow_up_on`` is a UTC date, or None when no reminder will come.
    """
    if record.stage == "applied" and record.applied_at is not None:
        applied = _utc(record.applied_at)
        due_at = max(applied, _utc(record.updated_at)) + FOLLOW_UP_AFTER
        last = applied + FOLLOW_UP_UNTIL
        if due_at <= last and now <= last:
            return {"follow_up_due": now >= due_at, "follow_up_on": due_at.date()}
    return {"follow_up_due": False, "follow_up_on": None}


def _entry(record: JobApplication, job: JobObservation) -> dict:
    return {
        "job_id": job.id, "title": job.title, "company": job.company, "url": job.url,
        "stage": record.stage, "notes": record.notes,
        "applied_at": record.applied_at, "updated_at": record.updated_at,
        **follow_up(record, utc_now()),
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
