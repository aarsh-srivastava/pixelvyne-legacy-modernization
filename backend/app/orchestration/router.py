"""Job endpoints: start background work and poll its status."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas import JobCreated, JobOut
from app.database.models import Job
from app.database.session import get_db
from app.orchestration.job_tracking import reconcile
from app.orchestration.tasks import ping
from app.security.masking import mask, mask_deep

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])


@router.post("/ping", response_model=JobCreated, status_code=status.HTTP_202_ACCEPTED)
def start_ping(seconds: float = Query(3.0, ge=0, le=60), db: Session = Depends(get_db)) -> JobCreated:
    """A test job for the queue (scripts/smoke_api.py). Development only (audit of 15 Dec): elsewhere
    it would let any engineer keep the workers busy with no work, so it answers 404 there."""
    from app.config import settings

    if settings.PV_ENV != "development":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    job = Job(kind="ping", status="queued", progress=0)
    db.add(job)
    db.commit()  # commit BEFORE enqueueing, so the worker always finds the row
    ping.apply_async(args=[seconds], task_id=str(job.id))
    return JobCreated(job_id=job.id)


def _shown(job: Job) -> JobOut:
    """A job as it may be shown: its texts and result masked again on the way out (C1/P3, 15 Dec).

    Jobs are masked when they are written (job_tracking.update_job); a row written before a masking
    rule existed is masked here too. The stored row is never changed by reading it."""
    out = JobOut.model_validate(job)
    return out.model_copy(update={"error": mask(out.error), "stage": mask(out.stage), "result": mask_deep(out.result)})


@router.get("", response_model=list[JobOut])
def list_jobs(
    project_id: uuid.UUID | None = None,
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[JobOut]:
    query = select(Job).order_by(Job.created_at.desc()).limit(limit)
    if project_id is not None:
        query = query.where(Job.project_id == project_id)
    jobs = list(db.scalars(query))
    for job in jobs:                       # a job left behind by its finished run or fix is brought into step
        reconcile(db, job)
    return [_shown(job) for job in jobs]


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: uuid.UUID, db: Session = Depends(get_db)) -> JobOut:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    reconcile(db, job)
    return _shown(job)
