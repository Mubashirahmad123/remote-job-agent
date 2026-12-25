"""SQLAlchemy models for the first user-product persistence slice."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def uuid_text() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class Account(Base):
    """A login identity; it owns exactly one v1 workspace."""

    __tablename__ = "user_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Workspace(Base):
    """The immutable tenant owner for all user-owned operational state."""

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class UserSession(Base):
    """Opaque browser-session record; only the SHA-256 token hash is retained."""

    __tablename__ = "user_sessions"
    __table_args__ = (Index("ix_user_sessions_account_expires", "account_id", "expires_at"),)

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True, default=uuid_text)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class AccountToken(Base):
    """Verification, password-reset or stop-emails token, stored only hashed.

    The first two work once; a stop link may be used again until it expires.
    """

    __tablename__ = "account_tokens"
    __table_args__ = (
        Index("ix_account_tokens_account_purpose", "account_id", "purpose", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class LifecycleEmailOutbox(Base):
    """Durable lifecycle-email work item; it never stores a raw token."""

    __tablename__ = "lifecycle_email_outbox"
    __table_args__ = (
        Index("ix_lifecycle_email_outbox_ready", "workspace_id", "status", "available_at"),
        CheckConstraint(
            "purpose IN ('verify_email', 'reset_password')",
            name="ck_lifecycle_email_outbox_purpose",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'sent', 'failed')",
            name="ck_lifecycle_email_outbox_status",
        ),
        CheckConstraint("attempts >= 0", name="ck_lifecycle_email_outbox_attempts"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False
    )
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ProfileVersion(Base):
    """Immutable user-confirmed matching policy snapshot."""

    __tablename__ = "profile_versions"
    __table_args__ = (
        UniqueConstraint("workspace_id", "version", name="uq_profile_versions_workspace_version"),
        UniqueConstraint("workspace_id", "id", name="uq_profile_versions_workspace_id"),
        Index("ix_profile_versions_workspace_created", "workspace_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(nullable=False)
    policy_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class WorkspaceIntegration(Base):
    """Write-only secret integration metadata.

    ``vault_secret_ref`` is a Vault reference or an ``enc:v1:`` ciphertext from
    :mod:`api.user_product.local_custody`, never a readable key.
    """

    __tablename__ = "workspace_integrations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "provider", name="uq_workspace_integrations_provider"),
        Index("ix_workspace_integrations_workspace", "workspace_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    vault_secret_ref: Mapped[str] = mapped_column(Text, nullable=False)
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class JobObservation(Base):
    """A user-owned, immutable observation of a job posting."""

    __tablename__ = "job_observations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_job_observations_workspace_id"),
        Index("ix_job_observations_workspace_observed", "workspace_id", "observed_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    company: Mapped[str] = mapped_column(String(200), nullable=False)
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    facts_json: Mapped[str] = mapped_column(Text, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class EvaluationRun(Base):
    """Truthful, persisted lifecycle for one synchronous evaluation request."""

    __tablename__ = "evaluation_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'completed', 'failed')",
            name="ck_evaluation_runs_status",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_evaluation_runs_workspace_id"),
        ForeignKeyConstraint(
            ["workspace_id", "profile_version_id"],
            ["profile_versions.workspace_id", "profile_versions.id"],
            ondelete="RESTRICT",
            name="fk_evaluation_runs_profile_workspace",
        ),
        Index("ix_evaluation_runs_workspace_created", "workspace_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    profile_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    evaluated_jobs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkspaceScrapeRun(Base):
    """Workspace-owned lifecycle and source diagnostics for one manual scrape."""

    __tablename__ = "workspace_scrape_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'partial', 'failed')",
            name="ck_workspace_scrape_runs_status",
        ),
        CheckConstraint("fetched_jobs >= 0", name="ck_workspace_scrape_runs_fetched"),
        CheckConstraint("saved_jobs >= 0", name="ck_workspace_scrape_runs_saved"),
        UniqueConstraint("workspace_id", "id", name="uq_workspace_scrape_runs_workspace_id"),
        ForeignKeyConstraint(
            ["workspace_id", "profile_version_id"],
            ["profile_versions.workspace_id", "profile_versions.id"],
            ondelete="RESTRICT",
            name="fk_workspace_scrape_runs_profile_workspace",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "evaluation_run_id"],
            ["evaluation_runs.workspace_id", "evaluation_runs.id"],
            ondelete="RESTRICT",
            name="fk_workspace_scrape_runs_evaluation_workspace",
        ),
        Index("ix_workspace_scrape_runs_workspace_created", "workspace_id", "created_at"),
        Index(
            "uq_workspace_scrape_runs_active",
            "workspace_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running')"),
            sqlite_where=text("status IN ('pending', 'running')"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    profile_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    evaluation_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    source_results_json: Mapped[str] = mapped_column(Text, nullable=False)
    events_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    fetched_jobs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    saved_jobs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MatchEvidence(Base):
    """Immutable evaluation output with explicit profile/job provenance."""

    __tablename__ = "match_evidence"
    __table_args__ = (
        CheckConstraint(
            "eligibility IN ('pass', 'fail', 'unknown')",
            name="ck_match_evidence_eligibility",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_match_evidence_workspace_id"),
        UniqueConstraint("workspace_id", "run_id", "job_id", name="uq_match_evidence_run_job"),
        ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["evaluation_runs.workspace_id", "evaluation_runs.id"],
            ondelete="CASCADE",
            name="fk_match_evidence_run_workspace",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["job_observations.workspace_id", "job_observations.id"],
            ondelete="RESTRICT",
            name="fk_match_evidence_job_workspace",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "profile_version_id"],
            ["profile_versions.workspace_id", "profile_versions.id"],
            ondelete="RESTRICT",
            name="fk_match_evidence_profile_workspace",
        ),
        Index("ix_match_evidence_workspace_created", "workspace_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    profile_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    eligibility: Mapped[str] = mapped_column(String(12), nullable=False)
    eligibility_reasons_json: Mapped[str] = mapped_column(Text, nullable=False)
    fit_score: Mapped[int] = mapped_column(Integer, nullable=False)
    fit_reasons_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class MaterialRecord(Base):
    """Reviewable user-owned generated or user-authored material."""

    __tablename__ = "material_records"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('cover_letter', 'resume', 'interview_notes')",
            name="ck_material_records_kind",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "match_id"],
            ["match_evidence.workspace_id", "match_evidence.id"],
            ondelete="RESTRICT",
            name="fk_material_records_match_workspace",
        ),
        Index("ix_material_records_workspace_created", "workspace_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    match_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class UserCV(Base):
    """User-uploaded CV metadata and text; the file itself lives in ``cv_files`` storage."""

    __tablename__ = "user_cvs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('uploaded', 'parsed', 'failed')",
            name="ck_user_cvs_status",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_user_cvs_workspace_id"),
        Index("ix_user_cvs_workspace_created", "workspace_id", "created_at"),
        Index(
            "uq_user_cvs_active",
            "workspace_id",
            unique=True,
            postgresql_where=text("is_active"),
            sqlite_where=text("is_active"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    object_storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="uploaded")
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class WorkspaceAutomation(Base):
    """One workspace's own automation switches, limits and applicant details."""

    __tablename__ = "workspace_automation"
    __table_args__ = (
        CheckConstraint("daily_limit BETWEEN 1 AND 25", name="ck_workspace_automation_limit"),
        CheckConstraint("min_fit_score BETWEEN 0 AND 100", name="ck_workspace_automation_fit"),
    )

    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    auto_apply_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    daily_scrape_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    include_unknown: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Off by the owner's decision: Auto-Apply may send without asking.
    review_before_send: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    daily_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    min_fit_score: Mapped[int] = mapped_column(Integer, nullable=False, default=70)
    applicant_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    answers_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    company_boards_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    consented_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    match_digest_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Jobs that first matched after this are new; the second is the last send, tried or done.
    match_digest_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    match_digest_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class JobApplication(Base):
    """The user's tracker entry for one saved job."""

    __tablename__ = "job_applications"
    __table_args__ = (
        CheckConstraint(
            "stage IN ('saved', 'applied', 'interview', 'offer', 'rejected', 'withdrawn')",
            name="ck_job_applications_stage",
        ),
        UniqueConstraint("workspace_id", "job_id", name="uq_job_applications_workspace_job"),
        ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["job_observations.workspace_id", "job_observations.id"],
            ondelete="CASCADE",
            name="fk_job_applications_job_workspace",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False, default="saved")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class JobCheck(Base):
    """Whether one saved job is still open; observations themselves are immutable.

    ``checked_at`` is when ``state`` was established. ``tried_at`` also moves on a
    failed check, so an unreachable board is not asked again all day.
    """

    __tablename__ = "job_checks"
    __table_args__ = (
        CheckConstraint("state IN ('open', 'closed', 'unknown')", name="ck_job_checks_state"),
        UniqueConstraint("workspace_id", "job_id", name="uq_job_checks_workspace_job"),
        ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["job_observations.workspace_id", "job_observations.id"],
            ondelete="CASCADE",
            name="fk_job_checks_job_workspace",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    state: Mapped[str] = mapped_column(String(8), nullable=False, default="unknown")
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    tried_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ApplyAttempt(Base):
    """Durable Auto-Apply work item; one per job and per real posting.

    ``posting_key`` names the posting itself, because the same one can be saved
    twice under different links. ``claim_id`` names the worker turn that owns it.

    ``submitting`` is committed before the submit click. An attempt found there
    after a crash becomes ``unconfirmed`` and is never retried by the worker.

    ``approved_json`` is the exact version the user approved; it counts only while
    ``approved_at`` is set. ``sent_json`` is written with the click and is the
    record of what the employer received.
    """

    __tablename__ = "apply_attempts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'submitting', 'submitted', 'needs_user', "
            "'failed', 'unconfirmed', 'cancelled', 'awaiting_review')",
            name="ck_apply_attempts_status",
        ),
        UniqueConstraint("workspace_id", "job_id", name="uq_apply_attempts_workspace_job"),
        UniqueConstraint("workspace_id", "posting_key", name="uq_apply_attempts_workspace_posting"),
        ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["job_observations.workspace_id", "job_observations.id"],
            ondelete="CASCADE",
            name="fk_apply_attempts_job_workspace",
        ),
        Index("ix_apply_attempts_ready", "workspace_id", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    posting_key: Mapped[str] = mapped_column(String(300), nullable=False)
    claim_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    requested_by: Mapped[str] = mapped_column(String(8), nullable=False, default="auto")
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    questions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    tries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    clicked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    sent_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)
