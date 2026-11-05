"""Workspace-bound persistence for stored job, run, match, and material data."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_product.models import (
    EvaluationRun,
    JobObservation,
    MatchEvidence,
    MaterialRecord,
)


class WorkspaceRecordsRepository:
    """Data access bound to an identity-resolved workspace.

    Workspace identity is fixed at construction and never supplied to an
    individual query method. PostgreSQL RLS remains a second enforcement layer.
    """

    def __init__(self, session: AsyncSession, workspace_id: str) -> None:
        self._session = session
        self._workspace_id = workspace_id

    async def add_job(self, *, title: str, company: str, url: str | None,
                      description: str | None, facts: dict[str, Any]) -> JobObservation:
        job = JobObservation(
            workspace_id=self._workspace_id,
            title=title.strip(),
            company=company.strip(),
            url=url,
            description=description,
            facts_json=json.dumps(facts, sort_keys=True, separators=(",", ":")),
        )
        self._session.add(job)
        await self._session.flush()
        return job

    async def jobs(self, job_ids: list[str] | None = None) -> list[JobObservation]:
        statement = select(JobObservation).where(
            JobObservation.workspace_id == self._workspace_id
        )
        if job_ids is not None:
            statement = statement.where(JobObservation.id.in_(job_ids))
        return list(
            await self._session.scalars(
                statement.order_by(JobObservation.observed_at.desc())
            )
        )

    async def create_run(self, *, profile_version_id: str) -> EvaluationRun:
        run = EvaluationRun(
            workspace_id=self._workspace_id,
            profile_version_id=profile_version_id,
            status="running",
        )
        self._session.add(run)
        await self._session.flush()
        return run

    async def run(self, run_id: str) -> EvaluationRun | None:
        return await self._session.scalar(
            select(EvaluationRun).where(
                EvaluationRun.workspace_id == self._workspace_id,
                EvaluationRun.id == run_id,
            )
        )

    async def runs(self, limit: int = 50) -> list[EvaluationRun]:
        return list(
            await self._session.scalars(
                select(EvaluationRun)
                .where(EvaluationRun.workspace_id == self._workspace_id)
                .order_by(EvaluationRun.created_at.desc())
                .limit(limit)
            )
        )

    async def add_match(
        self, *, run_id: str, job_id: str, profile_version_id: str,
        eligibility: str, eligibility_reasons: list[str], fit_score: int,
        fit_reasons: list[str],
    ) -> MatchEvidence:
        record = MatchEvidence(
            workspace_id=self._workspace_id,
            run_id=run_id,
            job_id=job_id,
            profile_version_id=profile_version_id,
            eligibility=eligibility,
            eligibility_reasons_json=json.dumps(eligibility_reasons),
            fit_score=fit_score,
            fit_reasons_json=json.dumps(fit_reasons),
        )
        self._session.add(record)
        await self._session.flush()
        return record

    async def matches(self, run_id: str) -> list[MatchEvidence]:
        return list(
            await self._session.scalars(
                select(MatchEvidence)
                .where(
                    MatchEvidence.workspace_id == self._workspace_id,
                    MatchEvidence.run_id == run_id,
                )
                .order_by(MatchEvidence.created_at, MatchEvidence.id)
            )
        )

    async def match(self, match_id: str) -> MatchEvidence | None:
        return await self._session.scalar(
            select(MatchEvidence).where(
                MatchEvidence.workspace_id == self._workspace_id,
                MatchEvidence.id == match_id,
            )
        )

    async def add_material(
        self, *, kind: str, title: str, content: str, match_id: str | None = None
    ) -> MaterialRecord:
        record = MaterialRecord(
            workspace_id=self._workspace_id,
            kind=kind,
            title=title.strip(),
            content=content,
            match_id=match_id,
        )
        self._session.add(record)
        await self._session.flush()
        return record

    async def materials(self, limit: int = 100) -> list[MaterialRecord]:
        return list(
            await self._session.scalars(
                select(MaterialRecord)
                .where(MaterialRecord.workspace_id == self._workspace_id)
                .order_by(MaterialRecord.created_at.desc())
                .limit(limit)
            )
        )

    async def material(self, material_id: str) -> MaterialRecord | None:
        return await self._session.scalar(
            select(MaterialRecord).where(
                MaterialRecord.workspace_id == self._workspace_id,
                MaterialRecord.id == material_id,
            )
        )
