"""Races between a slow worker, a redelivered task, the stale check and a late result (Aarsh, 30 Nov).

Real threads against a throwaway PostgreSQL, with the lease timings shrunk (LEASE_TIMEOUT 0.6 s,
a heartbeat every 0.1 s) so a "slow" worker is one that outlives the timeout while still beating.
What must hold:

1. a slow worker that keeps beating is never failed: not by the stale check, not by a
   redelivered task, however long it has been running (also past the 20-minute queue limit);
2. a worker whose run was failed meanwhile cannot overwrite the failure with a late result
   (completed or failed), and its job is not turned "succeeded";
3. two deliveries of one queued task: exactly one claims it, the engine runs once;
4. the same three rules for fix checks.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import timedelta

import pytest

from app.database.models import FixVerificationRecord, Job, MigrationRunRecord
from app.orchestration import fix_runs, leases, migration_runs
from tests.test_migration_runs import api, app_db, fake_engine, new_project, sample_run  # noqa: F401 - fixtures

UNUSED = "postgresql://unused@localhost/x"


@pytest.fixture
def quick_leases(monkeypatch):
    monkeypatch.setattr(leases, "LEASE_TIMEOUT", timedelta(seconds=0.6))
    monkeypatch.setattr(leases, "HEARTBEAT_EVERY", 0.1)


class GatedEngine:
    """An engine that signals when it starts and returns (or raises) only when released."""

    def __init__(self, raises: Exception | None = None):
        self.started, self.release, self.calls, self.raises = threading.Event(), threading.Event(), 0, raises

    def __call__(self, sources, *, admin_url, pv_env, run_id, progress=None):
        self.calls += 1
        self.started.set()
        assert self.release.wait(10), "the test never released the engine"
        if self.raises is not None:
            raise self.raises
        return sample_run(run_id)


def _start_in_thread(run_id: str, engine) -> tuple[threading.Thread, dict]:
    out: dict = {}
    thread = threading.Thread(target=lambda: out.update(status=migration_runs.execute_run(
        run_id, engine, admin_url=UNUSED, pv_env="development")))
    thread.start()
    assert engine.started.wait(10)
    return thread, out


def _queued_run(api) -> str:
    return api.post(f"/api/v1/projects/{new_project(api, {'a.sql': '-- a'})}/runs").json()["run_id"]


def _row(session, model, row_id):
    with session() as db:
        return db.get(model, uuid.UUID(str(row_id)))


# ------------------------------------------------------------------ 1. a slow, healthy worker

def test_a_slow_worker_that_keeps_beating_is_never_failed(api, app_db, quick_leases):
    session, _ = app_db
    run_id = _queued_run(api)
    engine = GatedEngine()
    thread, out = _start_in_thread(run_id, engine)
    time.sleep(1.5)                                     # 2.5x the lease timeout, still beating
    assert api.get(f"/api/v1/runs/{run_id}").json()["status"] == "running"
    other = GatedEngine()
    assert migration_runs.execute_run(run_id, other, admin_url=UNUSED, pv_env="development") == "running"
    assert other.calls == 0                             # the redelivery did not run it again
    assert _row(session, MigrationRunRecord, run_id).status == "running"
    engine.release.set()
    thread.join(10)
    assert out["status"] == "completed" and engine.calls == 1
    row = _row(session, MigrationRunRecord, run_id)
    assert row.status == "completed" and row.result is not None and row.error is None


def test_running_for_longer_than_the_queue_limit_is_fine_while_beating(api, app_db):
    session, _ = app_db
    run_id = _queued_run(api)
    with session() as db:
        row = db.get(MigrationRunRecord, uuid.UUID(run_id))
        row.status, row.lease = "running", uuid.uuid4()
        row.started_at = leases.now() - migration_runs.STALE_AFTER - timedelta(hours=1)
        row.heartbeat_at = leases.now()
        db.commit()
    assert api.get(f"/api/v1/runs/{run_id}").json()["status"] == "running"
    assert [r["status"] for r in api.get(f"/api/v1/projects/{row.project_id}/runs").json()] == ["running"]


# ------------------------------------------------------------------ 2. a late result after a stale failure

@pytest.mark.parametrize("late", ["completed", "failed"])
def test_a_late_result_never_overwrites_a_stale_failure(api, app_db, monkeypatch, late):
    session, _ = app_db
    monkeypatch.setattr(leases, "LEASE_TIMEOUT", timedelta(seconds=0.3))
    monkeypatch.setattr(leases, "HEARTBEAT_EVERY", 60.0)       # the worker stops beating (e.g. paused)
    run_id = _queued_run(api)
    engine = GatedEngine(raises=RuntimeError("late boom") if late == "failed" else None)
    thread, out = _start_in_thread(run_id, engine)
    time.sleep(0.5)
    stale = api.get(f"/api/v1/runs/{run_id}").json()
    assert stale["status"] == "failed" and stale["error"].startswith("The worker stopped")
    engine.release.set()                                # now the worker comes back with its result
    thread.join(10)
    assert out["status"] == "failed"
    row = _row(session, MigrationRunRecord, run_id)
    assert row.status == "failed" and row.error == stale["error"] and row.result is None
    assert row.finished_at is not None
    job = _row(session, Job, row.job_id)
    assert job.status == "failed" and job.result is None       # never turned "succeeded"


def test_a_redelivery_fails_a_run_whose_worker_stopped_beating(api, app_db):
    session, _ = app_db
    run_id = _queued_run(api)
    with session() as db:
        row = db.get(MigrationRunRecord, uuid.UUID(run_id))
        old = leases.now() - leases.LEASE_TIMEOUT - timedelta(seconds=5)
        row.status, row.lease, row.started_at, row.heartbeat_at = "running", uuid.uuid4(), old, old
        db.commit()
    engine = GatedEngine()
    assert migration_runs.execute_run(run_id, engine, admin_url=UNUSED, pv_env="development") == "failed"
    assert engine.calls == 0
    assert _row(session, MigrationRunRecord, run_id).error == migration_runs.REDELIVERED_MESSAGE


def test_a_heartbeat_stops_once_the_run_is_no_longer_its_own(app_db, api):
    session, _ = app_db
    run_id = _queued_run(api)
    with session() as db:
        row = db.get(MigrationRunRecord, uuid.UUID(run_id))
        lease = leases.claim(db, row)
        assert lease is not None
        beat = leases.Heartbeat(MigrationRunRecord, row.id, lease, session, every=60)
        assert beat.beat() and not beat.lost
        row.status = "failed"                           # failed by someone else
        db.commit()
        assert not beat.beat() and beat.lost
        assert not leases.Heartbeat(MigrationRunRecord, row.id, uuid.uuid4(), session).beat()   # a foreign lease


# ------------------------------------------------------------------ 3. two deliveries at once

def test_two_deliveries_of_one_queued_run_claim_it_once(api, app_db):
    session, _ = app_db
    run_id = _queued_run(api)
    first, second = session(), session()
    try:
        a = first.get(MigrationRunRecord, uuid.UUID(run_id))
        b = second.get(MigrationRunRecord, uuid.UUID(run_id))
        assert a.status == b.status == "queued"         # both read "queued" before either wrote
        won = [leases.claim(first, a), leases.claim(second, b)]
    finally:
        first.close()
        second.close()
    assert sum(lease is not None for lease in won) == 1


def test_two_concurrent_workers_run_the_engine_once(api, app_db):
    session, _ = app_db
    run_id = _queued_run(api)
    calls, gate = [], threading.Barrier(2)

    def engine(sources, **kw):
        calls.append(1)
        return sample_run()

    results: list[str] = []

    def worker():
        gate.wait()
        results.append(migration_runs.execute_run(run_id, engine, admin_url=UNUSED, pv_env="development"))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(calls) == 1 and "completed" in results
    assert _row(session, MigrationRunRecord, run_id).status == "completed"


# ------------------------------------------------------------------ 4. the same rules for fix checks

def _queued_fix(api, session) -> str:
    run_id = _queued_run(api)
    migration_runs.execute_run(run_id, fake_engine(), admin_url=UNUSED, pv_env="development")
    from app.orchestration import tasks

    original = tasks.verify_fix.apply_async
    tasks.verify_fix.apply_async = lambda args, task_id: None
    try:
        fix = api.post(f"/api/v1/runs/{run_id}/tickets/view:legacy.org_chart/fixes", json={"code": "select 1"})
    finally:
        tasks.verify_fix.apply_async = original
    assert fix.status_code == 202, fix.text
    return fix.json()["id"]


class GatedVerify:
    def __init__(self):
        self.started, self.release, self.calls = threading.Event(), threading.Event(), 0

    def __call__(self, sources, **kw):
        from types import SimpleNamespace

        from app.contracts import TicketStatus

        self.calls += 1
        self.started.set()
        assert self.release.wait(10)
        return SimpleNamespace(status=TicketStatus.STILL_NEEDS_INTERVENTION, reason="checked", fix=None,
                               retested=[])


def test_a_slow_fix_check_is_left_alone_and_a_late_one_cannot_overwrite(api, app_db, monkeypatch):
    session, _ = app_db
    monkeypatch.setattr(leases, "LEASE_TIMEOUT", timedelta(seconds=0.6))
    monkeypatch.setattr(leases, "HEARTBEAT_EVERY", 0.1)
    fix_id = _queued_fix(api, session)
    verify = GatedVerify()
    out: dict = {}
    thread = threading.Thread(target=lambda: out.update(status=fix_runs.execute_fix(fix_id, verify, admin_url="x",
                                                                                    pv_env="development")))
    thread.start()
    assert verify.started.wait(10)
    time.sleep(1.2)                                                     # slow but beating
    assert api.get(f"/api/v1/fixes/{fix_id}").json()["status"] == "running"
    other = GatedVerify()
    assert fix_runs.execute_fix(fix_id, other, admin_url="x", pv_env="development") == "running"
    assert other.calls == 0
    monkeypatch.setattr(leases, "HEARTBEAT_EVERY", 60.0)                # has no effect on the running thread
    verify.release.set()
    thread.join(10)
    assert out["status"] == "done"

    fix2 = _queued_fix(api, session)                                    # now one that stops beating
    monkeypatch.setattr(leases, "LEASE_TIMEOUT", timedelta(seconds=0.3))
    verify2 = GatedVerify()
    thread = threading.Thread(target=lambda: out.update(late=fix_runs.execute_fix(fix2, verify2, admin_url="x",
                                                                                  pv_env="development")))
    thread.start()
    assert verify2.started.wait(10)
    time.sleep(0.5)
    stale = api.get(f"/api/v1/fixes/{fix2}").json()
    assert stale["status"] == "failed" and stale["verdict"] is None
    verify2.release.set()
    thread.join(10)
    row = _row(session, FixVerificationRecord, fix2)
    assert out["late"] == "failed" and row.status == "failed" and row.verdict is None   # no late verdict
    assert row.code is None
