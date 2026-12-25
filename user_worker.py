"""Background worker for the user product: emails, Auto-Apply, job checks and daily scrapes.

    python user_worker.py          # keep running
    python user_worker.py --once   # one pass, then exit

All state is in PostgreSQL, so the worker can be stopped and restarted at any
time. Each workspace is handled inside its own RLS context, and one workspace's
failure does not stop the others.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import timedelta

from dotenv import load_dotenv
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from api.routers.user_auto_apply import server_enabled
from api.user_product import cv_files, job_checks
from api.user_product.apply_service import automation, prepare_review, queue_matches, run_next_attempt
from api.user_product.database import UserDatabase
from api.user_product.email_outbox import deliver_lifecycle_email_outbox
from api.user_product.match_digest import deliver_match_digest
from api.user_product.models import Workspace, WorkspaceScrapeRun, utc_now
from api.user_product.scrape_service import (
    create_scrape_run, execute_user_scrape, fail_stale_runs, latest_profile, workspace_adapters,
)
from api.user_product.scraper_adapters import PUBLIC_BOARD_ADAPTERS

POLL_SECONDS = 20


async def _daily_scrape(database: UserDatabase, workspace_id: str, adapters: dict) -> None:
    async with database.transaction(workspace_id) as session:
        await fail_stale_runs(session, workspace_id)
        if not (await automation(session, workspace_id)).daily_scrape_enabled:
            return
        recent = await session.scalar(
            select(WorkspaceScrapeRun.id).where(
                WorkspaceScrapeRun.workspace_id == workspace_id,
                WorkspaceScrapeRun.created_at > utc_now() - timedelta(hours=24),
            ).limit(1)
        )
        profile = await latest_profile(session, workspace_id)
        if recent is not None or profile is None:
            return
        sources = await workspace_adapters(session, workspace_id, adapters)
        run_id = (await create_scrape_run(session, workspace_id, profile.id, sources)).id
    await execute_user_scrape(database, workspace_id, run_id, sources)


async def finish_deletions(database: UserDatabase) -> None:
    """Settle CV folders left by a deletion that was stopped half way."""
    for workspace_id, folder in cv_files.interrupted_deletions():
        async with database.transaction() as session:
            kept = await session.get(Workspace, workspace_id) is not None
        await asyncio.to_thread(cv_files.restore if kept else cv_files.purge, folder)


async def run_once(database: UserDatabase, *, sender=None, custody=None,
                   adapters: dict | None = None, **submit) -> None:
    """Give every workspace one bounded turn."""
    try:
        await finish_deletions(database)
    except OSError as exc:
        print(f"[user-worker] CV folder clean-up failed: {type(exc).__name__}", flush=True)
    async with database.transaction() as session:
        workspaces = list(await session.scalars(select(Workspace.id).order_by(Workspace.created_at)))

    async def email(workspace_id: str) -> None:
        if sender is not None:
            await deliver_lifecycle_email_outbox(
                database, sender, workspace_id=workspace_id, max_messages=3
            )
            await deliver_match_digest(database, sender, workspace_id=workspace_id)

    async def apply(workspace_id: str) -> None:
        if not server_enabled():
            return
        async with database.transaction(workspace_id) as session:
            await queue_matches(session, workspace_id)
        outcome = await run_next_attempt(database, custody, workspace_id, **submit)
        if outcome:
            print(f"[user-worker] application attempt: {outcome}", flush=True)
        await prepare_review(database, custody, workspace_id)

    checks = job_checks.Turn()

    async def check(workspace_id: str) -> None:
        await job_checks.recheck_jobs(database, workspace_id, checks)

    async def scrape(workspace_id: str) -> None:
        await _daily_scrape(
            database, workspace_id, PUBLIC_BOARD_ADAPTERS if adapters is None else adapters
        )

    # Quick work for everyone first, so one slow search delays no one's email.
    for step in (email, apply, check, scrape):
        for workspace_id in workspaces:
            try:
                await step(workspace_id)
            except IntegrityError:
                continue  # another process started the same work first
            except Exception as exc:
                print(f"[user-worker] {step.__name__} failed: {type(exc).__name__}", flush=True)


async def main(once: bool) -> None:
    from api.user_product.setup import email_sender, secret_custody

    database = UserDatabase()
    sender, custody = email_sender(), secret_custody()
    print(
        f"[user-worker] started (email={'on' if sender else 'off'}, keys={'on' if custody else 'off'}, "
        f"auto-apply={'on' if server_enabled() else 'off'})", flush=True,
    )
    try:
        while True:
            try:
                await run_once(database, sender=sender, custody=custody)
            except Exception as exc:
                if once:
                    raise
                # A short database outage must not stop the worker for good.
                print(f"[user-worker] turn failed, will retry: {type(exc).__name__}", flush=True)
            if once:
                return
            await asyncio.sleep(POLL_SECONDS)
    finally:
        await database.dispose()


if __name__ == "__main__":
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true")
    try:
        asyncio.run(main(parser.parse_args().once))
    except KeyboardInterrupt:
        pass
