"""Who may change a queued or running row (a migration run or a fix check), decided by the database.

Celery delivers a task again when it thinks the worker is gone (``task_acks_late``), and the API
fails rows whose worker is gone. Both can be wrong about a worker that is only slow, so the rules:

* **Claim once**: a worker starts a row with one conditional UPDATE (``status = 'queued'`` ->
  ``running``, a new random ``lease``). Two deliveries of the same task cannot both win.
* **Heartbeat**: while it works, the owner refreshes ``heartbeat_at`` every HEARTBEAT_EVERY
  seconds from a background thread (only while it still holds the lease and the row is running).
* **Alive** means ``heartbeat_at`` (or ``started_at`` before the first beat) is within
  LEASE_TIMEOUT. A row is failed as stale only when it is not alive, checked inside the UPDATE.
* **Finish only as owner**: the result is written with ``WHERE status = 'running' AND lease = <own
  lease>``. A worker that lost its row (failed as stale meanwhile) writes nothing: the first final
  state stays. Every transition is a single UPDATE ... WHERE, so no read-then-write race is left.

The Celery hard limit (15 minutes) bounds a hung worker: once it is killed the heartbeat stops and
the row becomes stale LEASE_TIMEOUT later.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, update
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)

#: No sign of life for this long: the worker is gone. 6 missed heartbeats.
LEASE_TIMEOUT = timedelta(minutes=3)
#: Seconds between heartbeats.
HEARTBEAT_EVERY = 30.0


def now() -> datetime:
    return datetime.now(timezone.utc)


def last_sign_of_life(row: Any) -> datetime | None:
    return row.heartbeat_at or row.started_at


def is_alive(row: Any, at: datetime | None = None) -> bool:
    seen = last_sign_of_life(row)
    return seen is not None and (at or now()) - seen <= LEASE_TIMEOUT


def not_alive(model: Any, at: datetime | None = None) -> ColumnElement[bool]:
    """SQL: the row shows no sign of life within LEASE_TIMEOUT (or never showed one)."""
    seen = func.coalesce(model.heartbeat_at, model.started_at)
    return or_(seen.is_(None), seen < (at or now()) - LEASE_TIMEOUT)


def transition(db: Session, row: Any, where: Iterable[ColumnElement[bool]], values: dict[str, Any]) -> bool:
    """One conditional UPDATE of ``row`` by id; commits and reloads it. True if it changed."""
    model = type(row)
    result = db.execute(update(model).where(and_(model.id == row.id, *where)).values(**values)
                        .execution_options(synchronize_session=False))
    db.commit()
    db.refresh(row)
    return result.rowcount == 1


def claim(db: Session, row: Any) -> uuid.UUID | None:
    """queued -> running for this worker. The new lease, or None if someone else got there first."""
    model, lease, at = type(row), uuid.uuid4(), now()
    won = transition(db, row, [model.status == "queued"],
                     {"status": "running", "lease": lease, "started_at": at, "heartbeat_at": at})
    return lease if won else None


class Heartbeat:
    """``with Heartbeat(Model, row_id, lease, sessions):`` refreshes heartbeat_at in the background.

    ``lost`` turns True once the row is no longer this worker's (failed as stale, or finished)."""

    def __init__(self, model: Any, row_id: uuid.UUID, lease: uuid.UUID, sessions: Callable[[], Session],
                 every: float | None = None):
        self.model, self.row_id, self.lease, self.sessions = model, row_id, lease, sessions
        self.every = HEARTBEAT_EVERY if every is None else every
        self.lost = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"heartbeat-{row_id}", daemon=True)

    def beat(self) -> bool:
        m = self.model
        try:
            with self.sessions() as db:
                result = db.execute(update(m).where(m.id == self.row_id, m.lease == self.lease, m.status == "running")
                                    .values(heartbeat_at=now()).execution_options(synchronize_session=False))
                db.commit()
        except Exception as exc:  # noqa: BLE001 - a missed beat is not fatal; the next one may succeed
            log.warning("heartbeat for %s failed: %s", self.row_id, type(exc).__name__)
            return False
        if result.rowcount != 1:
            self.lost = True
        return not self.lost

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            if not self.beat():
                if self.lost:
                    return

    def __enter__(self) -> Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
