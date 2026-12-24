"""Workspace-scoped metadata for write-only provider credentials."""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_product.models import WorkspaceIntegration, utc_now


class WorkspaceIntegrationRepository:
    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self._session = session
        self._workspace_id = workspace_id

    async def list(self) -> list[WorkspaceIntegration]:
        result = await self._session.scalars(
            select(WorkspaceIntegration)
            .where(WorkspaceIntegration.workspace_id == self._workspace_id)
            .order_by(WorkspaceIntegration.provider)
        )
        return list(result)

    async def get(self, provider: str) -> WorkspaceIntegration | None:
        return await self._session.scalar(
            select(WorkspaceIntegration).where(
                WorkspaceIntegration.workspace_id == self._workspace_id,
                WorkspaceIntegration.provider == provider,
            )
        )

    async def remove(self, provider: str) -> bool:
        result = await self._session.execute(
            delete(WorkspaceIntegration).where(
                WorkspaceIntegration.workspace_id == self._workspace_id,
                WorkspaceIntegration.provider == provider,
            )
        )
        return result.rowcount > 0

    async def upsert(self, *, provider: str, vault_secret_ref: str) -> WorkspaceIntegration:
        record = await self._session.scalar(
            select(WorkspaceIntegration).where(
                WorkspaceIntegration.workspace_id == self._workspace_id,
                WorkspaceIntegration.provider == provider,
            )
        )
        if record is None:
            record = WorkspaceIntegration(
                workspace_id=self._workspace_id, provider=provider, vault_secret_ref=vault_secret_ref
            )
            self._session.add(record)
        else:
            record.vault_secret_ref = vault_secret_ref
            record.updated_at = utc_now()
            record.validated_at = None
        await self._session.flush()
        return record
