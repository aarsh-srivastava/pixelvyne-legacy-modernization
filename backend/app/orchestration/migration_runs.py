"""Migration runs: start one for a project, execute it in the worker, and keep its state honest.

The lifecycle (``MigrationRunRecord.status``)::

    queued ──worker picks it up──> running ──engine returns──> completed  (result = MigrationRun JSON)
                                      └──engine raises / time limit──> failed  (error = what to tell the user)
    queued or running for longer than STALE_AFTER ──> failed ("the worker stopped ...")
    cancelled: reserved; nothing sets it yet.

Rules this module keeps (sprint plan of 26 Nov):
* the inputs are frozen when the run is created: a later upload never changes a run;
* at most one queued or running run per project (the database's partial unique index);
* the run id is not the Celery task id: ``job_id`` (= the task id) tracks the execution;
* the result is the engine's MigrationRun, stored whole and unchanged, with its contract version;
* a run is never executed twice: a redelivered task finds it running and marks it failed.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts import MigrationInputError, MigrationRun, SourceFile, Stage
from app.database.models import Job, MigrationRunRecord, SourceFile as SourceFileRow
from app.database.session import SessionLocal
from app.orchestration.job_tracking import update_job
from app.safe_errors import describe

log = logging.getLogger(__name__)

#: Longer than the Celery hard limit (15 min) plus queueing: a run this old that is still queued or
#: running has lost its worker.
STALE_AFTER = timedelta(minutes=20)
STALE_MESSAGE = ("The worker stopped before this run finished (it was {status} for over "
                 f"{int(STALE_AFTER.total_seconds() // 60)} minutes). Start a new run.")
REDELIVERED_MESSAGE = ("The worker stopped during this run and the task was delivered again; it was not "
                       "run twice. Start a new run.")

EngineFn = Callable[..., MigrationRun]


class RunRefused(ValueError):
    """The run cannot start (the API answers 422 with the message)."""


class ProjectHasNoFiles(RunRefused):
    """A run needs at least one uploaded file."""


class UnsupportedSourceDialect(RunRefused):
    """The project's source_dialect has no dialect behind it (decision 14: only oracle)."""


class ActiveRunExists(RuntimeError):
    """The project already has a queued or running run."""

    def __init__(self, run_id: uuid.UUID | None):
        super().__init__("A migration is already queued or running for this project"
                         + (f" (run {run_id})." if run_id else "."))
        self.run_id = run_id


def _now() -> datetime:
    return datetime.now(timezone.utc)


def active_run(db: Session, project_id: uuid.UUID) -> MigrationRunRecord | None:
    return db.scalar(select(MigrationRunRecord).where(
        MigrationRunRecord.project_id == project_id, MigrationRunRecord.status.in_(("queued", "running"))))


def create_run(db: Session, project_id: uuid.UUID) -> MigrationRunRecord:
    """A queued run with the project's files frozen into it, and the job that will execute it.

    Commits. Raises ProjectHasNoFiles, UnsupportedSourceDialect, or ActiveRunExists (also when a
    concurrent request won)."""
    from app.database.models import Project
    from app.orchestration.dialect import dialect_for

    project = db.get(Project, project_id)
    try:
        dialect_for(project.source_dialect if project is not None else "oracle")
    except ValueError as exc:
        raise UnsupportedSourceDialect(f"This project's source language cannot be migrated yet: {exc}.") from None
    files = db.scalars(select(SourceFileRow).where(SourceFileRow.project_id == project_id)
                       .order_by(SourceFileRow.path)).all()
    if not files:
        raise ProjectHasNoFiles("Upload the project's .sql files before starting a migration.")
    existing = active_run(db, project_id)
    if existing is not None:
        mark_if_stale(db, existing)
        if existing.status in ("queued", "running"):
            raise ActiveRunExists(existing.id)
    job = Job(kind="migrate", project_id=project_id, status="queued", progress=0, stage="waiting for a worker")
    db.add(job)
    db.flush()
    run = MigrationRunRecord(
        project_id=project_id, job_id=job.id, status="queued",
        inputs=[{"path": f.path, "sha256": f.sha256, "size_bytes": f.size_bytes, "content": f.content}
                for f in files])
    db.add(run)
    try:
        db.commit()
    except IntegrityError as exc:   # another request created the active run first
        db.rollback()
        if "uq_migration_runs_one_active" in str(exc.orig):
            raise ActiveRunExists(getattr(active_run(db, project_id), "id", None)) from None
        raise
    return run


def fail_to_queue(db: Session, run: MigrationRunRecord) -> None:
    """The broker refused the task: the run can never start, so it must not stay queued."""
    _finish(db, run, status="failed", error="The run could not be queued (the job queue is not reachable). "
                                            "Start it again once the worker is up.")


def mark_if_stale(db: Session, run: MigrationRunRecord, *, now: datetime | None = None) -> bool:
    """Fail a run whose worker is gone, so nothing shows "running" for ever. True if it changed."""
    if run.status not in ("queued", "running"):
        return False
    since = run.started_at or run.created_at
    if since is None or (now or _now()) - since <= STALE_AFTER:
        return False
    _finish(db, run, status="failed", error=STALE_MESSAGE.format(status=run.status))
    return True


def _finish(db: Session, run: MigrationRunRecord, *, status: str, error: str | None = None,
            result: dict[str, Any] | None = None, contract_version: str | None = None) -> None:
    run.status, run.error, run.finished_at = status, error, _now()
    if result is not None:
        run.result, run.contract_version = result, contract_version
    db.commit()
    if run.job_id:
        fields: dict[str, Any] = {"status": "succeeded" if status == "completed" else "failed",
                                  "stage": "done" if status == "completed" else "stopped",
                                  "error": error, "result": summary(result) if result else None}
        if status == "completed":
            fields["progress"] = 100
        update_job(run.job_id, **fields)
    if status == "failed":
        from app.observability import alert

        alert("run failed", error or "no reason recorded", run=run.id, project=run.project_id)


class JobProgress:
    """The engine's ProgressSink, written to the run's job row (stage text and percent)."""

    def __init__(self, job_id: uuid.UUID | None):
        self.job_id = job_id

    def update(self, stage: Stage, object_id: str | None, done: int, total: int) -> None:
        if self.job_id is None:
            return
        if stage is Stage.OBJECTS and total:
            text, pct = f"migrating {object_id or ''} ({min(done + 1, total)} of {total})".replace("  ", " "), \
                10 + int(85 * done / total)
        else:
            text, pct = {Stage.PARSE: ("reading the files", 2), Stage.SCHEMA: ("checking the target tables", 6),
                         Stage.DONE: ("finishing", 97)}.get(stage, (stage.value, None))
        fields: dict[str, Any] = {"stage": text[:200]}
        if pct is not None:
            fields["progress"] = pct
        update_job(self.job_id, **fields)


def execute_run(run_id: str | uuid.UUID, engine: EngineFn | None = None, *,
                admin_url: str | None = None, pv_env: str | None = None) -> str:
    """Run a queued run to its end (the Celery task's body). Returns the run's final status.

    ``engine`` defaults to the demo engine; tests pass a fake. Never raises for the run's own
    failures: they become status "failed" with a message safe to show (type only for crashes)."""
    from app.config import settings

    if engine is None:
        from app.orchestration.demo_engine import run_demo_migration as engine
    with SessionLocal() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(str(run_id)))
        if run is None:
            return "missing"
        if run.status == "running":           # acks_late redelivery after a worker died mid-run
            _finish(db, run, status="failed", error=REDELIVERED_MESSAGE)
            return run.status
        if run.status != "queued":            # completed, failed or cancelled: nothing to do
            return run.status
        run.status, run.started_at = "running", _now()
        db.commit()
        if run.job_id:
            update_job(run.job_id, status="running", stage="starting", progress=1)
        sources = [SourceFile.of(i["path"], i["content"]) for i in run.inputs]
        try:
            result = engine(sources, admin_url=admin_url or settings.TARGET_DATABASE_URL,
                            pv_env=pv_env if pv_env is not None else settings.PV_ENV,
                            run_id=f"pv-{run.id.hex}", progress=JobProgress(run.job_id))
        except MigrationInputError as exc:     # unusable input: its message names files and objects
            _finish(db, run, status="failed", error=f"The input cannot be migrated: {exc}")
        except Exception as exc:  # noqa: BLE001 - a crash is the run's outcome, never the worker's
            log.warning("migration run %s stopped: %s", run.id, describe(exc))
            message = str(exc) if exc.__class__.__name__ == "DemoModeRefused" else \
                f"The run stopped unexpectedly ({type(exc).__name__}). Nothing was kept; start a new run."
            _finish(db, run, status="failed", error=message)
        else:
            _finish(db, run, status="completed", result=result.model_dump(mode="json"),
                    contract_version=result.contract_version)
        return run.status


def summary(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """The handful of numbers a list or a status badge needs, read from the stored MigrationRun."""
    if not result:
        return None
    counts = result.get("metrics", {}).get("objects", {})
    return {"outcome": result.get("status"), "objects": counts, "tickets": len(result.get("tickets", [])),
            "problems": len(result.get("problems", []))}


def report_html(result: dict[str, Any]) -> str:
    """The HTML report for a stored run: the evidence per converted object, every object's
    outcome, the readiness report and the repair tickets (migration_report.render_run_report)."""
    from app.reporting.migration_report import render_run_report
    from app.validation.golden_tests import GOLDEN_TESTS

    run = MigrationRun.model_validate(result)
    descriptions = {c.test_id: c.description for cases in GOLDEN_TESTS.values() for c in cases}
    return render_run_report(run, descriptions=descriptions)
