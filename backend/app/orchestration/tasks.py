"""Celery tasks. Each task's Celery id equals its row id in the jobs table.

Pattern for every task:
    update_job(id, status="running", ...)  ->  work, reporting stage/progress
    ->  update_job(id, status="succeeded", result=...)   or   status="failed", error=...

Every task is a CheckedTask: it runs only on a database at this code's revision.
"""

import logging
import socket
import time

from celery import Task

from app.database import revision, session
from app.orchestration.job_tracking import update_job
from app.worker import celery_app

log = logging.getLogger("pixelvyne.worker")

#: A task that met another revision is tried again this often, for 30 minutes: longer than a queued
#: run or fix check waits before it is marked failed (STALE_AFTER).
RECHECK_SECONDS = 30
RECHECKS = 60


class CheckedTask(Task):
    """Looks at the database's revision before the task's body reads, claims or writes anything. The
    worker checked it when it started, but the database may have been migrated since."""

    def __call__(self, *args, **kwargs):
        found = revision.check(session.engine)
        if not found.ok:
            log.error("%s put back in the queue: %s", self.name, found.message)
            raise self.retry(countdown=RECHECK_SECONDS, max_retries=RECHECKS)
        return super().__call__(*args, **kwargs)


@celery_app.task(name="pixelvyne.ping", bind=True, base=CheckedTask)
def ping(self, seconds: float = 3.0) -> dict:
    """Proves API -> Redis -> worker -> app-db -> API works end to end."""
    job_id = self.request.id
    update_job(job_id, status="running", stage="starting", progress=0)
    try:
        steps = 3
        for i in range(steps):
            update_job(job_id, stage=f"step {i + 1} of {steps}", progress=int(100 * i / steps))
            time.sleep(seconds / steps)
        result = {"pong": True, "worker": socket.gethostname(), "slept_seconds": seconds}
        update_job(job_id, status="succeeded", stage="done", progress=100, result=result)
        return result
    except Exception as exc:
        update_job(job_id, status="failed", error=f"{exc.__class__.__name__}: {exc}")
        raise


@celery_app.task(name="pixelvyne.migrate", bind=True, base=CheckedTask)
def migrate(self, run_id: str) -> str:
    """Execute one migration run (app.orchestration.migration_runs). The task id is the run's job id,
    never the run id. Returns the run's final status; the result itself is in migration_runs."""
    from app.orchestration.migration_runs import execute_run

    return execute_run(run_id)


@celery_app.task(name="pixelvyne.verify_fix", bind=True, base=CheckedTask)
def verify_fix(self, fix_id: str) -> str:
    """Check one expert fix (app.orchestration.fix_runs). The task id is the fix's job id."""
    from app.orchestration.fix_runs import execute_fix

    return execute_fix(fix_id)
