"""Expert fixes for tickets (G10 part 2): submit one, check it in the worker, keep the verdict.

* ``submit_fix(db, run_id, object_id, code, submitted_by)``: the run must be completed and have
  a ticket for the object; the fix is stored (its shown copy redacted) with a job, queued.
* ``execute_fix(fix_id, verify=None, ...)``: the Celery task's body. Replays the run on a fresh
  target and verifies the fix (demo_engine.verify_demo_fix), then stores the verdict, the reason
  and the redacted repair run and re-tests. The submitted code is cleared once checked: only
  the redacted copy stays. Never raises for the fix's own failures.

A fix never changes the run (its tickets stay open, contract 0.8): the verdict lives here.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts import SourceFile
from app.contracts.readiness import redact
from app.database.models import FixVerificationRecord, Job, MigrationRunRecord
from app.database.session import SessionLocal
from app.orchestration.job_tracking import update_job
from app.safe_errors import describe

log = logging.getLogger(__name__)

#: The longest fix accepted (characters): a routine, view or trigger, not a schema dump.
MAX_FIX_CHARS = 200_000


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
    ticket = next((t for t in run.result.get("tickets", []) if t.get("object_id") == object_id), None)
    if ticket is None:
        raise FixNotAccepted(404, f"This run has no ticket for {object_id}.")
    if not code.strip():
        raise FixNotAccepted(422, "The fix is empty.")
    if len(code) > MAX_FIX_CHARS:
        raise FixNotAccepted(422, f"The fix is longer than {MAX_FIX_CHARS:,} characters.")
    job = Job(kind="verify_fix", project_id=run.project_id, status="queued", progress=0, stage="waiting for a worker")
    db.add(job)
    db.flush()
    fix = FixVerificationRecord(run_id=run.id, object_id=object_id, ticket_id=ticket["ticket_id"], job_id=job.id,
                                status="queued", code=code, shown_code=redact(code) or "",
                                submitted_by=submitted_by)
    db.add(fix)
    db.commit()
    return fix


def fail_to_queue(db: Session, fix: FixVerificationRecord) -> None:
    _finish(db, fix, status="failed", error="The job queue was not reachable; the fix was not checked.")


def _finish(db: Session, fix: FixVerificationRecord, **fields: Any) -> None:
    for key, value in fields.items():
        setattr(fix, key, value)
    fix.code = None                         # only the redacted copy is kept
    fix.finished_at = datetime.now(timezone.utc)
    db.commit()
    if fix.status == "failed":
        from app.observability import alert

        alert("fix check failed", fix.error or "no reason recorded", fix=fix.id, run=fix.run_id)
    if fix.job_id:
        update_job(fix.job_id, status="succeeded" if fix.status == "done" else "failed",
                   stage="done" if fix.status == "done" else "stopped", error=fix.error,
                   **({"progress": 100} if fix.status == "done" else {}))


def execute_fix(fix_id: str | uuid.UUID, verify: Callable | None = None, *,
                admin_url: str | None = None, pv_env: str | None = None) -> str:
    """Check a queued fix to its end. Returns the fix's final status (done or failed)."""
    from app.config import settings
    from app.orchestration.human_fix import FixRefused

    if verify is None:
        from app.orchestration.demo_engine import verify_demo_fix as verify
    with SessionLocal() as db:
        fix = db.get(FixVerificationRecord, uuid.UUID(str(fix_id)))
        if fix is None:
            return "missing"
        if fix.status != "queued":          # done, failed, or a redelivery of a running check
            if fix.status == "running":
                _finish(db, fix, status="failed", error="The worker stopped while checking this fix; submit it again.")
            return fix.status
        fix.status = "running"
        db.commit()
        if fix.job_id:
            update_job(fix.job_id, status="running", stage="checking the fix", progress=10)
        run = db.get(MigrationRunRecord, fix.run_id)
        sources = [SourceFile.of(i["path"], i["content"]) for i in run.inputs]
        try:
            outcome = verify(sources, run_id=f"pv-{run.id.hex}", ticket_id=fix.ticket_id, fixed_code=fix.code or "",
                             admin_url=admin_url or settings.TARGET_DATABASE_URL,
                             pv_env=pv_env if pv_env is not None else settings.PV_ENV,
                             submitted_by=fix.submitted_by)
        except FixRefused as exc:
            _finish(db, fix, status="failed", error=redact(f"The fix cannot be checked: {exc}"))
        except Exception as exc:  # noqa: BLE001 - a crash is the check's outcome, never the worker's
            log.warning("fix %s stopped: %s", fix.id, describe(exc))
            message = str(exc) if exc.__class__.__name__ == "DemoModeRefused" else \
                f"Checking the fix stopped unexpectedly ({type(exc).__name__}); submit it again."
            _finish(db, fix, status="failed", error=message)
        else:
            _finish(db, fix, status="done", verdict=outcome.status.value, reason=outcome.reason,
                    result={"fix": outcome.fix.model_dump(mode="json") if outcome.fix else None,
                            "retested": [r.__dict__ for r in outcome.retested]})
        return fix.status


def fixes_for(db: Session, run_id: uuid.UUID, object_id: str) -> list[FixVerificationRecord]:
    return list(db.scalars(select(FixVerificationRecord).where(
        FixVerificationRecord.run_id == run_id, FixVerificationRecord.object_id == object_id)
        .order_by(FixVerificationRecord.created_at.desc())).all())
