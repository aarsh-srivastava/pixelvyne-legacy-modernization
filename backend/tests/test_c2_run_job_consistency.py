"""C2 (15 Dec): a run or fix check is the source of truth; its job row only mirrors it.

Before: the run's final state was committed, then its job was written in a second transaction. If
that write failed, the error escaped the worker (Celery does not retry it), the "run failed" alert
was skipped, the job said "running" for ever and GET /runs showed a completed run at 31%. Nothing
repaired it: mark_if_stale only looks at runs still queued or running.

Now job writes are best-effort (job_tracking.sync_job), the alert comes first, the run's own status
decides the stage and percent shown for a finished run, and a job left behind is brought into step
when it is read (job_tracking.reconcile), without touching the run.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

psycopg = pytest.importorskip("psycopg")

from app.database.models import FixVerificationRecord, Job, MigrationRunRecord  # noqa: E402
from app.orchestration import fix_runs, job_tracking, migration_runs  # noqa: E402
from tests.test_fix_api import EXPERT_FIX, ORG_CHART, _repair, fix_queue  # noqa: E402,F401 - fixture
from tests.test_migration_runs import api, app_db, fake_engine, new_project, run_queued  # noqa: E402,F401


class DatabaseGone(ConnectionError):
    pass


def _failing_job_writes(monkeypatch, *, when):
    """job_tracking.update_job raises for the writes ``when`` selects; the others go through."""
    real = job_tracking.update_job
    failed: list[dict] = []

    def flaky(job_id, **fields):
        if when(fields):
            failed.append(fields)
            raise DatabaseGone("app-db went away")
        return real(job_id, **fields)
    monkeypatch.setattr(job_tracking, "update_job", flaky)
    for module in (migration_runs, fix_runs):          # wherever a module holds its own reference to it
        if hasattr(module, "update_job"):
            monkeypatch.setattr(module, "update_job", flaky)
    return failed


def _alerts(monkeypatch):
    from app import observability

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(observability, "alert", lambda kind, text, **f: sent.append((kind, text)) or False)
    return sent


def _start(api) -> dict:
    project = new_project(api, {"a.sql": "-- a"})
    return api.post(f"/api/v1/projects/{project}/runs").json()


def _rows(app_db, run_id):
    session, _ = app_db
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(run_id))
        return run, db.get(Job, run.job_id)


FINAL = lambda fields: fields.get("status") in ("succeeded", "failed")  # noqa: E731


# ------------------------------------------------------------------ runs

def test_a_failed_final_job_write_never_fails_the_worker_and_is_repaired_when_read(api, app_db, monkeypatch):
    started = _start(api)
    failed = _failing_job_writes(monkeypatch, when=FINAL)
    assert run_queued(api, started["run_id"], fake_engine()) == "completed"        # no exception escapes
    assert failed, "the final job write was attempted"
    run, job = _rows(app_db, started["run_id"])
    assert run.status == "completed" and job.status == "running"                    # the mismatch, as stored

    shown = api.get(f"/api/v1/runs/{started['run_id']}").json()
    assert (shown["status"], shown["stage"], shown["progress"]) == ("completed", "done", 100)
    got = api.get(f"/api/v1/jobs/{started['job_id']}").json()
    assert (got["status"], got["stage"], got["progress"]) == ("succeeded", "done", 100)
    assert got["result"] == migration_runs.summary(run.result) and got["error"] is None
    run_after, job_after = _rows(app_db, started["run_id"])
    assert job_after.status == "succeeded"                                           # repaired, once
    assert run_after.result == run.result and run_after.finished_at == run.finished_at   # run untouched


def test_a_failed_run_still_alerts_when_its_job_cannot_be_written(api, app_db, monkeypatch):
    from app.orchestration.live_engine import LiveRunRefused

    started = _start(api)
    _failing_job_writes(monkeypatch, when=FINAL)
    alerts = _alerts(monkeypatch)
    assert run_queued(api, started["run_id"], fake_engine(raises=LiveRunRefused("PV_ORACLE_NON_PRODUCTION is not set"))) \
        == "failed"
    assert alerts == [("run failed", "PV_ORACLE_NON_PRODUCTION is not set")]
    got = api.get(f"/api/v1/jobs/{started['job_id']}").json()
    assert (got["status"], got["stage"], got["error"]) == ("failed", "stopped", "PV_ORACLE_NON_PRODUCTION is not set")
    shown = api.get(f"/api/v1/runs/{started['run_id']}").json()
    assert (shown["status"], shown["stage"]) == ("failed", "stopped")


def test_a_failed_progress_write_never_fails_the_run(api, app_db, monkeypatch):
    started = _start(api)
    _failing_job_writes(monkeypatch, when=lambda f: "status" not in f)              # every progress write
    assert run_queued(api, started["run_id"], fake_engine()) == "completed"
    run, job = _rows(app_db, started["run_id"])
    assert run.status == "completed" and job.status == "succeeded" and job.progress == 100


def test_a_failed_starting_write_never_stops_the_run(api, app_db, monkeypatch):
    started = _start(api)
    _failing_job_writes(monkeypatch, when=lambda f: f.get("status") == "running")
    assert run_queued(api, started["run_id"], fake_engine()) == "completed"
    assert _rows(app_db, started["run_id"])[1].status == "succeeded"


def test_the_job_list_brings_jobs_into_step(api, app_db, monkeypatch):
    started = _start(api)
    _failing_job_writes(monkeypatch, when=FINAL)
    run_queued(api, started["run_id"], fake_engine())
    monkeypatch.undo()
    listed = {j["id"]: j for j in api.get("/api/v1/jobs").json()}
    assert listed[started["job_id"]]["status"] == "succeeded"


def test_a_stale_run_read_through_its_job_is_failed_with_its_job(api, app_db):
    """Reading a job whose run's worker died fails both (mark_if_stale), never "running" for ever."""
    session, _ = app_db
    started = _start(api)
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(started["run_id"]))
        run.created_at = run.created_at - migration_runs.STALE_AFTER - timedelta(minutes=1)
        db.commit()
    got = api.get(f"/api/v1/jobs/{started['job_id']}").json()
    assert (got["status"], got["stage"]) == ("failed", "stopped")
    run, _ = _rows(app_db, started["run_id"])
    assert run.status == "failed" and run.error == migration_runs.STALE_MESSAGE.format(status="queued")


def test_an_open_run_leaves_its_job_alone(api, app_db):
    started = _start(api)
    session, _ = app_db
    with session() as db:
        job = db.get(Job, uuid.UUID(started["job_id"]))
        assert job_tracking.reconcile(db, job) is False and job.status == "queued"


def test_finished_and_unrelated_jobs_are_never_rewritten(api, app_db):
    session, _ = app_db
    started = _start(api)
    run_queued(api, started["run_id"], fake_engine())
    with session() as db:
        finished = db.get(Job, uuid.UUID(started["job_id"]))
        finished.stage = "kept as written"
        ping = Job(kind="ping", status="running", progress=5)
        orphan = Job(kind="migrate", status="running", progress=5)                    # no run points at it
        db.add_all([ping, orphan])
        db.commit()
        assert not job_tracking.reconcile(db, finished) and finished.stage == "kept as written"
        assert not job_tracking.reconcile(db, ping) and ping.status == "running"
        assert not job_tracking.reconcile(db, orphan) and orphan.status == "running"


def test_the_repaired_job_is_masked(api, app_db, monkeypatch):
    from app.orchestration.live_engine import LiveRunRefused

    secret = "RepairedPw_8842"
    started = _start(api)
    _failing_job_writes(monkeypatch, when=FINAL)
    migration_runs.execute_run(started["run_id"], fake_engine(raises=LiveRunRefused(f"postgresql://u:{secret}@h/x")),
                               admin_url=f"postgresql://adm:{secret}@localhost/x", pv_env="development")
    assert secret not in api.get(f"/api/v1/jobs/{started['job_id']}").text
    assert secret not in api.get(f"/api/v1/runs/{started['run_id']}").text


def test_sync_job_reports_and_swallows_a_failure(monkeypatch, caplog):
    def broken(job_id, **fields):
        raise DatabaseGone("password=hunter2abc at db")
    monkeypatch.setattr(job_tracking, "update_job", broken)
    assert job_tracking.sync_job(uuid.uuid4(), stage="x") is False
    assert job_tracking.sync_job(None, stage="x") is False
    assert "DatabaseGone" in caplog.text and "hunter2abc" not in caplog.text


# ------------------------------------------------------------------ fix checks

def _fix(api, app_db) -> tuple[str, uuid.UUID]:
    run_id = _start(api)["run_id"]
    migration_runs.execute_run(run_id, fake_engine(), admin_url="postgresql://unused@localhost/x", pv_env="development")
    fix_id = api.post(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes", json={"code": EXPERT_FIX}).json()["id"]
    session, _ = app_db
    with session() as db:
        return fix_id, db.get(FixVerificationRecord, uuid.UUID(fix_id)).job_id


def test_a_fix_check_whose_job_cannot_be_written_still_finishes_and_is_repaired(api, app_db, fix_queue, monkeypatch):
    from types import SimpleNamespace

    from app.contracts import TicketStatus

    fix_id, job_id = _fix(api, app_db)
    _failing_job_writes(monkeypatch, when=lambda f: True)                            # every job write
    verify = lambda sources, **kw: SimpleNamespace(status=TicketStatus.VERIFIED, reason="ok",  # noqa: E731
                                                   fix=_repair(failed=0), retested=[])
    assert fix_runs.execute_fix(fix_id, verify, admin_url="x", pv_env="development") == "done"
    monkeypatch.undo()
    got = api.get(f"/api/v1/jobs/{job_id}").json()
    assert (got["status"], got["stage"], got["progress"]) == ("succeeded", "done", 100)
    assert api.get(f"/api/v1/fixes/{fix_id}").json()["verdict"] == "verified"


def test_a_failed_fix_check_alerts_and_its_job_is_repaired(api, app_db, fix_queue, monkeypatch):
    fix_id, job_id = _fix(api, app_db)
    _failing_job_writes(monkeypatch, when=lambda f: True)
    alerts = _alerts(monkeypatch)

    def verify(sources, **kw):
        raise RuntimeError("deployer went away")
    assert fix_runs.execute_fix(fix_id, verify, admin_url="x", pv_env="development") == "failed"
    assert [k for k, _ in alerts] == ["fix check failed"]
    monkeypatch.undo()
    got = api.get(f"/api/v1/jobs/{job_id}").json()
    assert (got["status"], got["stage"]) == ("failed", "stopped") and got["error"]


def test_a_failed_repair_never_fails_the_read(api, app_db, monkeypatch, caplog):
    started = _start(api)
    _failing_job_writes(monkeypatch, when=FINAL)
    run_queued(api, started["run_id"], fake_engine())
    monkeypatch.undo()

    def broken(*args, **kwargs):
        raise DatabaseGone("app-db went away")
    monkeypatch.setattr(job_tracking, "final_fields", broken)
    got = api.get(f"/api/v1/jobs/{started['job_id']}")
    assert got.status_code == 200 and got.json()["status"] == "running"              # shown as stored
    shown = api.get(f"/api/v1/runs/{started['run_id']}").json()
    assert (shown["status"], shown["stage"], shown["progress"]) == ("completed", "done", 100)
    assert "could not be brought into step (DatabaseGone)" in caplog.text
