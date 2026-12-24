"""Workspace-scoped material records and a fail-closed generation seam."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select

from api.errors import failure
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.models import JobObservation, MatchEvidence, ProfileVersion
from api.user_product.records import WorkspaceRecordsRepository
from api.user_product.schemas import (
    GenerateMaterialRequest,
    MaterialRequest,
)
from api.user_product.security import require_csrf

router = APIRouter(
    prefix="/api/user/v1/materials",
    tags=["user-materials"],
    dependencies=[Depends(require_user_identity)],
)


def _material_payload(record: Any) -> dict:
    return {
        "id": record.id,
        "kind": record.kind,
        "title": record.title,
        "content": record.content,
        "match_id": record.match_id,
        "created_at": record.created_at,
    }


@router.get("")
async def list_materials(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        records = await WorkspaceRecordsRepository(
            session, identity.workspace_id
        ).materials()
    return {"data": [_material_payload(record) for record in records]}


@router.get("/{material_id}")
async def get_material(
    material_id: str,
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        record = await WorkspaceRecordsRepository(
            session, identity.workspace_id
        ).material(material_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Material not found")
        payload = _material_payload(record)
    return {"data": payload}


@router.post("", status_code=201)
async def create_material(
    body: MaterialRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        repository = WorkspaceRecordsRepository(session, identity.workspace_id)
        if body.match_id is not None and await repository.match(body.match_id) is None:
            raise HTTPException(status_code=404, detail="Match not found")
        record = await repository.add_material(
            kind=body.kind,
            title=body.title,
            content=body.content,
            match_id=body.match_id,
        )
        payload = _material_payload(record)
    return {"data": payload}


@router.post("/generate", status_code=201)
async def generate_material(
    body: GenerateMaterialRequest,
    request: Request,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    generator = getattr(request.app.state, "user_product_material_generator", None)
    if generator is None:
        raise HTTPException(
            status_code=503,
            detail="Material generation is unavailable: no provider adapter is configured.",
        )

    async with database.transaction(identity.workspace_id) as session:
        repository = WorkspaceRecordsRepository(session, identity.workspace_id)
        match = await repository.match(body.match_id)
        if match is None:
            raise HTTPException(status_code=404, detail="Match not found")
        job = await session.scalar(
            select(JobObservation).where(
                JobObservation.workspace_id == identity.workspace_id,
                JobObservation.id == match.job_id,
            )
        )
        profile = await session.scalar(
            select(ProfileVersion).where(
                ProfileVersion.workspace_id == identity.workspace_id,
                ProfileVersion.id == match.profile_version_id,
            )
        )
        if job is None or profile is None:
            raise HTTPException(status_code=404, detail="Match evidence not found")
        generator_context = {
            "kind": body.kind,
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

    try:
        result = await generator.generate_material(**generator_context)
        validated = MaterialRequest(
            kind=body.kind,
            title=result["title"],
            content=result["content"],
            match_id=body.match_id,
        )
    except Exception as exc:
        raise failure("User material generation", exc, status_code=503) from exc

    async with database.transaction(identity.workspace_id) as session:
        record = await WorkspaceRecordsRepository(
            session, identity.workspace_id
        ).add_material(
            kind=validated.kind,
            title=validated.title,
            content=validated.content,
            match_id=validated.match_id,
        )
        payload = _material_payload(record)
    return {"data": payload}
