"""Authenticated workspace-scoped public-board scrape runs."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError

from api.ratelimit import RateLimiter
from api.user_product.auth import SessionIdentity
from api.user_product.database import UserDatabase
from api.user_product.deps import get_user_database, require_user_identity
from api.user_product.records import WorkspaceScrapeRepository
from api.user_product.schemas import ScrapeRunListResponse, ScrapeRunResponse
from api.user_product.scrape_service import (
    SourceAdapter, create_scrape_run, execute_user_scrape, fail_stale_runs, latest_profile,
    workspace_adapters,
)
from api.user_product.scraper_adapters import PUBLIC_BOARD_ADAPTERS
from api.user_product.security import require_csrf

router = APIRouter(
    prefix="/api/user/v1/scrapes",
    tags=["user-scrapes"],
    dependencies=[Depends(require_user_identity)],
)


def _run_payload(run: Any) -> dict[str, Any]:
    return {
        "id": run.id,
        "profile_version_id": run.profile_version_id,
        "evaluation_run_id": run.evaluation_run_id,
        "status": run.status,
        "source_results": json.loads(run.source_results_json),
        "events": json.loads(run.events_json),
        "fetched_jobs": run.fetched_jobs,
        "saved_jobs": run.saved_jobs,
        "error_code": run.error_code,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "completed_at": run.completed_at,
    }


_scrape_limiter = RateLimiter(limit=10, window_seconds=3600)


@router.post("", status_code=202, response_model=ScrapeRunResponse)
async def start_scrape(
    request: Request,
    background_tasks: BackgroundTasks,
    _: None = Depends(require_csrf),
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict[str, Any]:
    decision = _scrape_limiter.allow(identity.workspace_id)
    if not decision.allowed:
        raise HTTPException(
            status_code=429, detail="Too many searches. Try again later.",
            headers={"Retry-After": str(decision.retry_after)},
        )
    adapters: dict[str, SourceAdapter] = dict(
        getattr(request.app.state, "user_scrape_adapters", PUBLIC_BOARD_ADAPTERS)
    )
    if not adapters:
        raise HTTPException(status_code=503, detail="No public-board adapters are available")

    try:
        async with database.transaction(identity.workspace_id) as session:
            repository = WorkspaceScrapeRepository(session, identity.workspace_id)
            await fail_stale_runs(session, identity.workspace_id)
            if await repository.active_run() is not None:
                raise HTTPException(
                    status_code=409, detail="A scrape is already running for this workspace"
                )
            profile = await latest_profile(session, identity.workspace_id)
            if profile is None:
                raise HTTPException(
                    status_code=409, detail="Save a search profile before starting a scrape"
                )
            adapters = await workspace_adapters(session, identity.workspace_id, adapters)
            run = await create_scrape_run(session, identity.workspace_id, profile.id, adapters)
            payload = _run_payload(run)
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail="A scrape is already running for this workspace"
        ) from exc

    background_tasks.add_task(
        execute_user_scrape,
        database,
        identity.workspace_id,
        payload["id"],
        adapters,
    )
    return payload


@router.get("", response_model=ScrapeRunListResponse)
async def list_scrapes(
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    async with database.transaction(identity.workspace_id) as session:
        runs = await WorkspaceScrapeRepository(
            session, identity.workspace_id
        ).runs(limit=limit)
    return {"data": [_run_payload(run) for run in runs]}


@router.get("/{run_id}", response_model=ScrapeRunResponse)
async def get_scrape(
    run_id: str,
    identity: SessionIdentity = Depends(require_user_identity),
    database: UserDatabase = Depends(get_user_database),
) -> dict[str, Any]:
    async with database.transaction(identity.workspace_id) as session:
        run = await WorkspaceScrapeRepository(
            session, identity.workspace_id
        ).run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Scrape run not found")
    return _run_payload(run)
