"""Opaque-session account lifecycle for the isolated user product.

Browser access and email links contain random tokens; PostgreSQL stores only
their SHA-256 digests.  These functions are intentionally transport-neutral so
OCI Email Delivery can send raw verification/reset links without persisting or
logging them.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, TypeVar

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_product.models import Account, AccountToken, UserSession, Workspace, utc_now

T = TypeVar("T")
VERIFY_EMAIL = "verify_email"
RESET_PASSWORD = "reset_password"
STOP_MATCH_DIGEST = "stop_match_digest"
_TOKEN_PURPOSES = frozenset({VERIFY_EMAIL, RESET_PASSWORD, STOP_MATCH_DIGEST})
_hasher = PasswordHasher(type=Type.ID)
_DECOY_PASSWORD_HASH = _hasher.hash("not-a-user-product-password")


class InvalidAccountToken(ValueError):
    """A token is unknown, expired, reused, or for the wrong lifecycle action."""


# Argon2 is slow and uses 64 MB a call. Two at a time keep the API responsive
# without letting a burst of sign-ins use up the server's memory.
_hash_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="user-password")


async def off_loop(function: Callable[..., T], *args: Any) -> T:
    """Run ``hash_password`` or ``password_matches`` without blocking other requests."""
    return await asyncio.get_running_loop().run_in_executor(_hash_workers, function, *args)


def hash_password(password: str) -> str:
    """Hash a validated password with Argon2id."""
    return _hasher.hash(password)


def password_matches(password_hash: str, password: str) -> bool:
    """Verify exactly once; malformed historic data fails closed."""
    try:
        return _hasher.verify(password_hash, password)
    except (InvalidHashError, VerificationError, VerifyMismatchError):
        return False


async def find_account_workspace(
    session: AsyncSession, *, email: str
) -> tuple[Account, Workspace] | None:
    """Find an account ownership root without ever accepting a workspace id."""
    row = await session.execute(
        select(Account, Workspace)
        .join(Workspace, Workspace.account_id == Account.id)
        .where(Account.email == email.strip().lower())
    )
    return row.first()


async def authenticate_account(
    session: AsyncSession, *, email: str, password: str
) -> tuple[Account, Workspace] | None:
    """Authenticate without making account existence observable by Argon2 timing."""
    found = await find_account_workspace(session, email=email)
    if found is None:
        await off_loop(password_matches, _DECOY_PASSWORD_HASH, password)
        return None
    account, workspace = found
    matches = await off_loop(password_matches, account.password_hash, password)
    return (account, workspace) if matches else None


@dataclass(frozen=True)
class SessionIdentity:
    account_id: str
    workspace_id: str
    email: str
    is_email_verified: bool
    expires_at: datetime
    session_id: str


def token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _new_raw_token() -> str:
    return secrets.token_urlsafe(32)


def _expires(hours: int) -> datetime:
    return utc_now() + timedelta(hours=hours)


async def issue_account_token(
    session: AsyncSession, *, account_id: str, workspace_id: str, purpose: str, ttl_hours: int
) -> str:
    """Issue a single-use raw token to the caller responsible for delivery."""
    if purpose not in _TOKEN_PURPOSES:
        raise ValueError("Unsupported account-token purpose")
    raw = _new_raw_token()
    session.add(
        AccountToken(
            account_id=account_id,
            workspace_id=workspace_id,
            purpose=purpose,
            token_hash=token_hash(raw),
            expires_at=_expires(ttl_hours),
        )
    )
    await session.flush()
    return raw


async def consume_account_token(
    session: AsyncSession, *, raw_token: str, purpose: str
) -> Account:
    """Atomically consume a still-valid single-use account token."""
    if purpose not in _TOKEN_PURPOSES:
        raise InvalidAccountToken("Invalid account token")
    now = utc_now()
    record = await session.scalar(
        select(AccountToken).where(
            AccountToken.token_hash == token_hash(raw_token),
            AccountToken.purpose == purpose,
            AccountToken.used_at.is_(None),
            AccountToken.expires_at > now,
        )
    )
    if record is None:
        raise InvalidAccountToken("Invalid account token")
    claimed = await session.execute(
        update(AccountToken)
        .where(AccountToken.id == record.id, AccountToken.used_at.is_(None))
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount == 0:  # another request used it since the read above
        raise InvalidAccountToken("Invalid account token")
    account = await session.get(Account, record.account_id)
    if account is None:
        raise InvalidAccountToken("Invalid account token")
    await session.flush()
    return account


async def verify_email(session: AsyncSession, *, raw_token: str) -> Account:
    account = await consume_account_token(session, raw_token=raw_token, purpose=VERIFY_EMAIL)
    account.is_email_verified = True
    await session.flush()
    return account


async def reset_password(session: AsyncSession, *, raw_token: str, new_password: str) -> Account:
    """Consume a reset capability, rotate the password, and kill old sessions."""
    account = await consume_account_token(session, raw_token=raw_token, purpose=RESET_PASSWORD)
    account.password_hash = await off_loop(hash_password, new_password)
    await revoke_account_sessions(session, account_id=account.id)
    await session.flush()
    return account


async def password_unchanged(session: AsyncSession, account: Account) -> bool:
    """Lock the account and confirm the password that was checked is still the current one.

    Checking takes time. A reset that finishes meanwhile ends every session, and must
    not be followed by a new session for the old password.
    """
    current = await session.scalar(
        select(Account.password_hash).where(Account.id == account.id).with_for_update(read=True)
    )
    return current == account.password_hash


async def issue_session(
    session: AsyncSession, *, account: Account, workspace: Workspace, ttl_hours: int = 168
) -> tuple[str, SessionIdentity]:
    """Mint a browser session after authentication; raw value is never stored."""
    raw = _new_raw_token()
    expires_at = _expires(ttl_hours)
    record = UserSession(
        token_hash=token_hash(raw),
        account_id=account.id,
        workspace_id=workspace.id,
        expires_at=expires_at,
    )
    session.add(record)
    await session.flush()
    return raw, SessionIdentity(
        account_id=account.id,
        workspace_id=workspace.id,
        email=account.email,
        is_email_verified=account.is_email_verified,
        expires_at=expires_at,
        session_id=record.id,
    )


async def resolve_session(session: AsyncSession, *, raw_token: str) -> SessionIdentity | None:
    """Resolve a current session identity, failing closed for every invalid state."""
    now = utc_now()
    row = await session.execute(
        select(UserSession, Account)
        .join(Account, Account.id == UserSession.account_id)
        .where(UserSession.token_hash == token_hash(raw_token), UserSession.expires_at > now)
    )
    found = row.first()
    if found is None:
        return None
    active, account = found
    seen = await session.execute(
        update(UserSession).where(UserSession.id == active.id).values(last_seen_at=now)
        .execution_options(synchronize_session=False)
    )
    if seen.rowcount == 0:  # ended or deleted by another request meanwhile
        return None
    return SessionIdentity(
        account_id=account.id,
        workspace_id=active.workspace_id,
        email=account.email,
        is_email_verified=account.is_email_verified,
        expires_at=active.expires_at,
        session_id=active.id,
    )


async def revoke_account_sessions(session: AsyncSession, *, account_id: str) -> int:
    result = await session.execute(
        UserSession.__table__.delete().where(UserSession.account_id == account_id)
    )
    return int(result.rowcount or 0)
