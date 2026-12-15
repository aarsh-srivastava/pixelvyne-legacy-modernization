"""Write job status to app-db from inside Celery tasks, and keep it in step with its run or fix check.

Source of truth (C2, 15 Dec): a migration run's state is its ``MigrationRunRecord`` row and a fix
check's is its ``FixVerificationRecord`` row; each changes by one conditional UPDATE
(orchestration/leases.py). The ``Job`` row they point at (``job_id`` = the Celery task id) is a
*mirror* for progress: stage text, percent, and the final status, error and summary. So:

* mirror writes from the worker are best-effort (``sync_job``): a failed write is logged and never
  fails the run or fix, and never skips its alert;
* a job whose run or fix has finished while the job still says queued or running is repaired the
  next time it is read (``reconcile``): status, stage, progress, error and summary are copied from
  the run or fix. That writes only the job row, never the run or fix.
"""

import logging
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.database.models import Job
from app.database.session import SessionLocal

log = logging.getLogger(__name__)

#: Job statuses that may still change.
OPEN = ("queued", "running")


def update_job(job_id: str | uuid.UUID, **fields: Any) -> None:
    """Set fields on a job row in its own short transaction. Unknown job ids are ignored. Raises
    what the database raises; callers that must not fail use sync_job."""
    with SessionLocal() as db:
        job = db.get(Job, uuid.UUID(str(job_id)))
        if job is None:
            return
        from app.security.masking import mask_deep

        for key, value in fields.items():
            setattr(job, key, mask_deep(value) if isinstance(value, (str, dict, list)) else value)
        db.commit()


def sync_job(job_id: str | uuid.UUID | None, **fields: Any) -> bool:
    """update_job, best-effort: True if written. A failure is logged (type only) and swallowed, because
    the job row only mirrors a run or fix check, which is the source of truth (reconcile repairs it)."""
    if job_id is None:
        return False
    try:
        update_job(job_id, **fields)
    except Exception as exc:  # noqa: BLE001 - a mirror write must never fail the work it mirrors
        log.warning("job %s: its status could not be written (%s); it is repaired when next read",
                    job_id, type(exc).__name__)
        return False
    return True


def final_fields(kind: str, record: Any) -> dict[str, Any] | None:
    """The job fields a finished run or fix check implies; None while it may still change."""
    if kind == "migrate":
        from app.orchestration.migration_runs import summary

        if record.status == "completed":
            return {"status": "succeeded", "stage": "done", "progress": 100, "error": None,
                    "result": summary(record.result) if record.result else None}
        if record.status in ("failed", "cancelled"):
            return {"status": "failed", "stage": "stopped", "error": record.error}
        return None
    if kind == "verify_fix":
        if record.status == "done":
            return {"status": "succeeded", "stage": "done", "progress": 100, "error": record.error}
        if record.status == "failed":
            return {"status": "failed", "stage": "stopped", "error": record.error}
        return None
    return None


def reconcile(db: Session, job: Job) -> bool:
    """Bring an open job into step with its run or fix check if that has finished. True if it changed.

    A run or fix still queued or running is first checked for a dead worker (mark_if_stale), so a
    job is never left "running" for a run that will never finish. Only the job row is written.
    Best-effort: it runs inside reads, so a failure is logged and rolled back, never raised."""
    if job.status not in OPEN or job.kind not in ("migrate", "verify_fix"):
        return False
    try:
        return _reconcile(db, job)
    except Exception as exc:  # noqa: BLE001 - a repair on read must never fail the read
        db.rollback()
        log.warning("job %s: could not be brought into step (%s); left as it was", job.id, type(exc).__name__)
        return False


def _reconcile(db: Session, job: Job) -> bool:
    from sqlalchemy import select

    from app.database.models import FixVerificationRecord, MigrationRunRecord

    if job.kind == "migrate":
        from app.orchestration import migration_runs as owner
        model: Any = MigrationRunRecord
    else:
        from app.orchestration import fix_runs as owner
        model = FixVerificationRecord
    record = db.scalars(select(model).where(model.job_id == job.id)).first()
    if record is None:
        return False
    if record.status in ("queued", "running"):
        owner.mark_if_stale(db, record)         # writes the job too when it fails the run or fix
        db.refresh(job)
        if job.status not in OPEN:
            return True
    fields = final_fields(job.kind, record)
    if fields is None:
        return False
    from app.security.masking import mask_deep

    for key, value in fields.items():
        setattr(job, key, mask_deep(value) if isinstance(value, (str, dict, list)) else value)
    db.commit()
    db.refresh(job)
    log.info("job %s: brought into step with its %s (%s)", job.id, job.kind, job.status)
    return True
