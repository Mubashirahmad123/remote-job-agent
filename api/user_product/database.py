"""Async database seam for the isolated user product.

Production requires ``USER_DATABASE_URL=postgresql+asyncpg://...``.  SQLite is
accepted only when an explicit test URL is supplied to :class:`UserDatabase`;
there is no environment fallback to the personal-agent SQLite databases.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine


class UserProductConfigurationError(RuntimeError):
    """Raised before a user-product request can use an unsafe data store."""


def production_database_url() -> str:
    """Return the configured PostgreSQL URL or fail closed.

    The distinct variable makes it impossible for this product to accidentally
    inherit ``AUTH_DB_PATH`` or ``APPLY_STATE_DB_PATH`` from the personal app.
    """
    url = (os.getenv("USER_DATABASE_URL") or "").strip()
    if not url:
        raise UserProductConfigurationError("USER_DATABASE_URL must be configured")
    if not url.startswith("postgresql+asyncpg://"):
        raise UserProductConfigurationError(
            "USER_DATABASE_URL must use postgresql+asyncpg; SQLite is not a user-product fallback"
        )
    return url


class UserDatabase:
    """Owns an async engine and transaction-local workspace context."""

    def __init__(self, url: str | None = None) -> None:
        resolved = url if url is not None else production_database_url()
        self.engine: AsyncEngine = create_async_engine(resolved, pool_pre_ping=True)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.is_postgres = resolved.startswith("postgresql")

    async def dispose(self) -> None:
        await self.engine.dispose()

    @asynccontextmanager
    async def transaction(self, workspace_id: str | None = None) -> AsyncIterator[AsyncSession]:
        """Yield one transaction with workspace identity scoped to that transaction.

        PostgreSQL RLS policies read ``app.workspace_id``.  ``SET LOCAL`` via
        ``set_config(..., true)`` cannot survive the commit/rollback, preventing
        a pooled connection from inheriting a prior request's tenant identity.
        """
        async with self.sessions() as session:
            async with session.begin():
                if workspace_id is not None and self.is_postgres:
                    await session.execute(
                        text("SELECT set_config('app.workspace_id', :workspace_id, true)"),
                        {"workspace_id": workspace_id},
                    )
                yield session
