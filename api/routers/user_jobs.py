"""Authenticated workspace-scoped storage for user-observed job postings."""

from fastapi import APIRouter, Depends, HTTPException

from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.job_matching import stored_job_payload
from api.user_product.records import WorkspaceRecordsRepository
from api.user_product.schemas import StoredJobRequest
from api.user_product.security import require_csrf

router = APIRouter(
    prefix="/api/user/v1/jobs",
    tags=["user-jobs"],
    dependencies=[Depends(require_user_identity)],
)


@router.get("")
async def list_jobs(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        jobs = await WorkspaceRecordsRepository(session, identity.workspace_id).jobs()
    return {"data": [stored_job_payload(job) for job in jobs]}


@router.post("", status_code=201)
async def create_job(
    body: StoredJobRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    if body.url and not body.url.startswith(("https://", "http://")):
        raise HTTPException(status_code=422, detail="Job URL must use HTTP or HTTPS")
    async with database.transaction(identity.workspace_id) as session:
        record = await WorkspaceRecordsRepository(session, identity.workspace_id).add_job(
            title=body.title,
            company=body.company,
            url=body.url,
            description=body.description,
            facts=body.facts.model_dump(),
        )
        result = stored_job_payload(record)
    return {"data": result}
