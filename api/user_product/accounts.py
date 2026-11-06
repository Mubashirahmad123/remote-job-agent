"""Account/workspace creation for the isolated user product."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from api.user_product.models import Account, Workspace


async def create_account_workspace(
    session: AsyncSession, *, email: str, password_hash: str
) -> tuple[Account, Workspace]:
    """Create the v1 one-account/one-workspace ownership root atomically."""
    account = Account(email=email.strip().lower(), password_hash=password_hash)
    session.add(account)
    await session.flush()
    workspace = Workspace(account_id=account.id)
    session.add(workspace)
    await session.flush()
    return account, workspace
