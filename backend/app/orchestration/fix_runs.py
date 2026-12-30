"""Expert fixes for tickets (G10 part 2): submit one, check it in the worker, keep the verdict.

* ``submit_fix(db, run_id, object_id, code, submitted_by)``: the run must be completed and have
  a ticket for the object; the fix is stored (its shown copy redacted) with a job, queued.
* ``execute_fix(fix_id, verify=None, ...)``: the Celery task's body. Replays the run on a fresh
  target and verifies the fix (demo_engine.verify_demo_fix), then stores the verdict, the reason
  and the redacted repair run and re-tests. The submitted code is cleared once checked: only
  the redacted copy stays. Never raises for the fix's own failures.

A fix never changes the run (its tickets stay open, contract 0.8): the verdict lives here.

Who may change a fix's status follows orchestration/leases.py, as for runs: one claim, a
heartbeat, a final state written only by the worker that still owns the check, and a stale check
(``mark_if_stale``, used by the API) that never fails a check whose worker is still beating.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.readiness import redact
from app.security.masking import mask_code
from app.database.models import FixVerificationRecord, Job, MigrationRunRecord
from app.database.session import SessionLocal
from app.orchestration import leases
from app.orchestration.job_tracking import final_fields, sync_job
from app.safe_errors import describe

log = logging.getLogger(__name__)

#: The longest fix accepted (characters): a routine, view or trigger, not a schema dump.
MAX_FIX_CHARS = 200_000
#: A fix still queued after this long was never picked up by a worker.
STALE_AFTER = timedelta(minutes=20)
STALE_QUEUED = "No worker picked up this fix for over 20 minutes; submit it again."
STALE_RUNNING = "The worker stopped while checking this fix (no sign of life from it); submit it again."
REDELIVERED = "The worker stopped while checking this fix; submit it again."
UNPROVEN = ("The check reported the fix as verified without a passing test run of the fix; it was not "
            "recorded as verified. Submit it again.")
F = FixVerificationRecord


NO_TESTS = ("The fix ran no test, so nothing showed that it works; it was not recorded as verified. "
            "The object needs a test before a fix can be verified: ask an engineer to add one or review "
            "the fix by hand.")


def fix_passed(fix: Any) -> bool:
    """A verified verdict is only stored with the fix's own passing test run behind it: at least one
    test, and every test passed. A run of zero tests proves nothing (Patch 8 review, 8 Dec)."""
    from app.contracts import ObjectStatus, status_for_repair

    validation = None if fix is None else fix.final_validation
    if validation is None or validation.failed or not validation.tests:
        return False
    if validation.passed != len(validation.tests):
        return False
    return status_for_repair(fix) in (ObjectStatus.PASSED, ObjectStatus.PASSED_NEEDS_REVIEW)


def _unproven_reason(fix: Any) -> str:
    validation = None if fix is None else fix.final_validation
    return NO_TESTS if validation is not None and not validation.tests else UNPROVEN


#: Fix checks on a live run (P0, Aarsh's decision 3a of 10 Dec). The demo checks a fix by replaying
#: the whole run on a throwaway target; live, that would re-run every test on Oracle and overwrite the
#: shared target. Refused until it has its own design.
LIVE_FIX_REFUSED = ("Fix checks are not available yet for runs against live Oracle: checking a fix would re-run "
                    "the whole migration on Oracle and on the shared target database. Until that has its own "
                    "design, review this fix by hand.")


def is_live(run: Any) -> bool:
    return bool(run is not None and run.result and run.result.get("oracle_answers") == "live")


class FixNotAccepted(ValueError):
    """The fix cannot be queued (the API answers with ``status`` and the message)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def submit_fix(db: Session, run_id: uuid.UUID, object_id: str, code: str,
               submitted_by: str | None = None) -> FixVerificationRecord:
    run = db.get(MigrationRunRecord, run_id)
    if run is None:
        raise FixNotAccepted(404, "Run not found")
    if run.status != "completed" or not run.result:
        raise FixNotAccepted(409, f"Fixes are checked against a completed run; this one is {run.status}.")
    if is_live(run):
        raise FixNotAccepted(409, LIVE_FIX_REFUSED)
    ticket = next((t for t in run.result.get("tickets", []) if t.get("object_id") == object_id), None)
    if ticket is None:
        raise FixNotAccepted(404, f"This run has no ticket for {object_id}.")
    from app.orchestration.migration_runs import run_schema_map

    _, refusal = run_schema_map(db, run, for_fix=True)      # missing, unverified or stale: never queued
    if refusal:
        raise FixNotAccepted(409, refusal)
    if not code.strip():
        raise FixNotAccepted(422, "The fix is empty.")
    if len(code) > MAX_FIX_CHARS:
        raise FixNotAccepted(422, f"The fix is longer than {MAX_FIX_CHARS:,} characters.")
    job = Job(kind="verify_fix", project_id=run.project_id, status="queued", progress=0, stage="waiting for a worker")
    db.add(job)
    db.flush()
    fix = FixVerificationRecord(run_id=run.id, object_id=object_id, ticket_id=ticket["ticket_id"], job_id=job.id,
                                status="queued", code=code, shown_code=mask_code(code) or "",
                                submitted_by=submitted_by)
    db.add(fix)
    db.commit()
    return fix


def fail_to_queue(db: Session, fix: FixVerificationRecord) -> None:
    _finish(db, fix, [F.status == "queued"], status="failed",
            error="The job queue was not reachable; the fix was not checked.")


def mark_if_stale(db: Session, fix: FixVerificationRecord, *, now: datetime | None = None) -> bool:
    """Fail a fix check whose worker is gone (as migration_runs.mark_if_stale). True if it changed."""
    at = now or leases.now()
    if fix.status == "queued":
        if fix.created_at is not None and at - fix.created_at <= STALE_AFTER:
            return False
        return _finish(db, fix, [F.status == "queued", F.created_at < at - STALE_AFTER], status="failed",
                       error=STALE_QUEUED)
    if fix.status == "running" and not leases.is_alive(fix, at):
        return _finish(db, fix, [F.status == "running", leases.not_alive(F, at)], status="failed",
                       error=STALE_RUNNING)
    return False


def _finish(db: Session, fix: FixVerificationRecord, where: list, **fields: Any) -> bool:
    """Write the final state only if ``where`` still holds (one UPDATE); False if it had moved on."""
    from app.security.masking import mask_deep

    values = dict(mask_deep(fields), code=None, finished_at=leases.now())     # only the masked copy is kept
    if not leases.transition(db, fix, where, values):
        return False
    if fix.status == "failed":
        from app.observability import alert

        alert("fix check failed", fix.error or "no reason recorded", fix=fix.id, run=fix.run_id)
    if fix.job_id:                        # the job only mirrors the fix check (job_tracking): best-effort
        sync_job(fix.job_id, **(final_fields("verify_fix", fix) or {}))
    return True


def execute_fix(fix_id: str | uuid.UUID, verify: Callable | None = None, *,
                admin_url: str | None = None, pv_env: str | None = None) -> str:
    """Check a queued fix to its end. Returns the fix's final status (done or failed)."""
    from app.config import settings
    from app.orchestration.human_fix import FixRefused

    from app.security.masking import secrets_in_use

    if verify is None:
        from app.orchestration.demo_engine import verify_demo_fix as verify
    with secrets_in_use(admin_url or settings.TARGET_DATABASE_URL), SessionLocal() as db:
        fix = db.get(FixVerificationRecord, uuid.UUID(str(fix_id)))
        if fix is None:
            return "missing"
        if fix.status == "running":         # a redelivery: leave a live check alone, fail a dead one
            if not leases.is_alive(fix):
                _finish(db, fix, [F.status == "running", leases.not_alive(F)], status="failed", error=REDELIVERED)
            return fix.status
        if fix.status != "queued":          # done or failed
            return fix.status
        code = fix.code or ""
        from app.orchestration.migration_runs import frozen_sources, run_schema_map
        from app.schema.active import schema_map_in_use

        run = db.get(MigrationRunRecord, fix.run_id)
        schema_map, refusal = run_schema_map(db, run, for_fix=True) if run is not None else \
            ({}, "The run this fix belongs to no longer exists.")
        if refusal:                         # before the lease (D5), on every delivery and retry
            _finish(db, fix, [F.status == "queued"], status="failed", error=refusal)
            return fix.status
        lease = leases.claim(db, fix)
        if lease is None:
            return fix.status
        if fix.job_id:
            sync_job(fix.job_id, status="running", stage="checking the fix", progress=10)
        if is_live(run):     # queued before the refusal existed, or another way in: never replayed live
            _finish(db, fix, [F.status == "running", F.lease == lease], status="failed", error=LIVE_FIX_REFUSED)
            return fix.status
        sources, unusable = frozen_sources(run.inputs)
        if unusable:
            _finish(db, fix, [F.status == "running", F.lease == lease], status="failed",
                    error=f"The run's input cannot be used: {unusable}")
            return fix.status
        schema_map, refusal = run_schema_map(db, run, for_fix=True)   # again, and as the run was made
        if refusal:
            _finish(db, fix, [F.status == "running", F.lease == lease], status="failed", error=refusal)
            return fix.status
        outcome: dict[str, Any]
        with schema_map_in_use(schema_map), leases.Heartbeat(F, fix.id, lease, SessionLocal):
            try:
                checked = verify(sources, run_id=f"pv-{run.id.hex}", ticket_id=fix.ticket_id, fixed_code=code,
                                 admin_url=admin_url or settings.TARGET_DATABASE_URL,
                                 pv_env=pv_env if pv_env is not None else settings.PV_ENV,
                                 submitted_by=fix.submitted_by)
            except FixRefused as exc:
                outcome = {"status": "failed", "error": redact(f"The fix cannot be checked: {exc}")}
            except Exception as exc:  # noqa: BLE001 - a crash is the check's outcome, never the worker's
                log.warning("fix %s stopped: %s", fix.id, describe(exc))
                message = str(exc) if exc.__class__.__name__ == "DemoModeRefused" else \
                    f"Checking the fix stopped unexpectedly ({type(exc).__name__}); submit it again."
                outcome = {"status": "failed", "error": message}
            else:
                if checked.status.value.startswith("verified") and not fix_passed(checked.fix):
                    outcome = {"status": "failed", "error": _unproven_reason(checked.fix)}
                else:
                    outcome = {"status": "done", "verdict": checked.status.value, "reason": checked.reason,
                               "result": {"fix": checked.fix.model_dump(mode="json") if checked.fix else None,
                                          "retested": [r.__dict__ for r in checked.retested]}}
        if not _finish(db, fix, [F.status == "running", F.lease == lease], **outcome):
            log.warning("fix %s: the check finished after it was marked %s; its late result was not kept",
                        fix.id, fix.status)
        return fix.status


def fixes_for(db: Session, run_id: uuid.UUID, object_id: str) -> list[FixVerificationRecord]:
    return list(db.scalars(select(FixVerificationRecord).where(
        FixVerificationRecord.run_id == run_id, FixVerificationRecord.object_id == object_id)
        .order_by(FixVerificationRecord.created_at.desc())).all())
