"""Execution service for user-triggered, workspace-scoped public-board runs."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import select, update

from api.user_product.apply_service import automation
from api.user_product.ats import company_board_adapters
from api.user_product.job_matching import evaluate_job
from api.user_product.models import (
    EvaluationRun,
    JobObservation,
    ProfileVersion,
    WorkspaceScrapeRun,
    utc_now,
)
from api.user_product.records import (
    WorkspaceRecordsRepository,
    WorkspaceScrapeRepository,
)
from api.user_product.scraper_adapters import ScrapeSourceError, is_profile_relevant

logger = logging.getLogger(__name__)
SourceAdapter = Callable[[dict[str, Any]], list[dict[str, Any]]]


STALE_RUN = timedelta(minutes=30)
# Sources not started by then are reported as failed, so one run cannot block others.
RUN_SECONDS = 600


async def workspace_adapters(session, workspace_id: str, base: dict) -> dict[str, SourceAdapter]:
    """Public boards plus the company career pages this user added."""
    boards = json.loads((await automation(session, workspace_id)).company_boards_json)
    return {**base, **company_board_adapters(boards)}


async def fail_stale_runs(session, workspace_id: str) -> None:
    """Close runs whose process died, so the workspace can start a new one."""
    await session.execute(
        update(WorkspaceScrapeRun)
        .where(
            WorkspaceScrapeRun.workspace_id == workspace_id,
            WorkspaceScrapeRun.status.in_(("pending", "running")),
            WorkspaceScrapeRun.created_at <= utc_now() - STALE_RUN,
        )
        .values(status="failed", error_code="run_interrupted", completed_at=utc_now())
    )


async def latest_profile(session, workspace_id: str) -> ProfileVersion | None:
    return await session.scalar(
        select(ProfileVersion)
        .where(ProfileVersion.workspace_id == workspace_id)
        .order_by(ProfileVersion.version.desc())
        .limit(1)
    )


async def create_scrape_run(session, workspace_id: str, profile_id: str, sources) -> WorkspaceScrapeRun:
    return await WorkspaceScrapeRepository(session, workspace_id).create_run(
        profile_version_id=profile_id,
        source_results=[
            {"source": source, "status": "pending", "fetched_jobs": 0, "saved_jobs": 0, "error_code": None}
            for source in sources
        ],
    )


def _canonical_url(value: str) -> str:
    parsed = urlsplit(value)
    return urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), parsed.query, "")
    )


def _source_results(run: WorkspaceScrapeRun) -> list[dict[str, Any]]:
    return json.loads(run.source_results_json)


def _append_event(
    run: WorkspaceScrapeRun,
    *,
    event_type: str,
    message: str,
    source: str | None = None,
    level: str = "info",
) -> None:
    events = json.loads(run.events_json)
    events.append(
        {
            "timestamp": utc_now().isoformat(),
            "type": event_type,
            "source": source,
            "level": level,
            "message": message,
        }
    )
    run.events_json = json.dumps(events[-50:], sort_keys=True, separators=(",", ":"))


async def _persist_source_result(
    database: Any,
    workspace_id: str,
    run_id: str,
    source_name: str,
    *,
    status: str,
    fetched_jobs: int,
    saved_jobs: int,
    error_code: str | None,
    event_message: str,
    event_level: str = "info",
) -> None:
    async with database.transaction(workspace_id) as session:
        run = await WorkspaceScrapeRepository(session, workspace_id).run(run_id)
        if run is None:
            raise RuntimeError("scrape run is no longer available")
        results = _source_results(run)
        for result in results:
            if result["source"] == source_name:
                result.update(
                    status=status,
                    fetched_jobs=fetched_jobs,
                    saved_jobs=saved_jobs,
                    error_code=error_code,
                )
                break
        else:
            raise RuntimeError("scrape source is not part of this run")
        run.source_results_json = json.dumps(results, sort_keys=True, separators=(",", ":"))
        run.fetched_jobs = sum(item["fetched_jobs"] for item in results)
        run.saved_jobs = sum(item["saved_jobs"] for item in results)
        _append_event(
            run,
            event_type="source",
            source=source_name,
            level=event_level,
            message=event_message,
        )


async def _mark_failed(
    database: Any, workspace_id: str, run_id: str, error_code: str
) -> None:
    async with database.transaction(workspace_id) as session:
        run = await WorkspaceScrapeRepository(session, workspace_id).run(run_id)
        if run is not None and run.status in {"pending", "running"}:
            run.status = "failed"
            run.error_code = error_code
            run.completed_at = utc_now()


async def execute_user_scrape(
    database: Any,
    workspace_id: str,
    run_id: str,
    adapters: dict[str, SourceAdapter],
) -> None:
    """Fetch supported sources, persist new relevant jobs, and save evidence."""
    try:
        async with database.transaction(workspace_id) as session:
            scrape_repository = WorkspaceScrapeRepository(session, workspace_id)
            run = await scrape_repository.run(run_id)
            if run is None or run.status != "pending":
                return
            profile = await session.scalar(
                select(ProfileVersion).where(
                    ProfileVersion.workspace_id == workspace_id,
                    ProfileVersion.id == run.profile_version_id,
                )
            )
            if profile is None:
                raise RuntimeError("scrape profile version is no longer available")
            profile_policy = json.loads(profile.policy_json)
            run.status = "running"
            run.started_at = utc_now()
            _append_event(
                run,
                event_type="run",
                message="Scrape started with the saved profile.",
            )

        saved_job_ids: list[str] = []
        failed_sources = 0
        completed_sources = 0
        deadline = time.monotonic() + RUN_SECONDS
        for source_name, adapter in adapters.items():
            await _persist_source_result(
                database,
                workspace_id,
                run_id,
                source_name,
                status="running",
                fetched_jobs=0,
                saved_jobs=0,
                error_code=None,
                event_message="Connecting to public board.",
            )
            try:
                if time.monotonic() > deadline:
                    raise ScrapeSourceError("time_limit")
                fetched = await asyncio.to_thread(adapter, profile_policy)
                normalized = [
                    job
                    for job in fetched
                    if isinstance(job, dict)
                    and is_profile_relevant(profile_policy, job)
                ]
                canonical_urls = {
                    _canonical_url(job["url"])
                    for job in normalized
                    if isinstance(job.get("url"), str)
                    and urlsplit(job["url"]).scheme in {"http", "https"}
                    and urlsplit(job["url"]).hostname
                }
                async with database.transaction(workspace_id) as session:
                    records_repository = WorkspaceRecordsRepository(session, workspace_id)
                    existing = await records_repository.existing_job_urls(canonical_urls)
                    saved_for_source = 0
                    seen = set(existing)
                    for job in normalized:
                        raw_url = job.get("url")
                        if not isinstance(raw_url, str):
                            continue
                        parsed = urlsplit(raw_url)
                        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                            continue
                        canonical = _canonical_url(raw_url)
                        if canonical in seen:
                            continue
                        title = str(job.get("title") or "").strip()[:300]
                        company = str(job.get("company") or "").strip()[:200]
                        if not title or not company:
                            continue
                        facts = job.get("facts")
                        if not isinstance(facts, dict):
                            facts = {}
                        record = await records_repository.add_job(
                            title=title,
                            company=company,
                            url=canonical,
                            source=source_name[:32],  # the column's limit
                            description=(
                                str(job["description"])[:30000]
                                if isinstance(job.get("description"), str)
                                else None
                            ),
                            facts=facts,
                        )
                        saved_job_ids.append(record.id)
                        seen.add(canonical)
                        saved_for_source += 1
                source_status = "completed" if fetched else "empty"
                await _persist_source_result(
                    database,
                    workspace_id,
                    run_id,
                    source_name,
                    status=source_status,
                    fetched_jobs=len(fetched),
                    saved_jobs=saved_for_source,
                    error_code=None,
                    event_message=(
                        f"Found {len(fetched)} postings and saved {saved_for_source} new jobs."
                        if fetched
                        else "No matching postings found."
                    ),
                    event_level="warning" if not fetched else "info",
                )
                completed_sources += 1
            except Exception as exc:
                failed_sources += 1
                code = exc.code if isinstance(exc, ScrapeSourceError) else "source_error"
                logger.warning(
                    "User scrape source failed: %s (%s)",
                    source_name,
                    type(exc).__name__,
                )
                await _persist_source_result(
                    database,
                    workspace_id,
                    run_id,
                    source_name,
                    status="failed",
                    fetched_jobs=0,
                    saved_jobs=0,
                    error_code=code,
                    event_message="The public board could not complete this source.",
                    event_level="error",
                )

        async with database.transaction(workspace_id) as session:
            scrape_repository = WorkspaceScrapeRepository(session, workspace_id)
            run = await scrape_repository.run(run_id)
            if run is None:
                raise RuntimeError("scrape run is no longer available")
            if completed_sources == 0 and failed_sources:
                run.status = "failed"
                run.error_code = "all_sources_failed"
                _append_event(
                    run,
                    event_type="run",
                    level="error",
                    message="Scrape failed because no public board completed.",
                )
            else:
                if saved_job_ids:
                    records_repository = WorkspaceRecordsRepository(session, workspace_id)
                    jobs = await records_repository.jobs(saved_job_ids)
                    evaluation = EvaluationRun(
                        workspace_id=workspace_id,
                        profile_version_id=run.profile_version_id,
                        status="running",
                    )
                    session.add(evaluation)
                    await session.flush()
                    for job in jobs:
                        decision = evaluate_job(
                            profile_policy,
                            {
                                "title": job.title,
                                "company": job.company,
                                "description": job.description,
                                "facts": json.loads(job.facts_json),
                            },
                        )
                        await records_repository.add_match(
                            run_id=evaluation.id,
                            job_id=job.id,
                            profile_version_id=run.profile_version_id,
                            eligibility=decision["eligibility"],
                            eligibility_reasons=decision["eligibility_reasons"],
                            fit_score=decision["fit_score"],
                            fit_reasons=decision["fit_reasons"],
                        )
                    evaluation.status = "completed"
                    evaluation.evaluated_jobs = len(jobs)
                    evaluation.completed_at = utc_now()
                    run.evaluation_run_id = evaluation.id
                run.status = "partial" if failed_sources else "completed"
                _append_event(
                    run,
                    event_type="run",
                    level="warning" if failed_sources else "info",
                    message=(
                        f"Scrape finished with {run.saved_jobs} new jobs saved."
                        if not failed_sources
                        else f"Scrape finished with {run.saved_jobs} new jobs saved; some sources failed."
                    ),
                )
            run.completed_at = utc_now()
    except Exception as exc:
        logger.error(
            "User scrape run failed (%s): %s", run_id, type(exc).__name__
        )
        try:
            await _mark_failed(database, workspace_id, run_id, "scrape_run_failed")
        except Exception as persist_error:
            logger.critical(
                "Could not persist user scrape failure (%s): %s",
                run_id,
                type(persist_error).__name__,
            )
