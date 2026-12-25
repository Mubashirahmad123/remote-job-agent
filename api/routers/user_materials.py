"""Workspace-scoped material records and a fail-closed generation seam."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.errors import failure
from api.ratelimit import RateLimiter
from api.user_product.apply_service import active_cv, candidate_facts, material_context
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.draft_check import Facts, unsupported_claims
from api.user_product.llm import MaterialGenerator, ProviderError, workspace_provider
from api.user_product.models import JobObservation, MatchEvidence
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


_generation_limiter = RateLimiter(limit=30, window_seconds=3600)


async def _material_payloads(session: AsyncSession, workspace_id: str, records: list[Any]) -> list[dict]:
    """Describe materials, each checked against the CV and profile as they are now.

    ``warnings`` is null when nothing was checked: no active CV, or no job.
    """
    cv_text, profile = await candidate_facts(session, workspace_id)
    rows = await session.execute(
        select(MatchEvidence.id, JobObservation.title, JobObservation.company, JobObservation.description)
        .join(JobObservation, JobObservation.id == MatchEvidence.job_id)
        .where(
            MatchEvidence.workspace_id == workspace_id,
            JobObservation.workspace_id == workspace_id,
            MatchEvidence.id.in_({record.match_id for record in records if record.match_id}),
        )
    )
    jobs = {row.id: {"title": row.title, "company": row.company, "description": row.description} for row in rows}
    checked = [
        (record.content, jobs[record.match_id], record.kind) if cv_text and record.match_id in jobs else None
        for record in records
    ]

    def check() -> list[list[dict] | None]:
        cv = Facts(cv_text or "")
        return [
            unsupported_claims(item[0], cv, job=item[1], profile=profile, kind=item[2]) if item else None
            for item in checked
        ]

    # Up to 100 drafts: keep this off the event loop.
    warnings = await asyncio.to_thread(check)
    return [{
        "id": record.id,
        "kind": record.kind,
        "title": record.title,
        "content": record.content,
        "match_id": record.match_id,
        "created_at": record.created_at,
        "warnings": found,
    } for record, found in zip(records, warnings)]


@router.get("")
async def list_materials(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        records = await WorkspaceRecordsRepository(
            session, identity.workspace_id
        ).materials()
        return {"data": await _material_payloads(session, identity.workspace_id, records)}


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
        payload, = await _material_payloads(session, identity.workspace_id, [record])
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
        payload, = await _material_payloads(session, identity.workspace_id, [record])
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
    custody = getattr(request.app.state, "user_product_secret_custody", None)
    if generator is None and custody is None:
        raise HTTPException(
            status_code=503,
            detail="Material generation is unavailable: no provider adapter is configured.",
        )

    async with database.transaction(identity.workspace_id) as session:
        match = await WorkspaceRecordsRepository(
            session, identity.workspace_id
        ).match(body.match_id)
        if match is None:
            raise HTTPException(status_code=404, detail="Match not found")
        context = await material_context(session, identity.workspace_id, match)
        cv = await active_cv(session, identity.workspace_id)
    if context is None:
        raise HTTPException(status_code=404, detail="Match evidence not found")
    generator_context = {"kind": body.kind, **context}

    try:
        if generator is None:
            if cv is None:
                raise HTTPException(status_code=409, detail="Choose an active CV first.")
            decision = _generation_limiter.allow(identity.workspace_id)
            if not decision.allowed:
                raise HTTPException(
                    status_code=429, detail="Too many documents this hour. Try again later.",
                    headers={"Retry-After": str(decision.retry_after)},
                )
            client = await workspace_provider(database, custody, identity.workspace_id)
            generator = MaterialGenerator(client, cv.extracted_text or "")
        result = await generator.generate_material(**generator_context)
        validated = MaterialRequest(
            kind=body.kind,
            title=result["title"],
            content=result["content"],
            match_id=body.match_id,
        )
    except HTTPException:
        raise
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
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
        payload, = await _material_payloads(session, identity.workspace_id, [record])
    return {"data": payload}
