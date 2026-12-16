"""Expert fixes for a run's tickets (G10 part 2).

    POST /api/v1/runs/{run_id}/tickets/{object_id}/fixes   submit a fix (202); checked in the worker
    GET  /api/v1/runs/{run_id}/tickets/{object_id}/fixes   the ticket's fixes, newest first
    GET  /api/v1/fixes/{fix_id}                            one fix: poll until done or failed

A fix's verdict is a contract TicketStatus: verified, verified_impact_incomplete or
still_needs_intervention. The code shown back is redacted; the run itself never changes.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.schemas import FixOut, FixSubmit
from app.database.models import FixVerificationRecord
from app.database.session import get_db
from app.orchestration import fix_runs
from app.security.auth import Actor, audit, current_actor
from app.security.masking import mask_deep

router = APIRouter(prefix="/api/v1", tags=["fixes"])


def _shown(fix: FixVerificationRecord) -> FixOut:
    """A fix check as it may be shown: its texts and result masked again on the way out (P3, 15 Dec).

    Fix checks are masked when they are stored (fix_runs._finish; the code is kept only as its masked
    copy); a row stored before a masking rule existed is masked here too. Reading never changes it."""
    out = FixOut.model_validate(fix)
    # One mask_deep over the fields, so each is masked by its kind: shown_code (and any code in the
    # result) as code, never rewritten (masking.CODE_KEYS, #40), the texts as messages.
    shown = mask_deep(out.model_dump(include={"reason", "error", "shown_code", "result"}))
    return out.model_copy(update={**shown, "shown_code": shown["shown_code"] or ""})


@router.post("/runs/{run_id}/tickets/{object_id}/fixes", response_model=FixOut, status_code=status.HTTP_202_ACCEPTED)
def submit_fix(run_id: uuid.UUID, object_id: str, body: FixSubmit, request: Request,
               db: Session = Depends(get_db), actor: Actor = Depends(current_actor)) -> FixOut:
    try:
        fix = fix_runs.submit_fix(db, run_id, object_id, body.code, submitted_by=actor.email)
    except fix_runs.FixNotAccepted as exc:
        raise HTTPException(exc.status, str(exc)) from None
    from app.orchestration.tasks import verify_fix

    try:   # the row is committed first, so the worker always finds it
        verify_fix.apply_async(args=[str(fix.id)], task_id=str(fix.job_id))
    except Exception:  # noqa: BLE001 - broker down: the fix must not stay queued for ever
        fix_runs.fail_to_queue(db, fix)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "The job queue is not reachable; the fix was not checked.") from None
    audit(db, actor, "fix_submitted", target_type="ticket", target_id=fix.ticket_id,
          detail={"fix_id": str(fix.id), "characters": len(body.code)}, request=request)
    return _shown(fix)


@router.get("/runs/{run_id}/tickets/{object_id}/fixes", response_model=list[FixOut])
def list_fixes(run_id: uuid.UUID, object_id: str, db: Session = Depends(get_db)) -> list[FixOut]:
    fixes = fix_runs.fixes_for(db, run_id, object_id)
    for f in fixes:
        fix_runs.mark_if_stale(db, f)
    return [_shown(f) for f in fixes]


@router.get("/fixes/{fix_id}", response_model=FixOut)
def get_fix(fix_id: uuid.UUID, db: Session = Depends(get_db)) -> FixOut:
    fix = db.get(FixVerificationRecord, fix_id)
    if fix is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Fix not found")
    fix_runs.mark_if_stale(db, fix)
    return _shown(fix)
