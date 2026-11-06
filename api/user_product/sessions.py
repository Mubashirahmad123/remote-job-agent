"""Safe session inventory and revocation for one authenticated account."""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_product.models import UserSession


class WorkspaceSessionRepository:
    def __init__(self, session: AsyncSession, *, account_id: str, workspace_id: str) -> None:
        self._session = session
        self._account_id = account_id
        self._workspace_id = workspace_id

    async def list(self) -> list[UserSession]:
        result = await self._session.scalars(
            select(UserSession)
            .where(UserSession.account_id == self._account_id, UserSession.workspace_id == self._workspace_id)
            .order_by(UserSession.last_seen_at.desc())
        )
        return list(result)

    async def revoke(self, session_id: str) -> bool:
        result = await self._session.execute(
            delete(UserSession).where(
                UserSession.id == session_id,
                UserSession.account_id == self._account_id,
                UserSession.workspace_id == self._workspace_id,
            )
        )
        return bool(result.rowcount)
