"""Workspace-scoped profile version repository.

The repository is bound once to the workspace resolved from authentication.
Its public operations deliberately do not accept a workspace identifier, making
the safe path the easy path even before PostgreSQL RLS supplies defense in
depth.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_product.models import ProfileVersion, Workspace


class WorkspaceProfileRepository:
    """Profile persistence interface for one authenticated workspace."""

    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self._session = session
        self._workspace_id = workspace_id

    async def create_version(self, policy: dict[str, Any]) -> ProfileVersion:
        """Append an immutable profile version in this workspace only."""
        # Serialize version-number allocation across concurrent saves.
        await self._session.scalar(
            select(Workspace.id)
            .where(Workspace.id == self._workspace_id)
            .with_for_update()
        )
        current = await self._session.scalar(
            select(func.max(ProfileVersion.version)).where(
                ProfileVersion.workspace_id == self._workspace_id
            )
        )
        record = ProfileVersion(
            workspace_id=self._workspace_id,
            version=(int(current) if current is not None else 0) + 1,
            policy_json=json.dumps(policy, sort_keys=True, separators=(",", ":")),
        )
        self._session.add(record)
        await self._session.flush()
        return record

    async def latest(self) -> ProfileVersion | None:
        """Return only this workspace's latest immutable profile."""
        return await self._session.scalar(
            select(ProfileVersion)
            .where(ProfileVersion.workspace_id == self._workspace_id)
            .order_by(ProfileVersion.version.desc())
            .limit(1)
        )

    async def get_version(self, version: int) -> ProfileVersion | None:
        return await self._session.scalar(
            select(ProfileVersion).where(
                ProfileVersion.workspace_id == self._workspace_id,
                ProfileVersion.version == version,
            )
        )

    async def history(self, limit: int = 100) -> list[ProfileVersion]:
        return list(
            await self._session.scalars(
                select(ProfileVersion)
                .where(ProfileVersion.workspace_id == self._workspace_id)
                .order_by(ProfileVersion.version.desc())
                .limit(limit)
            )
        )
