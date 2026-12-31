"""Platform tables. Every schema change needs an Alembic revision:

    docker compose run --rm api alembic revision --autogenerate -m "what changed"
    docker compose run --rm api alembic upgrade head

Read the generated file before committing: autogenerate misses renames.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class Project(Base):
    """One legacy system being migrated."""

    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint("schema_map_state IN ('established', 'unverified')", name="ck_projects_schema_map_state"),
        CheckConstraint("(schema_map IS NULL) = (schema_map_state IS NULL)", name="ck_projects_schema_map_state_set"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120))
    source_dialect: Mapped[str] = mapped_column(String(30), default="oracle")
    target_dialect: Mapped[str] = mapped_column(String(30), default="postgresql")
    status: Mapped[str] = mapped_column(String(30), default="created")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    #: Oracle schema -> PostgreSQL schema (app/schema/schema_map.py); every run takes a snapshot of it.
    #: NULL: no established mapping (migration 0007). There is no default, in Python or in the database:
    #: project creation decides (schema/map_state.new_project_map), and nothing reads NULL as a map.
    schema_map: Mapped[dict[str, str] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    #: "established" or "unverified"; NULL exactly when schema_map is NULL (schema/map_state.py).
    schema_map_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    #: Bumped by every change of schema_map: a change based on an older version is refused (409).
    schema_map_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    files: Mapped[list[SourceFile]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="SourceFile.path"
    )


class SourceFile(Base):
    """An uploaded legacy script. Re-uploading the same path replaces its content."""

    __tablename__ = "source_files"
    __table_args__ = (UniqueConstraint("project_id", "path", name="uq_source_files_project_path"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(String(500))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[str] = mapped_column(Text, deferred=True)   # not loaded in listings
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    project: Mapped[Project] = relationship(back_populates="files")


class Job(Base):
    """A background task. Its id is also the Celery task id.

    Postgres, not Redis, is the source of truth for job status, so status survives
    a Redis restart and can be queried with SQL.
    """

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=True
    )
    kind: Mapped[str] = mapped_column(String(30))              # ping | analyse | migrate | validate
    status: Mapped[str] = mapped_column(String(30), default="queued")
    # queued | running | awaiting_approval | succeeded | failed
    stage: Mapped[str | None] = mapped_column(String(200), nullable=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)  # 0-100
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


#: A run in one of these states is "active": at most one per project (a partial unique index).
ACTIVE_RUN_STATES = ("queued", "running")
RUN_STATES = ("queued", "running", "completed", "failed", "cancelled")


class MigrationRunRecord(Base):
    """One migration of a project: its frozen inputs and the engine's complete result.

    Not the Celery task: ``job_id`` points at the ``jobs`` row that tracks the background
    execution (whose id is the Celery task id). A run has its own id, its own inputs and its own
    result, so a later upload, a retry or a second run never changes it.

    ``status`` is the run's lifecycle (queued, running, completed, failed, cancelled), not the
    migration's outcome: a completed run's outcome is ``result`` (the contract's MigrationRun
    JSON, stored whole and unchanged, tagged with ``contract_version``).
    """

    __tablename__ = "migration_runs"
    __table_args__ = (
        Index("ix_migration_runs_project_id", "project_id"),
        Index("uq_migration_runs_one_active", "project_id", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
                        name="ck_migration_runs_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    #: The files as they were when the run was started: [{path, sha256, size_bytes, content}].
    inputs: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    contract_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The execution that owns the run while it is running (orchestration/leases.py): only it may
    #: finish the run, and ``heartbeat_at`` is its last sign of life.
    lease: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The project's schema map when the run was created: the only one the run uses. NULL for runs
    #: created before schema maps existed, by code that did not know them, or whose snapshot was lost:
    #: such a run is never run or fix-checked again (schema/map_state.py).
    schema_map: Mapped[dict[str, str] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    #: True when the snapshot was taken from an established map (every run created since migration 0007);
    #: NULL for older runs, which are never rewritten. A record only: every run passes the same check.
    schema_map_established: Mapped[bool | None] = mapped_column(nullable=True)


FIX_STATES = ("queued", "running", "done", "failed")


class FixVerificationRecord(Base):
    """One expert fix for one ticket of a completed run, and what checking it found (G10 part 2).

    ``status`` is the check's lifecycle; ``verdict`` its outcome, a contract TicketStatus
    (verified, verified_impact_incomplete, still_needs_intervention). ``code`` is the fix as
    submitted, kept only until it is checked; ``shown_code`` is the same with credentials
    redacted, which is what the API returns. ``result``: the redacted repair run of the fix and
    what was re-tested.
    """

    __tablename__ = "fix_verifications"
    __table_args__ = (
        Index("ix_fix_verifications_run_object", "run_id", "object_id"),
        CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="ck_fix_verifications_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("migration_runs.id", ondelete="CASCADE"))
    object_id: Mapped[str] = mapped_column(String(300))
    ticket_id: Mapped[str] = mapped_column(String(400))
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    code: Mapped[str | None] = mapped_column(Text, nullable=True)
    shown_code: Mapped[str] = mapped_column(Text)
    submitted_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    verdict: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)          # as MigrationRunRecord
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


ROLES = ("viewer", "engineer", "admin")


class User(Base):
    """A person who can sign in. ``password_hash`` is scrypt (app/security/auth.py); the
    password itself is never stored. ``role``: viewer (read), engineer (also upload, run,
    submit fixes), admin (also manage users and read the audit trail)."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('viewer', 'engineer', 'admin')", name="ck_users_role"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(20), default="viewer")
    password_hash: Mapped[str] = mapped_column(String(300))
    active: Mapped[bool] = mapped_column(default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserSession(Base):
    """A signed-in browser or script. Only the token's SHA-256 is stored."""

    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(default=False)


class AuditEvent(Base):
    """Who did what, when: every sign-in and every change. ``detail`` never holds code,
    passwords or connection details."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_at", "at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor: Mapped[str] = mapped_column(String(254))           # the email (kept if the user is deleted)
    action: Mapped[str] = mapped_column(String(60))
    target_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
