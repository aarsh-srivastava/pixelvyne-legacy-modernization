"""A worker that dies around the commit: nobody knows whether the tables are there, and every page says so.

The worker is a process of its own, killed with SIGKILL, on a real PostgreSQL: no handler runs, as when the machine or
the container goes away. Only Oracle is a stand-in.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

from app.config import settings
from app.database.models import MigrationRunRecord
from app.orchestration import leases, migration_runs
from tests.test_live_schema_migrator import SOURCES, target  # noqa: F401 - fixture
from tests.test_migration_runs import api, app_db, new_project  # noqa: F401 - fixtures

BACKEND = Path(__file__).resolve().parents[1]


def _killed_run(api, app_db, target, when):
    session, url = app_db
    project = new_project(api, {s.name: s.text for s in SOURCES})
    started = api.post(f"/api/v1/projects/{project}/runs")
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    worker = subprocess.run([sys.executable, "-m", "tests.killed_worker", url, run_id, target.name, when], cwd=BACKEND,
                            env={**os.environ, "PV_ENV": "development"}, capture_output=True, text=True, timeout=60)
    assert worker.returncode == -signal.SIGKILL, worker.stderr[-2000:]
    with session() as db:                # as three minutes later: no sign of life from the worker
        row = db.get(MigrationRunRecord, uuid.UUID(run_id))
        assert row.status == "running"
        row.started_at = row.heartbeat_at = leases.now() - leases.LEASE_TIMEOUT - timedelta(seconds=5)
        db.commit()
    return project, run_id


@pytest.mark.parametrize("found_by", ["the page", "a redelivery"])
@pytest.mark.parametrize("when, relations", [("after", 10), ("before", 0)])
def test_db_a_worker_killed_around_the_commit_leaves_an_unknown_outcome(api, app_db, target, monkeypatch, when, relations,
                                                                        found_by):
    project, run_id = _killed_run(api, app_db, target, when)
    monkeypatch.setattr(settings, "PV_ENGINE", "live")          # the project above got its map as the demo gives it
    assert target.relations() == relations          # the same words must do for both: nobody can tell from the run
    if found_by == "a redelivery":
        def never(*_, **__):
            raise AssertionError("a killed run is never run again by itself")
        assert migration_runs.execute_run(run_id, never, admin_url="postgresql://u:u@127.0.0.1:1/x",
                                          pv_env="development") == "failed"
    run = api.get(f"/api/v1/runs/{run_id}").json()
    assert run["status"] == "failed" and run["result"] is None
    [listed] = api.get(f"/api/v1/projects/{project}/runs").json()
    report = api.get(f"/api/v1/runs/{run_id}/report")
    assert report.status_code == 200
    for text in (run["error"], listed["error"], report.text):
        assert migration_runs.OUTCOME_UNKNOWN in text
        assert "may already hold its tables" in text and "Look into the target before you start another run" in text
        assert "Nothing was kept" not in text and "could not be migrated" not in text
    assert api.get(f"/api/v1/runs/{run_id}/report?format=json").status_code == 409
    again = target.migrate()                        # and a run that did not look is refused, or starts on an empty target
    assert again.ok is (when == "before")
    if when == "after":
        assert "the target is not empty" in again.problems[0]


def test_the_demo_keeps_its_own_words(api, app_db):
    """Its target is thrown away with the run, so there is nothing to look into."""
    session, _ = app_db
    run_id = api.post(f"/api/v1/projects/{new_project(api, {'a.sql': '-- a'})}/runs").json()["run_id"]
    with session() as db:
        row = db.get(MigrationRunRecord, uuid.UUID(run_id))
        row.status, row.lease = "running", uuid.uuid4()
        row.started_at = row.heartbeat_at = leases.now() - leases.LEASE_TIMEOUT - timedelta(seconds=5)
        db.commit()
    error = api.get(f"/api/v1/runs/{run_id}").json()["error"]
    assert error == migration_runs.STALE_RUNNING_MESSAGE.format(minutes=3)
    assert api.get(f"/api/v1/runs/{run_id}/report").status_code == 409
