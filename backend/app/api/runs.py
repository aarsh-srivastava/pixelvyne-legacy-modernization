"""Migration runs: start one for a project, follow it, read its result, download its report.

    POST /api/v1/projects/{project_id}/runs   start (202); 409 if one is already queued or running
    GET  /api/v1/projects/{project_id}/runs   the project's runs, newest first
    GET  /api/v1/runs/{run_id}                status, progress and, once completed, the MigrationRun
    GET  /api/v1/runs/{run_id}/report         the report as a download: ?format=html (default) or json

A run's ``result`` is the contract's MigrationRun JSON, unchanged. A run left queued or running
for too long (its worker is gone) is reported failed when read, never "running" for ever.
"""

from __future__ import annotations

import json
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas import RunCreated, RunInput, RunOut, RunSummary
from app.database.models import Job, MigrationRunRecord, Project
from app.database.session import get_db
from app.orchestration import migration_runs as runs
from app.orchestration.job_tracking import reconcile
from app.schema.map_state import SchemaMapBlocked
from app.security.auth import Actor, audit, current_actor
from app.security.masking import mask, mask_deep

router = APIRouter(prefix="/api/v1", tags=["migration runs"])


def _run_or_404(db: Session, run_id: uuid.UUID) -> MigrationRunRecord:
    run = db.get(MigrationRunRecord, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")
    runs.mark_if_stale(db, run)
    return run


def _shown_result(run: MigrationRunRecord) -> dict | None:
    """The stored result as it may be shown: masked again on the way out (C1/P3, 15 Dec).

    Results are masked when they are stored (migration_runs._finish); a row stored before a masking
    rule existed (or by an older one) is masked here too. Secrets known only to that run
    (secrets_in_use) cannot be found again now, so masking on the way in stays the first line."""
    return mask_deep(run.result) if run.result is not None else None


def _summary(run: MigrationRunRecord) -> RunSummary:
    return RunSummary(id=run.id, project_id=run.project_id, status=run.status, created_at=run.created_at,
                      started_at=run.started_at, finished_at=run.finished_at, error=mask(run.error),
                      contract_version=run.contract_version, summary=mask_deep(runs.summary(run.result)))


@router.post("/projects/{project_id}/runs", response_model=RunCreated, status_code=status.HTTP_202_ACCEPTED)
def start_run(project_id: uuid.UUID, request: Request, db: Session = Depends(get_db),
              actor: Actor = Depends(current_actor)) -> RunCreated:
    """Freeze the project's files into a new run and queue it for the worker."""
    if db.get(Project, project_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    try:
        run = runs.create_run(db, project_id)
    except SchemaMapBlocked as exc:  # missing or unverified: only an engineer's change or confirmation unblocks
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except runs.RunRefused as exc:   # no files, a source language with no dialect, or an unusable schema map
        raise HTTPException(422, str(exc)) from None
    except runs.ActiveRunExists as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    from app.orchestration.tasks import migrate

    try:   # the row is committed first, so the worker always finds it
        migrate.apply_async(args=[str(run.id)], task_id=str(run.job_id))
    except Exception:  # noqa: BLE001 - broker down: the run must not stay queued for ever
        runs.fail_to_queue(db, run)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "The job queue is not reachable; the run was not started.") from None
    audit(db, actor, "run_started", target_type="run", target_id=run.id,
          detail={"project_id": str(project_id), "files": len(run.inputs)}, request=request)
    return RunCreated(run_id=run.id, job_id=run.job_id, status=run.status)


@router.get("/projects/{project_id}/runs", response_model=list[RunSummary])
def list_runs(project_id: uuid.UUID, limit: int = Query(20, ge=1, le=100),
              db: Session = Depends(get_db)) -> list[RunSummary]:
    if db.get(Project, project_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    rows = db.scalars(select(MigrationRunRecord).where(MigrationRunRecord.project_id == project_id)
                      .order_by(MigrationRunRecord.created_at.desc()).limit(limit)).all()
    for row in rows:
        runs.mark_if_stale(db, row)
    return [_summary(r) for r in rows]


def _stage_and_progress(run: MigrationRunRecord, job: Job | None) -> tuple[str | None, int]:
    """Stage text and percent. The run is the source of truth: once it has finished they follow its
    status (done and 100 for a completed run), whatever its job row still says."""
    if run.status == "completed":
        return "done", 100
    if run.status in ("failed", "cancelled"):
        return "stopped", job.progress if job else 0
    return (job.stage, job.progress) if job else (None, 0)


@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: uuid.UUID, db: Session = Depends(get_db)) -> RunOut:
    run = _run_or_404(db, run_id)
    job = db.get(Job, run.job_id) if run.job_id else None
    if job is not None:
        db.refresh(job)
        reconcile(db, job)                 # a job left behind by its finished run is brought into step
    stage, progress = _stage_and_progress(run, job)
    return RunOut(**_summary(run).model_dump(), job_id=run.job_id, stage=mask(stage), progress=progress,
                  inputs=[RunInput(**{k: i[k] for k in ("path", "sha256", "size_bytes")}) for i in run.inputs],
                  result=_shown_result(run), schema_map=run.schema_map)


@router.get("/runs/{run_id}/report")
def download_report(run_id: uuid.UUID, format: Literal["html", "json"] = "html",
                    db: Session = Depends(get_db)) -> Response:
    """The run's report as a file: the HTML migration report, or the full MigrationRun JSON."""
    run = _run_or_404(db, run_id)
    if format == "html" and run.result is None and (run.error or "").startswith(runs.OUTCOME_UNKNOWN):
        return Response(runs.unknown_report_html(mask(run.error)), media_type="text/html",
                        headers={"Content-Disposition": f'attachment; filename="pixelvyne-run-{run.id}.html"'})
    if run.status != "completed" or run.result is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"The run has no result yet: it is {run.status}.")
    name = f"pixelvyne-run-{run.id}"
    result = _shown_result(run)
    if format == "json":
        return Response(json.dumps(result, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name}.json"'})
    try:
        html = runs.report_html(result)
    except runs.UnreadableRun as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return Response(html, media_type="text/html",
                    headers={"Content-Disposition": f'attachment; filename="{name}.html"'})
