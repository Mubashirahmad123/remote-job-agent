"""Transactional lifecycle-email queue and at-least-once dispatcher."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import or_, select, update

from api.user_product.auth import RESET_PASSWORD, VERIFY_EMAIL, issue_account_token
from api.user_product.database import UserDatabase, set_workspace
from api.user_product.email import LifecycleEmailSender
from api.user_product.models import (
    Account,
    AccountToken,
    LifecycleEmailOutbox,
    Workspace,
    utc_now,
)

logger = logging.getLogger(__name__)
_SUPPORTED_PURPOSES = frozenset({VERIFY_EMAIL, RESET_PASSWORD})
_LEASE = timedelta(minutes=5)
_SEND_TIMEOUT_SECONDS = 30
_MAX_ATTEMPTS = 8


class LifecycleEmailDeliveryError(RuntimeError):
    """Raised by scheduled workers when a batch contains delivery failures."""


async def enqueue_lifecycle_email(
    session,
    *,
    account_id: str,
    workspace_id: str,
    purpose: str,
) -> LifecycleEmailOutbox:
    """Enqueue notification metadata in the account transaction, never a token."""
    if purpose not in _SUPPORTED_PURPOSES:
        raise ValueError("Unsupported lifecycle email purpose")
    # Sign-up and password reset have no session yet, so nothing has set this.
    await set_workspace(session, workspace_id)
    item = LifecycleEmailOutbox(
        account_id=account_id,
        workspace_id=workspace_id,
        purpose=purpose,
    )
    session.add(item)
    await session.flush()
    return item


async def _claim_one(database: UserDatabase, workspace_id: str):
    async with database.transaction(workspace_id) as session:
        now = utc_now()
        item = await session.scalar(
            select(LifecycleEmailOutbox)
            .where(
                LifecycleEmailOutbox.workspace_id == workspace_id,
                LifecycleEmailOutbox.available_at <= now,
                or_(
                    LifecycleEmailOutbox.status == "pending",
                    (
                        (LifecycleEmailOutbox.status == "processing")
                        & (LifecycleEmailOutbox.lease_expires_at <= now)
                    ),
                ),
            )
            .order_by(LifecycleEmailOutbox.created_at, LifecycleEmailOutbox.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if item is None:
            return None

        account = await session.get(Account, item.account_id)
        workspace = await session.get(Workspace, item.workspace_id)
        if account is None or workspace is None or workspace.account_id != account.id:
            item.status = "failed"
            item.last_error_code = "invalid_account_workspace"
            item.lease_expires_at = None
            item.updated_at = now
            return None
        if item.purpose not in _SUPPORTED_PURPOSES:
            item.status = "failed"
            item.last_error_code = "unsupported_purpose"
            item.lease_expires_at = None
            item.updated_at = now
            return None

        item.status = "processing"
        item.attempts += 1
        attempt = item.attempts
        item.lease_expires_at = now + _LEASE
        item.updated_at = now

        # A retry supersedes any token issued by a delivery attempt that may
        # have sent successfully just before its worker lost the lease.
        await session.execute(
            update(AccountToken)
            .where(
                AccountToken.account_id == account.id,
                AccountToken.purpose == item.purpose,
                AccountToken.used_at.is_(None),
            )
            .values(used_at=now)
        )
        raw_token = await issue_account_token(
            session,
            account_id=account.id,
            workspace_id=workspace.id,
            purpose=item.purpose,
            ttl_hours=24 if item.purpose == VERIFY_EMAIL else 1,
        )
        return item.id, attempt, account.email, item.purpose, raw_token


async def _finish_attempt(
    database: UserDatabase,
    *,
    workspace_id: str,
    item_id: str,
    attempt: int,
    error_code: str | None,
) -> None:
    now = utc_now()
    values = {
        "status": "sent" if error_code is None else ("failed" if attempt >= _MAX_ATTEMPTS else "pending"),
        "lease_expires_at": None,
        "updated_at": now,
        "last_error_code": error_code,
        "delivered_at": now if error_code is None else None,
    }
    if error_code is not None and attempt < _MAX_ATTEMPTS:
        values["available_at"] = now + timedelta(seconds=min(60 * (2 ** (attempt - 1)), 6 * 60 * 60))

    async with database.transaction(workspace_id) as session:
        await session.execute(
            update(LifecycleEmailOutbox)
            .where(
                LifecycleEmailOutbox.id == item_id,
                LifecycleEmailOutbox.workspace_id == workspace_id,
                LifecycleEmailOutbox.status == "processing",
                LifecycleEmailOutbox.attempts == attempt,
            )
            .values(**values)
        )


async def deliver_lifecycle_email_outbox(
    database: UserDatabase,
    sender: LifecycleEmailSender,
    *,
    workspace_id: str,
    max_messages: int = 1,
    raise_on_error: bool = False,
) -> int:
    """Attempt a bounded batch for one workspace; delivery is at-least-once."""
    delivered = 0
    had_failure = False
    for _ in range(max_messages):
        claimed = await _claim_one(database, workspace_id)
        if claimed is None:
            break
        item_id, attempt, email, purpose, raw_token = claimed
        try:
            send = (
                sender.send_verification
                if purpose == VERIFY_EMAIL
                else sender.send_password_reset
            )
            await asyncio.wait_for(
                send(email=email, raw_token=raw_token),
                timeout=_SEND_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            had_failure = True
            error_code = type(exc).__name__[:64]
            logger.warning(
                "Lifecycle email delivery failed for outbox item %s (attempt %s, %s)",
                item_id,
                attempt,
                error_code,
            )
            await _finish_attempt(
                database,
                workspace_id=workspace_id,
                item_id=item_id,
                attempt=attempt,
                error_code=error_code,
            )
        else:
            await _finish_attempt(
                database,
                workspace_id=workspace_id,
                item_id=item_id,
                attempt=attempt,
                error_code=None,
            )
            delivered += 1
    if had_failure and raise_on_error:
        raise LifecycleEmailDeliveryError(
            "One or more lifecycle emails failed; inspect outbox state before retrying"
        )
    return delivered


async def deliver_workspace_lifecycle_emails(
    database: UserDatabase,
    sender: LifecycleEmailSender,
    *,
    workspace_id: str,
) -> int:
    """Deliver one queued message after an API request commits its transaction."""
    return await deliver_lifecycle_email_outbox(
        database, sender, workspace_id=workspace_id, max_messages=1
    )
