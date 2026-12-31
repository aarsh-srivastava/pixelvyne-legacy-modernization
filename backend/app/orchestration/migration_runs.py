"""Migration runs: start one for a project, execute it in the worker, and keep its state honest.

The lifecycle (``MigrationRunRecord.status``)::

    queued ──worker picks it up──> running ──engine returns──> completed  (result = MigrationRun JSON)
                                      └──engine raises / time limit──> failed  (error = what to tell the user)
    queued for longer than STALE_AFTER ──> failed ("no worker picked it up ...")
    running with no heartbeat for leases.LEASE_TIMEOUT ──> failed ("the worker stopped ...")
    cancelled: reserved; nothing sets it yet.

Rules this module keeps (sprint plan of 26 Nov):
* the inputs are frozen when the run is created: a later upload never changes a run;
* at most one queued or running run per project (the database's partial unique index);
* the run id is not the Celery task id: ``job_id`` (= the task id) tracks the execution;
* the result is the engine's MigrationRun, stored whole and unchanged, with its contract version;
* a run is never executed twice, and only its live worker finishes it (orchestration/leases.py):
  the worker claims it with one conditional UPDATE and keeps a heartbeat; a redelivered task
  leaves a run whose worker is alive alone and fails one whose worker is gone; a stale check
  never fails a run that is still beating; a worker that lost its run (failed meanwhile) does
  not overwrite the failure with a late result. Every change of status is one UPDATE ... WHERE.
* the run row is the source of truth; its job row only mirrors it for progress (job_tracking):
  job writes are best-effort, never fail the run or skip its alert, and a job left behind is
  brought into step when it is read (job_tracking.reconcile).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts import MigrationInputError, MigrationRun, SourceFile, Stage
from app.contracts.pipeline import COMMIT_UNKNOWN, READABLE_VERSIONS
from app.database.models import Job, MigrationRunRecord, SourceFile as SourceFileRow
from app.database.session import SessionLocal
from app.orchestration import leases
from app.orchestration.job_tracking import final_fields, sync_job
from app.safe_errors import describe

log = logging.getLogger(__name__)

#: A run still queued after this long was never picked up by a worker. (A running run is judged by
#: its heartbeat instead: leases.LEASE_TIMEOUT.)
STALE_AFTER = timedelta(minutes=20)
STALE_MESSAGE = ("The worker stopped before this run finished (it was {status} for over "
                 f"{int(STALE_AFTER.total_seconds() // 60)} minutes). Start a new run.")
STALE_RUNNING_MESSAGE = ("The worker stopped before this run finished (no sign of life from it for over "
                         "{minutes} minutes). Start a new run.")
REDELIVERED_MESSAGE = ("The worker stopped during this run and the task was delivered again; it was not "
                       "run twice. Start a new run.")
#: Starts the error of a run that nobody saw the end of. The run page looks for these words.
OUTCOME_UNKNOWN = "The outcome of this run is not known"
_LOOK_FIRST = ("The target may already hold its tables, rows or converted code. Look into the target before you start "
               "another run. A run that creates the tables needs an empty target and refuses any other.")
OUTCOME_UNKNOWN_MESSAGE = f"{OUTCOME_UNKNOWN}: the worker stopped before it finished. {_LOOK_FIRST}"
M = MigrationRunRecord

EngineFn = Callable[..., MigrationRun]
#: Engine refusals whose message is shown as written: they name settings, never values.
SHOWN_REFUSALS = ("DemoModeRefused", "LiveRunRefused", "LiveTargetUnreachable", "StoppedWithTables")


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
    return leases.now()


def active_run(db: Session, project_id: uuid.UUID) -> MigrationRunRecord | None:
    return db.scalar(select(MigrationRunRecord).where(
        MigrationRunRecord.project_id == project_id, MigrationRunRecord.status.in_(("queued", "running"))))


class InvalidSchemaMap(RunRefused):
    """The project's stored schema map cannot be used (changed outside the API, or older rules)."""


def frozen_schema_map(project: Any) -> dict[str, str]:
    """The project's established map as the run's own snapshot, checked again: a run never starts with
    a map the API would refuse. Raises SchemaMapBlocked (missing or unverified: schema/map_state.py) or
    InvalidSchemaMap with every problem. A missing map is never replaced by a default."""
    from app.schema.map_state import require_established
    from app.schema.schema_map import SchemaMapError, validate_schema_map

    stored = require_established(project)
    try:
        return validate_schema_map(stored)
    except SchemaMapError as exc:
        raise InvalidSchemaMap(f"The project's schema map cannot be used: {exc}. Fix it before starting a run.") from None


def create_run(db: Session, project_id: uuid.UUID) -> MigrationRunRecord:
    """A queued run with the project's files frozen into it, and the job that will execute it.

    Commits. Raises SchemaMapBlocked (the project's map is missing or unverified), ProjectHasNoFiles,
    UnsupportedSourceDialect, InvalidSchemaMap, or ActiveRunExists (also when a concurrent request won).
    The run keeps a snapshot of the project's established schema map."""
    from app.database.models import Project
    from app.orchestration.dialect import dialect_for
    from app.schema.map_state import require_established

    project = db.get(Project, project_id)
    try:
        dialect_for(project.source_dialect if project is not None else "oracle")
    except ValueError as exc:
        raise UnsupportedSourceDialect(f"This project's source language cannot be migrated yet: {exc}.") from None
    require_established(project)              # before the files: a blocked project says so even when it is empty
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
                for f in files],
        schema_map=frozen_schema_map(project), schema_map_established=True)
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
    _finish(db, run, [M.status == "queued"], status="failed",
            error="The run could not be queued (the job queue is not reachable). Start it again once the worker is up.")


def mark_if_stale(db: Session, run: MigrationRunRecord, *, now: datetime | None = None) -> bool:
    """Fail a run whose worker is gone, so nothing shows "running" for ever. True if it changed.

    queued: older than STALE_AFTER. running: no heartbeat for leases.LEASE_TIMEOUT, however long it
    has been running (a slow worker that still beats is left alone). Re-checked inside the UPDATE."""
    at = now or _now()
    if run.status == "queued":
        if run.created_at is not None and at - run.created_at <= STALE_AFTER:
            return False
        return _finish(db, run, [M.status == "queued", M.created_at < at - STALE_AFTER], status="failed",
                       error=STALE_MESSAGE.format(status="queued"))
    if run.status == "running":
        if leases.is_alive(run, at):
            return False
        minutes = max(1, int(leases.LEASE_TIMEOUT.total_seconds() // 60))
        return _finish(db, run, [M.status == "running", leases.not_alive(M, at)], status="failed",
                       error=_nobody_saw(STALE_RUNNING_MESSAGE.format(minutes=minutes)))
    return False


def _nobody_saw(message: str, live: str = OUTCOME_UNKNOWN_MESSAGE) -> str:
    """What to say of a run that began and whose end nobody saw, because its worker is gone or it crashed. The demo's
    target is thrown away with it; a live run may have committed to a real one just before, and nothing here can tell."""
    from app.config import settings
    from app.orchestration.live_engine import LiveRunRefused, engine_name

    try:
        demo = engine_name(settings.PV_ENV, settings.PV_ENGINE) == "demo"
    except LiveRunRefused:
        demo = False
    return message if demo else live


def _finish(db: Session, run: MigrationRunRecord, where: list, *, status: str, error: str | None = None,
            result: dict[str, Any] | None = None, contract_version: str | None = None) -> bool:
    """Set the run's final state only if ``where`` still holds (one UPDATE); then its job and alert.
    False, and nothing written, if the run had already moved on."""
    from app.security.masking import mask, mask_deep

    values: dict[str, Any] = {"status": status, "error": mask(error), "finished_at": _now()}
    if result is not None:
        values.update(result=mask_deep(result), contract_version=contract_version)
    if not leases.transition(db, run, where, values):
        return False
    if status == "failed":                # before the job: a failed job write must never skip the alert
        from app.observability import alert

        alert("run failed", error or "no reason recorded", run=run.id, project=run.project_id)
    if run.job_id:                        # the job only mirrors the run (job_tracking): best-effort
        sync_job(run.job_id, **(final_fields("migrate", run) or {}))
    return True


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
        sync_job(self.job_id, **fields)       # best-effort: a progress write never fails the run


def frozen_sources(inputs: list[dict[str, Any]]) -> tuple[list[SourceFile], str | None]:
    """A run's frozen inputs as the contract's SourceFiles, or why they cannot be (naming the files).

    Uploads now refuse any path the contract refuses, but a file stored before that check (or by
    another way in) must fail its run at once with a reason, never crash the worker and leave the
    run "running" until its lease runs out."""
    sources, bad = [], []
    for item in inputs:
        try:
            sources.append(SourceFile.of(item["path"], item["content"]))
        except ValueError:                    # pydantic's ValidationError; its text would quote the file
            bad.append(repr(str(item.get("path", ""))[:80]))
    if not bad:
        return sources, None
    return [], (f"{len(bad)} file(s) have a name a run cannot use (longer than 255 characters, or with a "
                f"backslash, a NUL character or '..'): {', '.join(bad[:5])}{' ...' if len(bad) > 5 else ''}. "
                "Upload them again under a plain name.")


def run_schema_map(db: Session, run: MigrationRunRecord, *, for_fix: bool = False) -> tuple[dict[str, str], str | None]:
    """The map a run (or a fix check of it) is analysed, translated and routed with: its own snapshot,
    allowed only while it equals the project's established map, read now (schema/map_state.py).
    Returns (map, None), or ({}, a refusal safe to show). Never a default."""
    from app.database.models import Project
    from app.schema.map_state import map_for_run

    return map_for_run(run, db.get(Project, run.project_id, populate_existing=True), for_fix=for_fix)


def execute_run(run_id: str | uuid.UUID, engine: EngineFn | None = None, *,
                admin_url: str | None = None, pv_env: str | None = None) -> str:
    """Run a queued run to its end (the Celery task's body). Returns the run's final status.

    ``engine`` defaults to the engine PV_ENGINE chooses (live_engine.run_configured_engine: the demo
    in development, the live engine when set); tests pass a fake. Never raises for the run's own
    failures: they become status "failed" with a message safe to show (type only for crashes)."""
    from app.config import settings

    from app.schema.active import schema_map_in_use
    from app.security.masking import secrets_in_use

    if engine is None:
        from app.orchestration.live_engine import run_configured_engine as engine
    with secrets_in_use(admin_url or settings.TARGET_DATABASE_URL), SessionLocal() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(str(run_id)))
        if run is None:
            return "missing"
        if run.status == "running":           # acks_late redelivery: is the first worker still alive?
            if leases.is_alive(run):
                log.info("run %s: delivered again while its worker is alive; left to that worker", run.id)
                return run.status
            _finish(db, run, [M.status == "running", leases.not_alive(M)], status="failed",
                    error=_nobody_saw(REDELIVERED_MESSAGE))
            return run.status
        if run.status != "queued":            # completed, failed or cancelled: nothing to do
            return run.status
        schema_map, refusal = run_schema_map(db, run)
        if refusal:                           # before the lease (D5), on every delivery and retry
            _finish(db, run, [M.status == "queued"], status="failed", error=refusal)
            return run.status
        lease = leases.claim(db, run)
        if lease is None:                     # another delivery claimed it first
            return run.status
        sync_job(run.job_id, status="running", stage="starting", progress=1)
        sources, unusable = frozen_sources(run.inputs)
        if unusable:                          # e.g. a path stored before uploads checked it (R2, 15 Dec)
            _finish(db, run, [M.status == "running", M.lease == lease], status="failed",
                    error=f"The input cannot be migrated: {unusable}")
            return run.status
        schema_map, refusal = run_schema_map(db, run)    # again: the map may have changed meanwhile
        if refusal:
            _finish(db, run, [M.status == "running", M.lease == lease], status="failed", error=refusal)
            return run.status
        outcome: dict[str, Any]
        with schema_map_in_use(schema_map), leases.Heartbeat(M, run.id, lease, SessionLocal):
            try:
                result = engine(sources, admin_url=admin_url or settings.TARGET_DATABASE_URL,
                                pv_env=pv_env if pv_env is not None else settings.PV_ENV,
                                run_id=f"pv-{run.id.hex}", progress=JobProgress(run.job_id))
            except MigrationInputError as exc:     # unusable input: its message names files and objects
                outcome = {"status": "failed", "error": f"The input cannot be migrated: {exc}"}
            except Exception as exc:  # noqa: BLE001 - a crash is the run's outcome, never the worker's
                log.warning("migration run %s stopped: %s", run.id, describe(exc))
                kind = type(exc).__name__
                message = str(exc) if kind in SHOWN_REFUSALS else _nobody_saw(
                    f"The run stopped unexpectedly ({kind}). Nothing was kept; start a new run.",
                    f"{OUTCOME_UNKNOWN}: it stopped unexpectedly ({kind}). {_LOOK_FIRST}")
                outcome = {"status": "failed", "error": message}
            else:
                outcome = {"status": "completed", "result": result.model_dump(mode="json"),
                           "contract_version": result.contract_version}
        if not _finish(db, run, [M.status == "running", M.lease == lease], **outcome):
            log.warning("run %s: the worker finished after the run was marked %s; its late %s result was "
                        "not kept", run.id, run.status, outcome["status"])
        return run.status


def summary(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """The handful of numbers a list or a status badge needs, read from the stored MigrationRun."""
    if not result:
        return None
    counts = result.get("metrics", {}).get("objects", {})
    unknown = any(str(p).startswith(COMMIT_UNKNOWN) for p in result.get("problems", []))
    return {"outcome": "outcome_unknown" if unknown else result.get("status"), "objects": counts, "tickets": len(result.get("tickets", [])),
            "problems": len(result.get("problems", []))}


class UnreadableRun(ValueError):
    """The stored run was written for a contract this version does not read."""


def unknown_report_html(error: str) -> str:
    """The report of a run that nobody saw the end of (OUTCOME_UNKNOWN): it has no result to show."""
    from app.reporting.run_report import unknown_outcome_html

    return unknown_outcome_html(error)


def report_html(result: dict[str, Any]) -> str:
    """The HTML report for a stored run: the evidence per converted object, every object's
    outcome, the readiness report and the repair tickets (reporting.run_report.render_run_report)."""
    from app.reporting.run_report import render_run_report
    from app.validation.golden_tests import GOLDEN_TESTS

    if result.get("contract_version") not in READABLE_VERSIONS:
        raise UnreadableRun(f"This run was written for contract {result.get('contract_version')}, which this version of "
                            "PixelVyne cannot turn into a report. The JSON download still works.")
    run = MigrationRun.model_validate(result)
    descriptions = {c.test_id: c.description for cases in GOLDEN_TESTS.values() for c in cases}
    return render_run_report(run, descriptions=descriptions)
