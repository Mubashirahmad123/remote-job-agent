"""Workspace-owned CV upload, listing, and deletion for the user product."""

from __future__ import annotations

import json
import os
import re
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import IntegrityError
from sqlalchemy import func, select, update

from api.ratelimit import RateLimiter
from api.user_product import cv_files
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.models import UserCV, uuid_text
from api.user_product.schemas import CvUploadOut, UserCVOut
from api.user_product.security import require_csrf

router = APIRouter(
    prefix="/api/user/v1/cv",
    tags=["user-cv"],
    dependencies=[Depends(require_user_identity)],
)


MAX_CVS = 20
_upload_limiter = RateLimiter(limit=20, window_seconds=3600)


def _max_upload_mb() -> int:
    """CV_UPLOAD_MAX_MB clamped to 1..50, so a bad value cannot disable the cap."""
    try:
        configured = int(os.getenv("CV_UPLOAD_MAX_MB", "").strip() or 10)
    except ValueError:
        configured = 10
    return max(1, min(50, configured))


def _display_name(filename: str) -> str:
    """Drop any client path and control characters; never used to build a path."""
    name = PurePosixPath(filename.replace("\\", "/")).name
    return "".join(char for char in name if char.isprintable()).strip()


async def _read_body(request: Request) -> bytes:
    """Read the body, stopping as soon as it passes the cap."""
    max_mb = _max_upload_mb()
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max_mb * 1024 * 1024:
            raise HTTPException(
                status_code=413, detail=f"File too large. Maximum size is {max_mb} MB."
            )
    return bytes(body)


def _extract_tags_from_filename(filename: str) -> list[str]:
    """Extract domain tags from filename (copied from tools/cv_library.py)."""
    _DOMAIN_TAGS = [
        "fullstack", "full_stack", "full-stack",
        "backend", "back_end", "back-end",
        "frontend", "front_end", "front-end",
        "mobile",
        "devops",
        "python",
        "react",
        "node",
        "java",
        "senior",
        "junior",
        "general",
    ]
    _DOMAIN_NORMALISE = {
        "full_stack": "fullstack",
        "full-stack": "fullstack",
        "back_end": "backend",
        "back-end": "backend",
        "front_end": "frontend",
        "front-end": "frontend",
    }

    stem = filename.rsplit(".", 1)[0].lower()
    normalised = re.sub(r"[-_ ]", " ", stem)
    found = []
    for tag in _DOMAIN_TAGS:
        tag_norm = re.sub(r"[-_ ]", " ", tag)
        if re.search(r"\b" + re.escape(tag_norm) + r"\b", normalised):
            canonical = _DOMAIN_NORMALISE.get(tag, tag)
            if canonical not in found:
                found.append(canonical)
    return found if found else ["general"]


@router.post("/upload", response_model=CvUploadOut)
async def upload_cv(
    request: Request,
    filename: Annotated[str, Query(min_length=1, max_length=180)],
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> CvUploadOut:
    """Validate, read, and store one CV for the authenticated workspace.

    The browser sends raw file bytes with ``?filename=`` as metadata. A file is
    kept only if text can be read from it; otherwise nothing is stored.
    """
    decision = _upload_limiter.allow(identity.workspace_id)
    if not decision.allowed:
        raise HTTPException(
            status_code=429, detail="Too many uploads. Try again later.",
            headers={"Retry-After": str(decision.retry_after)},
        )
    async with database.transaction(identity.workspace_id) as session:
        stored = await session.scalar(
            select(func.count()).select_from(UserCV).where(
                UserCV.workspace_id == identity.workspace_id
            )
        )
    if stored >= MAX_CVS:
        raise HTTPException(
            status_code=409, detail=f"You can keep up to {MAX_CVS} CVs. Delete one first."
        )
    name = _display_name(filename)
    extension = PurePosixPath(name).suffix.lower()
    body = await _read_body(request)
    magic, content_type = cv_files.CV_TYPES.get(extension, (None, ""))
    if magic is None or not body.startswith(magic):
        raise HTTPException(
            status_code=415,
            detail="Unsupported file. Upload a PDF or DOCX whose content matches its extension.",
        )

    text = await run_in_threadpool(cv_files.extract_text, body, extension)
    if not text:
        raise HTTPException(
            status_code=422,
            detail=(
                "We could not read any text from this file. It may be damaged, "
                "scanned as an image, or too large to read. Nothing was saved."
            ),
        )

    cv_id = uuid_text()
    key = f"{identity.workspace_id}/{cv_id}{extension}"
    tags = _extract_tags_from_filename(name)
    await run_in_threadpool(cv_files.store, key, body)
    try:
        async with database.transaction(identity.workspace_id) as session:
            session.add(
                UserCV(
                    id=cv_id,
                    workspace_id=identity.workspace_id,
                    filename=name,
                    object_storage_key=key,
                    content_type=content_type,
                    size_bytes=len(body),
                    status="parsed",
                    tags_json=json.dumps(tags),
                    extracted_text=text,
                    is_active=stored == 0,
                )
            )
    except IntegrityError as exc:
        # Two first uploads at once both tried to become the active CV.
        cv_files.delete(key)
        raise HTTPException(status_code=409, detail="Another upload finished first. Try again.") from exc
    except BaseException:
        cv_files.delete(key)
        raise

    return CvUploadOut(
        id=cv_id, filename=name, size_bytes=len(body), tags=tags, status="parsed"
    )


@router.get("", response_model=list[UserCVOut])
async def list_cvs(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> list[UserCVOut]:
    """List all CVs for this workspace."""
    async with database.transaction(identity.workspace_id) as session:
        result = await session.scalars(
            select(UserCV)
            .where(UserCV.workspace_id == identity.workspace_id)
            .order_by(UserCV.created_at.desc())
        )
        cvs = list(result)

    return [
        UserCVOut(
            id=cv.id,
            filename=cv.filename,
            size_bytes=cv.size_bytes,
            tags=json.loads(cv.tags_json) if cv.tags_json else [],
            status=cv.status,
            parse_error=cv.parse_error,
            is_active=cv.is_active,
            created_at=cv.created_at.isoformat() if cv.created_at else "",
        )
        for cv in cvs
    ]


@router.put("/{cv_id}/active")
async def activate_cv(
    cv_id: str,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Choose the one CV used for generated materials and applications."""
    async with database.transaction(identity.workspace_id) as session:
        owned = UserCV.workspace_id == identity.workspace_id
        cv = await session.scalar(select(UserCV).where(owned, UserCV.id == cv_id))
        if cv is None:
            raise HTTPException(status_code=404, detail="CV not found")
        await session.execute(update(UserCV).where(owned).values(is_active=False))
        await session.execute(
            update(UserCV).where(owned, UserCV.id == cv_id).values(is_active=True)
        )
    return {"status": "active"}


@router.delete("/{cv_id}")
async def delete_cv(
    cv_id: str,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Delete a CV from this workspace."""
    async with database.transaction(identity.workspace_id) as session:
        cv = await session.scalar(
            select(UserCV).where(
                UserCV.id == cv_id,
                UserCV.workspace_id == identity.workspace_id,
            )
        )
        if not cv:
            raise HTTPException(status_code=404, detail="CV not found")

        # File first: if this fails the record survives and deletion can be retried.
        await run_in_threadpool(cv_files.delete, cv.object_storage_key)
        await session.delete(cv)

    return {"status": "deleted"}
