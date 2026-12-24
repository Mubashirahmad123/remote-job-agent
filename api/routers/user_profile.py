"""Workspace-bound profile policy routes for the future user product."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException

from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.profiles import WorkspaceProfileRepository
from api.user_product.schemas import ProfilePolicyRequest
from api.user_product.security import require_csrf

router = APIRouter(
    prefix="/api/user/v1/profile",
    tags=["user-profile"],
    dependencies=[Depends(require_user_identity)],
)


def _profile_payload(record) -> dict:
    policy = json.loads(record.policy_json)
    return {
        "id": record.id,
        "version": record.version,
        "created_at": record.created_at,
        "policy": policy,
    }


@router.get("")
async def current_profile(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        record = await WorkspaceProfileRepository(session, identity.workspace_id).latest()
    return {"data": _profile_payload(record) if record is not None else None}


@router.get("/versions")
async def profile_history(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        records = await WorkspaceProfileRepository(
            session, identity.workspace_id
        ).history()
    return {"data": [_profile_payload(record) for record in records]}


@router.get("/versions/{version}")
async def profile_version(
    version: int,
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        record = await WorkspaceProfileRepository(
            session, identity.workspace_id
        ).get_version(version)
    if record is None:
        raise HTTPException(status_code=404, detail="Profile version not found")
    return {"data": _profile_payload(record)}


@router.put("")
async def save_profile(
    body: ProfilePolicyRequest,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    async with database.transaction(identity.workspace_id) as session:
        record = await WorkspaceProfileRepository(session, identity.workspace_id).create_version(
            body.model_dump()
        )
    return {"data": _profile_payload(record)}
