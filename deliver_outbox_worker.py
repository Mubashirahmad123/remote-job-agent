"""Deliver a bounded batch of lifecycle email for one workspace.

Run this command from a scheduler for each workspace with pending mail:
    python deliver_outbox_worker.py --workspace <workspace-uuid> --max-messages 5

The worker uses the application PostgreSQL role and transaction-local RLS
context. It intentionally does not scan or bypass row-level security across
workspaces.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import UUID

from dotenv import load_dotenv

from api.user_product.database import (
    UserDatabase,
    UserProductConfigurationError,
    production_database_url,
)
from api.user_product.email import UserProductEmailUnavailable
from api.user_product.email_outbox import (
    LifecycleEmailDeliveryError,
    deliver_lifecycle_email_outbox,
)
from api.user_product.oci_email import create_oci_email_sender


def _batch_size(value: str) -> int:
    try:
        size = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer from 1 to 100") from exc
    if not 1 <= size <= 100:
        raise argparse.ArgumentTypeError("must be an integer from 1 to 100")
    return size


def _workspace_id(value: str) -> str:
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a workspace UUID") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Deliver queued user lifecycle emails")
    parser.add_argument(
        "--workspace",
        required=True,
        type=_workspace_id,
        help="Workspace UUID to process; each invocation is restricted to one workspace",
    )
    parser.add_argument(
        "--max-messages",
        type=_batch_size,
        default=5,
        help="Maximum messages to attempt (1-100; default: 5)",
    )
    return parser


async def deliver_workspace_batch(
    *,
    database: UserDatabase,
    sender,
    workspace_id: str,
    max_messages: int,
) -> int:
    """Deliver queued items for one workspace through the regular outbox service."""
    return await deliver_lifecycle_email_outbox(
        database,
        sender,
        workspace_id=workspace_id,
        max_messages=max_messages,
        raise_on_error=True,
    )


async def _run(workspace_id: str, max_messages: int) -> int:
    database = UserDatabase(production_database_url())
    try:
        sender = create_oci_email_sender()
        return await deliver_workspace_batch(
            database=database,
            sender=sender,
            workspace_id=workspace_id,
            max_messages=max_messages,
        )
    finally:
        await database.dispose()


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    try:
        delivered = asyncio.run(_run(args.workspace, args.max_messages))
    except (
        LifecycleEmailDeliveryError,
        UserProductConfigurationError,
        UserProductEmailUnavailable,
    ) as exc:
        print(f"[outbox worker] {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(
            f"[outbox worker] Delivery run failed ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 1
    print(f"[outbox worker] Delivered {delivered} message(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
