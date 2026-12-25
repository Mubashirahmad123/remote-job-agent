"""Download all of the user's data, or delete the account for good."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlalchemy.exc import DBAPIError
from starlette.background import BackgroundTask

from api.ratelimit import RateLimiter
from api.user_product import account_data, cv_files
from api.user_product.auth import SessionIdentity, off_loop, password_matches
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.models import Account
from api.user_product.schemas import DeleteAccountRequest
from api.user_product.security import clear_browser_session, cookie_secure, require_csrf

router = APIRouter(
    prefix="/api/user/v1/account", tags=["user-account"], dependencies=[Depends(require_user_identity)]
)
_DEADLOCK = "40P01"
_export_limiter = RateLimiter(limit=5, window_seconds=3600)
_delete_limiter = RateLimiter(limit=5, window_seconds=3600)


def _limit(limiter: RateLimiter, account_id: str) -> None:
    decision = limiter.allow(account_id)
    if not decision.allowed:
        raise HTTPException(
            status_code=429, detail="Too many attempts. Try again later.",
            headers={"Retry-After": str(decision.retry_after)},
        )


@router.post("/export")
async def export_data(
    request: Request,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> FileResponse:
    """Return a ZIP with the user's records (data.json) and their CV files."""
    if "range" in request.headers:  # a refused range would leave the file on disk
        raise HTTPException(status_code=400, detail="Partial downloads are not supported")
    _limit(_export_limiter, identity.account_id)
    async with database.transaction(identity.workspace_id) as session:
        data, files = await account_data.collect(
            session, account_id=identity.account_id, workspace_id=identity.workspace_id
        )
    path = await run_in_threadpool(account_data.write_zip, data, files)
    return FileResponse(
        path, media_type="application/zip", filename="job-agent-data.zip",
        headers={"Cache-Control": "no-store"}, background=BackgroundTask(path.unlink, missing_ok=True),
    )


async def _delete(database: UserDatabase, identity: SessionIdentity, password: str) -> Path | None:
    """Delete the records; return the CV folder, set aside and ready to remove."""
    aside = None
    try:
        async with database.transaction(identity.workspace_id) as session:
            account = await session.get(Account, identity.account_id)
            # 403, not 401: the session is fine, so the page must not go to sign-in.
            if account is None or not await off_loop(
                password_matches, account.password_hash, password
            ):
                raise HTTPException(status_code=403, detail="That password is not correct.")
            await account_data.delete_account(
                session, account_id=identity.account_id, workspace_id=identity.workspace_id
            )
            aside = await run_in_threadpool(cv_files.set_aside, identity.workspace_id)
    except BaseException:
        if aside is not None:  # the records stayed, so the files must too
            cv_files.restore(aside)
        raise
    return aside


@router.post("/delete", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    body: DeleteAccountRequest,
    request: Request,
    response: Response,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> Response:
    """Delete the account, every record and every CV file. It cannot be undone."""
    _limit(_delete_limiter, identity.account_id)
    for last_try in (False, True):
        try:
            aside = await _delete(database, identity, body.password)
            break
        except account_data.ApplicationInProgress as exc:
            raise HTTPException(
                status_code=409,
                detail="An application is being sent right now. Turn off Auto-Apply and try again in a few minutes.",
            ) from exc
        except OSError as exc:
            print(f"[user-account] CV files not deleted: {type(exc).__name__}", flush=True)
            raise HTTPException(
                status_code=503, detail="Your account was not deleted because a CV file is in use. Try again."
            ) from exc
        except DBAPIError as exc:
            # The worker was busy with the same rows; PostgreSQL undid this attempt.
            if last_try or getattr(exc.orig, "sqlstate", None) != _DEADLOCK:
                raise
    if aside is not None:
        try:
            await run_in_threadpool(cv_files.purge, aside)
        except OSError as exc:
            # The account is gone; the worker removes the folder later.
            print(f"[user-account] CV folder left for the worker: {type(exc).__name__}", flush=True)
    clear_browser_session(response, secure=cookie_secure(request))
    response.status_code = status.HTTP_204_NO_CONTENT
    return response
