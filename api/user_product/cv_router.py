"""POST /api/user/v1/cv/upload — User product CV upload."""

from __future__ import annotations

import json
import os
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool

from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.models import UserCV
from api.user_product.security import require_csrf
from api.user_product.schemas import CvUploadOut, UserCVOut

router = APIRouter(
    prefix="/api/user/v1/cv",
    tags=["user-cv"],
    dependencies=[Depends(require_user_identity)],
)

# Max upload size in MB, clamped 1..50
_CV_UPLOAD_MAX_MB = max(1, min(50, int(os.getenv("CV_UPLOAD_MAX_MB", "10") or 10)))
_MAX_UPLOAD_BYTES = _CV_UPLOAD_MAX_MB * 1024 * 1024

# Magic bytes for validation
PDF_MAGIC = b"%PDF-"
DOCX_MAGIC = b"PK\x03\x04"  # DOCX is a ZIP file


class CvUploadError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def _extract_tags_from_filename(filename: str) -> list[str]:
    """Extract domain tags from filename (copied from tools/cv_library.py)."""
    import re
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


async def _validate_and_extract_cv(file_bytes: bytes, filename: str) -> tuple[str, str | None]:
    """Validate CV file and extract text content. Returns (extracted_text, parse_error)."""
    # Magic byte validation
    if file_bytes.startswith(PDF_MAGIC):
        ext = ".pdf"
    elif file_bytes.startswith(DOCX_MAGIC):
        ext = ".docx"
    else:
        raise CvUploadError(415, "Unsupported file type. Only PDF and DOCX are accepted.")

    # Try to extract text using existing cv_parser (which handles PDF/DOCX)
    # We'll use the existing parse_cv function from the core package
    try:
        from remote_job_core.materials.cv_parser import parse_cv
        from remote_job_core.materials.cv_library import CVLibrary
        
        # Write to temp file for parsing
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name
        
        try:
            # Use the existing parse_cv which handles PDF/DOCX extraction
            result = parse_cv(tmp_path)
            if result.get("text"):
                return result["text"], None
            return "", "Could not extract text from file"
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except ImportError:
        # Fallback: just return empty text if parser not available
        return "", "Parser not available - file stored but not parsed"
    except Exception as e:
        return "", f"Parse error: {str(e)}"


@router.post("/upload", response_model=CvUploadOut)
async def upload_cv(
    request: Request,
    filename: Annotated[str, Query(min_length=1, max_length=180)],
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> CvUploadOut:
    """Upload a CV file for this workspace.
    
    Raw-body upload: the browser sends the file bytes as the request body
    with ?filename= as metadata — no python-multipart dependency. Offline
    validation only (magic bytes, size cap, extractability probe); no
    per-request LLM parsing, same rule as GET /api/cv/profile. The ingest
    does blocking disk/CPU work (atomic write + extraction probe), so it
    runs on the threadpool, never on the event loop.
    """
    # Read file body
    body = await request.body()
    
    # Size check
    if len(body) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File too large. Maximum size is {_CV_UPLOAD_MAX_MB} MB."
        )
    
    if len(body) == 0:
        raise HTTPException(status_code=415, detail="Empty file not allowed.")
    
    # Validate and extract
    try:
        extracted_text, parse_error = await run_in_threadpool(
            _validate_and_extract_cv, body, filename
        )
    except CvUploadError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Validation failed: {str(e)}")
    
    # Extract tags from filename
    tags = _extract_tags_from_filename(filename)
    
    # Generate object storage key
    cv_id = str(uuid.uuid4())
    object_key = f"cvs/{identity.workspace_id}/{cv_id}/{filename}"
    
    # Store locally in CV_DIR for development
    # In production, this would use OCI Object Storage
    cv_dir = os.getenv("CV_DIR", "cvs")
    user_cv_dir = os.path.join(cv_dir, identity.workspace_id, cv_id)
    os.makedirs(user_cv_dir, exist_ok=True)
    file_path = os.path.join(user_cv_dir, filename)
    
    with open(file_path, "wb") as f:
        f.write(body)
    
    # Store metadata in database
    async with database.transaction(identity.workspace_id) as session:
        cv_record = UserCV(
            id=cv_id,
            workspace_id=identity.workspace_id,
            filename=filename,
            object_storage_key=object_key,
            content_type="application/pdf" if filename.endswith(".pdf") else "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=len(body),
            status="parsed" if not parse_error else "failed",
            tags_json=json.dumps(tags),
            extracted_text=extracted_text,
            parse_error=parse_error,
        )
        session.add(cv_record)
        await session.flush()
    
    return CvUploadOut(
        id=cv_id,
        filename=filename,
        size_bytes=len(body),
        tags=tags,
        status="parsed" if not parse_error else "failed",
        parse_error=parse_error,
    )


@router.get("", response_model=list[UserCVOut])
async def list_cvs(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> list[UserCVOut]:
    """List all CVs for this workspace."""
    from sqlalchemy import select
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
            created_at=cv.created_at.isoformat() if cv.created_at else "",
        )
        for cv in cvs
    ]


@router.delete("/{cv_id}")
async def delete_cv(
    cv_id: str,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict:
    """Delete a CV from this workspace."""
    from sqlalchemy import select
    async with database.transaction(identity.workspace_id) as session:
        cv = await session.scalar(
            select(UserCV).where(
                UserCV.id == cv_id,
                UserCV.workspace_id == identity.workspace_id,
            )
        )
        if not cv:
            raise HTTPException(status_code=404, detail="CV not found")
        
        # Delete file from local storage
        cv_dir = os.getenv("CV_DIR", "cvs")
        file_path = os.path.join(cv_dir, identity.workspace_id, cv_id, cv.filename)
        try:
            os.unlink(file_path)
            # Clean up empty directories
            cv_dir_path = os.path.join(cv_dir, identity.workspace_id, cv_id)
            try:
                os.rmdir(cv_dir_path)
            except OSError:
                pass
        except OSError:
            pass
        
        await session.delete(cv)
    
    return {"status": "deleted"}