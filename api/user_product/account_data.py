"""Everything one workspace owns: the user's download and complete deletion."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_product import cv_files
from api.user_product.models import (
    Account, ApplyAttempt, Base, EvaluationRun, JobApplication, JobCheck, JobObservation,
    MatchEvidence, MaterialRecord, ProfileVersion, UserCV, UserSession, Workspace, WorkspaceAutomation,
    WorkspaceIntegration, WorkspaceScrapeRun, utc_now,
)

# Section in data.json -> table. A new table must be added here or to
# NOT_EXPORTED; tests/test_user_product_account_api.py fails until it is.
EXPORTED = {
    "profile_versions": ProfileVersion,
    "cvs": UserCV,
    "jobs": JobObservation,
    "job_checks": JobCheck,
    "evaluation_runs": EvaluationRun,
    "matches": MatchEvidence,
    "searches": WorkspaceScrapeRun,
    "materials": MaterialRecord,
    "tracker": JobApplication,
    "automation": WorkspaceAutomation,
    "applications": ApplyAttempt,
    "ai_providers": WorkspaceIntegration,
    "sessions": UserSession,
}
# Token hashes and mail-queue state: security internals, not the user's content.
NOT_EXPORTED = {"account_tokens", "lifecycle_email_outbox"}
_HIDDEN = {
    "workspace_id", "account_id", "token_hash", "vault_secret_ref", "object_storage_key",
    "claim_id", "lease_expires_at",
}


def _row(record: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for column in record.__table__.columns:
        if column.name in _HIDDEN:
            continue
        value = getattr(record, column.key)
        if column.name.endswith("_json"):
            out[column.name.removesuffix("_json")] = json.loads(value)
        else:
            out[column.name] = value.isoformat() if isinstance(value, datetime) else value
    return out


async def collect(
    session: AsyncSession, *, account_id: str, workspace_id: str
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Return the download's data and its CV files as (storage key, name in the ZIP)."""
    account = await session.get(Account, account_id)
    data: dict[str, Any] = {
        "exported_at": utc_now().isoformat(),
        "account": {
            "email": account.email, "is_email_verified": account.is_email_verified,
            "created_at": account.created_at.isoformat(),
        },
    }
    files: list[tuple[str, str]] = []
    for section, model in EXPORTED.items():
        order = getattr(model, "created_at", model.workspace_id)
        rows = []
        for record in await session.scalars(
            select(model).where(model.workspace_id == workspace_id).order_by(order)
        ):
            row = _row(record)
            if model is UserCV:
                name = re.sub(r"[^\w .-]", "_", record.filename.replace("\\", "/").split("/")[-1])
                row["file"] = f"cvs/{len(rows) + 1:02d} {name}"
                files.append((record.object_storage_key, row["file"]))
            rows.append(row)
        data[section] = rows
    return data, files


class ApplicationInProgress(RuntimeError):
    """Auto-Apply is sending something for this workspace right now."""


def _remove_old_downloads() -> None:
    """A killed process or broken connection can leave a download behind."""
    for path in Path(tempfile.gettempdir()).glob("rja-export-*.zip"):
        try:
            if time.time() - path.stat().st_mtime > 3600:
                path.unlink()
        except OSError:
            continue  # in use, or another request removed it


def write_zip(data: dict[str, Any], files: list[tuple[str, str]]) -> Path:
    """Build the download in a temporary file; the caller deletes it."""
    _remove_old_downloads()
    handle, name = tempfile.mkstemp(prefix="rja-export-", suffix=".zip")
    os.close(handle)
    path = Path(name)
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            missing = set()
            for key, inside in files:
                try:
                    archive.write(cv_files.path_for(key), inside)
                except FileNotFoundError:
                    missing.add(inside)
            for cv in data["cvs"]:
                if cv["file"] in missing:
                    cv["file"] = None
            archive.writestr("data.json", json.dumps(data, indent=2, ensure_ascii=False))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


async def delete_account(session: AsyncSession, *, account_id: str, workspace_id: str) -> None:
    """Delete every row this account owns, in one transaction. Files are separate."""
    if session.get_bind().dialect.name == "postgresql":
        # Saved evidence refuses deletion unless its own workspace is being removed.
        await session.execute(
            text("SELECT set_config('app.delete_workspace', :id, true)"), {"id": workspace_id}
        )
    # Block new sign-ins, searches and applications for this account.
    # Account before workspace: a new session takes them in that order.
    await session.execute(select(Account.id).where(Account.id == account_id).with_for_update())
    await session.execute(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update())
    # Same order as the Auto-Apply worker, so it either finished or cannot start.
    for model in (WorkspaceAutomation, ApplyAttempt):
        await session.execute(
            select(model.workspace_id).where(model.workspace_id == workspace_id).with_for_update()
        )
    if await session.scalar(
        select(func.count()).select_from(ApplyAttempt).where(
            ApplyAttempt.workspace_id == workspace_id,
            ApplyAttempt.status.in_(("running", "submitting")),
            ApplyAttempt.lease_expires_at > utc_now(),
        )
    ):
        raise ApplicationInProgress
    # Children first, because several keys RESTRICT. New tables are included.
    for table in reversed(Base.metadata.sorted_tables):
        if "workspace_id" in table.c:
            await session.execute(delete(table).where(table.c.workspace_id == workspace_id))
    await session.execute(delete(Workspace).where(Workspace.id == workspace_id))
    await session.execute(delete(Account).where(Account.id == account_id))
