"""Migration runs end to end through the API, with a fake engine (sprint of 26 Nov, demo on 2 Dec).

Each test module gets a throwaway app database (as tests/target_pg.py does for the target): the
tables are created from the models, the Alembic revision is checked separately against the same
tables. The worker is not started: ``execute_run`` (the Celery task's body) is called directly,
and the queue is replaced by a list, so these tests need PostgreSQL but neither Redis nor Celery.

What they hold the code to (the five requirements agreed on 26 Nov):
A. the inputs are frozen when the run starts; B. one active run per project; C. the complete
MigrationRun JSON is stored and served unchanged; D. failures and lost workers end "failed", never
"running" for ever; E. the run id is not the Celery task id.
"""

from __future__ import annotations

import os
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.contracts import MigrationInputError, MigrationRun  # noqa: E402
from app.database import Base  # noqa: E402
from app.database.models import Job, MigrationRunRecord  # noqa: E402
from app.database.session import get_db  # noqa: E402
from app.orchestration import job_tracking, leases, migration_runs  # noqa: E402

ADMIN_URL = os.getenv("PV_TEST_ADMIN_URL", "postgresql://sandbox:sandbox@localhost:5433/postgres")
FIXTURE = Path(__file__).with_name("fixtures") / "migration_run_sample.json"
REPO = Path(__file__).resolve().parents[2]


def _with_db(url: str, name: str) -> str:
    from app.orchestration.demo_engine import with_database

    return with_database(url, name)


@pytest.fixture(scope="module")
def app_db():
    """A throwaway app database with the platform tables; SessionLocal points at it."""
    try:
        server = psycopg.connect(_with_db(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for app-db tests not reachable ({type(exc).__name__})")
    name = f"pv_appdb_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    url = _with_db(ADMIN_URL, name).replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    from app.orchestration import fix_runs

    saved = migration_runs.SessionLocal, job_tracking.SessionLocal, fix_runs.SessionLocal
    migration_runs.SessionLocal = job_tracking.SessionLocal = fix_runs.SessionLocal = session
    try:
        yield session, url
    finally:
        migration_runs.SessionLocal, job_tracking.SessionLocal, fix_runs.SessionLocal = saved
        engine.dispose()
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


@pytest.fixture
def api(app_db, monkeypatch):
    """The FastAPI app on the throwaway database; queued tasks are collected, not sent to Redis."""
    from app.main import app
    from app.orchestration import tasks

    session, _ = app_db
    queued: list[tuple[str, str]] = []

    def get_test_db():
        db = session()
        try:
            yield db
        finally:
            db.close()

    def apply_async(args, task_id):
        queued.append((args[0], task_id))

    app.dependency_overrides[get_db] = get_test_db
    monkeypatch.setattr(tasks.migrate, "apply_async", apply_async)
    client = TestClient(app)
    client.queued = queued
    try:
        yield client
    finally:
        app.dependency_overrides.clear()


def sample_run(run_id: str | None = None) -> MigrationRun:
    """The committed sample run (contract 0.8). Its own run_id is kept: ticket ids are built from it."""
    return MigrationRun.model_validate_json(FIXTURE.read_text(encoding="utf-8"))


def fake_engine(seen: list | None = None, *, raises: Exception | None = None):
    def engine(sources, *, admin_url, pv_env, run_id, progress=None):
        if seen is not None:
            seen.append([(s.name, s.text) for s in sources])
        if progress is not None:
            from app.contracts import Stage

            progress.update(Stage.OBJECTS, "calc_bonus", 2, 8)
        if raises is not None:
            raise raises
        return sample_run(run_id)
    return engine


def new_project(api, files: dict[str, str] | None = None) -> str:
    project = api.post("/api/v1/projects", json={"name": f"demo {uuid.uuid4().hex[:6]}"}).json()
    if files:
        upload = [("files", (path, text.encode(), "text/plain")) for path, text in files.items()]
        assert api.post(f"/api/v1/projects/{project['id']}/files", files=upload).status_code in (200, 201)
    return project["id"]


def run_queued(api, run_id: str, engine) -> str:
    return migration_runs.execute_run(run_id, engine, admin_url="postgresql://unused@localhost/x",
                                      pv_env="development")


# ------------------------------------------------------------------ the happy path

def test_start_follow_and_download_a_run(api):
    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);", "b.sql": "-- b"})
    started = api.post(f"/api/v1/projects/{project}/runs")
    assert started.status_code == 202
    body = started.json()
    run_id, job_id = body["run_id"], body["job_id"]
    assert body["status"] == "queued" and run_id != job_id                       # E: two different ids
    assert api.queued == [(run_id, job_id)]                                     # the task id is the job id

    queued = api.get(f"/api/v1/runs/{run_id}").json()
    assert queued["status"] == "queued" and queued["result"] is None
    assert [i["path"] for i in queued["inputs"]] == ["a.sql", "b.sql"] and "content" not in queued["inputs"][0]

    assert run_queued(api, run_id, fake_engine()) == "completed"
    done = api.get(f"/api/v1/runs/{run_id}").json()
    assert done["status"] == "completed" and done["error"] is None
    assert done["started_at"] and done["finished_at"] and done["progress"] == 100
    expected = sample_run().model_dump(mode="json")
    assert done["result"] == expected                                             # C: whole and unchanged
    assert done["contract_version"] == expected["contract_version"]
    assert done["summary"] == {"outcome": expected["status"], "objects": expected["metrics"]["objects"],
                               "tickets": len(expected["tickets"]), "problems": len(expected["problems"])}

    listed = api.get(f"/api/v1/projects/{project}/runs").json()
    assert [r["id"] for r in listed] == [run_id] and listed[0]["summary"] == done["summary"]

    as_json = api.get(f"/api/v1/runs/{run_id}/report?format=json")
    assert as_json.status_code == 200 and as_json.json() == expected
    assert as_json.headers["content-disposition"] == f'attachment; filename="pixelvyne-run-{run_id}.json"'
    as_html = api.get(f"/api/v1/runs/{run_id}/report")
    assert as_html.status_code == 200 and as_html.headers["content-type"].startswith("text/html")
    assert "attachment" in as_html.headers["content-disposition"] and "<html" in as_html.text.lower()


def test_runs_of_other_contract_versions_stay_readable_or_say_why_not(api, app_db):
    """0.8 is still read, unchanged; another version answers 409 for the HTML, and its JSON still downloads."""
    session, _ = app_db
    project = new_project(api, {"a.sql": "-- a"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    assert run_queued(api, run_id, fake_engine()) == "completed"
    for version, code in (("0.8", 200), ("0.9", 200), ("0.10", 200), ("0.11", 200), ("0.12", 409)):
        with session() as db:
            record = db.get(MigrationRunRecord, uuid.UUID(run_id))
            record.result = stored = {**record.result, "contract_version": version}
            db.commit()
        page = api.get(f"/api/v1/runs/{run_id}/report")
        assert page.status_code == code, page.text
        if code == 409:
            assert "was written for contract 0.12" in page.json()["detail"]
        else:
            assert f"Contract {version}." in page.text
        assert api.get(f"/api/v1/runs/{run_id}/report?format=json").json() == stored
        assert api.get(f"/api/v1/runs/{run_id}").json()["result"] == stored


def test_progress_is_written_to_the_job_while_the_engine_runs(api, app_db):
    session, _ = app_db
    project = new_project(api, {"a.sql": "-- a"})
    body = api.post(f"/api/v1/projects/{project}/runs").json()
    stages = []

    def engine(sources, *, admin_url, pv_env, run_id, progress=None):
        from app.contracts import Stage

        progress.update(Stage.OBJECTS, "apply_raise", 3, 8)
        with session() as db:
            job = db.get(Job, uuid.UUID(body["job_id"]))
            stages.append((job.status, job.stage, job.progress))
        return sample_run(run_id)

    run_queued(api, body["run_id"], engine)
    assert stages == [("running", "migrating apply_raise (4 of 8)", 10 + int(85 * 3 / 8))]


# ------------------------------------------------------------------ A: frozen inputs

def test_a_file_uploaded_after_the_start_does_not_change_the_run(api):
    project = new_project(api, {"a.sql": "-- version 1"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    upload = [("files", ("a.sql", b"-- version 2", "text/plain")), ("files", ("c.sql", b"-- new", "text/plain"))]
    api.post(f"/api/v1/projects/{project}/files", files=upload)
    seen: list = []
    run_queued(api, run_id, fake_engine(seen))
    assert seen == [[("a.sql", "-- version 1")]]
    assert [i["path"] for i in api.get(f"/api/v1/runs/{run_id}").json()["inputs"]] == ["a.sql"]


# ------------------------------------------------------------------ B: one active run

def test_a_second_run_is_refused_while_one_is_queued_or_running_then_allowed(api, app_db):
    session, _ = app_db
    project = new_project(api, {"a.sql": "-- a"})
    first = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    again = api.post(f"/api/v1/projects/{project}/runs")
    assert again.status_code == 409 and first in again.json()["detail"]
    with session() as db:   # running (with a live worker) counts as active too
        row = db.get(MigrationRunRecord, uuid.UUID(first))
        row.status, row.started_at = "running", leases.now()
        db.commit()
    assert api.post(f"/api/v1/projects/{project}/runs").status_code == 409
    with session() as db:
        db.get(MigrationRunRecord, uuid.UUID(first)).status = "queued"
        db.commit()
    run_queued(api, first, fake_engine())
    assert api.post(f"/api/v1/projects/{project}/runs").status_code == 202   # finished: a new run may start


def test_the_database_itself_refuses_two_active_runs(app_db):
    """The partial unique index holds even when two requests race past the API's own check."""
    from sqlalchemy.exc import IntegrityError

    from app.database.models import Project

    session, _ = app_db
    with session() as db:
        project = Project(name="race")
        db.add(project)
        db.flush()
        db.add_all([MigrationRunRecord(project_id=project.id, status="queued", inputs=[]),
                    MigrationRunRecord(project_id=project.id, status="running", inputs=[])])
        with pytest.raises(IntegrityError, match="uq_migration_runs_one_active"):
            db.commit()


def test_a_run_needs_files_and_a_project(api):
    empty = new_project(api)
    refused = api.post(f"/api/v1/projects/{empty}/runs")
    assert refused.status_code == 422 and "Upload" in refused.json()["detail"]
    assert api.post(f"/api/v1/projects/{uuid.uuid4()}/runs").status_code == 404
    assert api.get(f"/api/v1/runs/{uuid.uuid4()}").status_code == 404
    assert api.get(f"/api/v1/projects/{uuid.uuid4()}/runs").status_code == 404


# ------------------------------------------------------------------ D: failures end failed

def test_an_engine_crash_ends_failed_with_the_type_only(api):
    project = new_project(api, {"a.sql": "-- a"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    secret = "host=db.internal user=admin password=hunter2"
    assert run_queued(api, run_id, fake_engine(raises=ConnectionError(secret))) == "failed"
    run = api.get(f"/api/v1/runs/{run_id}").json()
    assert run["status"] == "failed" and run["result"] is None and run["finished_at"]
    assert run["error"] == "The run stopped unexpectedly (ConnectionError). Nothing was kept; start a new run."
    assert "hunter2" not in api.get(f"/api/v1/runs/{run_id}").text
    assert api.get(f"/api/v1/runs/{run_id}/report").status_code == 409


def test_a_crash_of_a_live_run_does_not_say_that_nothing_was_kept(api, monkeypatch):
    """Converted code may already be in a real target, also in one that somebody prepared."""
    from app.config import settings

    project = new_project(api, {"a.sql": "-- a"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    monkeypatch.setattr(settings, "PV_ENGINE", "live")
    assert run_queued(api, run_id, fake_engine(raises=ConnectionError("password=hunter2"))) == "failed"
    error = api.get(f"/api/v1/runs/{run_id}").json()["error"]
    assert error.startswith(f"{migration_runs.OUTCOME_UNKNOWN}: it stopped unexpectedly (ConnectionError). The target may already hold")
    assert "Nothing was kept" not in error and "hunter2" not in error
    assert "Look into the target" in api.get(f"/api/v1/runs/{run_id}/report").text


def test_unusable_input_ends_failed_with_its_message(api):
    project = new_project(api, {"a.sql": "-- a"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    message = "f is defined in a.sql and b.sql; keep one"
    run_queued(api, run_id, fake_engine(raises=MigrationInputError(message)))
    assert api.get(f"/api/v1/runs/{run_id}").json()["error"] == f"The input cannot be migrated: {message}"


def test_a_redelivered_task_never_runs_the_migration_twice(api, app_db):
    session, _ = app_db
    project = new_project(api, {"a.sql": "-- a"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    with session() as db:   # the worker died mid-run; Celery (acks_late) delivers the task again
        db.get(MigrationRunRecord, uuid.UUID(run_id)).status = "running"
        db.commit()
    seen: list = []
    assert run_queued(api, run_id, fake_engine(seen)) == "failed"
    assert seen == []                                                      # the engine was not called
    assert api.get(f"/api/v1/runs/{run_id}").json()["error"] == migration_runs.REDELIVERED_MESSAGE
    assert run_queued(api, run_id, fake_engine(seen)) == "failed" and seen == []   # finished: left alone


@pytest.mark.parametrize("state", ["queued", "running"])
def test_a_run_whose_worker_is_gone_is_reported_failed_not_running_for_ever(api, app_db, state):
    session, _ = app_db
    project = new_project(api, {"a.sql": "-- a"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(run_id))
        old = run.created_at - migration_runs.STALE_AFTER - timedelta(minutes=1)
        run.status, run.created_at, run.started_at = state, old, old if state == "running" else None
        run.heartbeat_at = old if state == "running" else None
        db.commit()
    got = api.get(f"/api/v1/runs/{run_id}").json()
    expected = migration_runs.STALE_MESSAGE.format(status=state) if state == "queued" else \
        migration_runs.STALE_RUNNING_MESSAGE.format(minutes=3)
    assert got["status"] == "failed" and got["error"] == expected
    assert api.post(f"/api/v1/projects/{project}/runs").status_code == 202   # and the project is free again


def test_a_recent_run_is_not_marked_stale(api):
    project = new_project(api, {"a.sql": "-- a"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    assert api.get(f"/api/v1/runs/{run_id}").json()["status"] == "queued"


def test_a_run_that_cannot_be_queued_does_not_stay_queued(api, monkeypatch):
    from app.orchestration import tasks

    def broker_down(args, task_id):
        raise ConnectionError("redis down")

    monkeypatch.setattr(tasks.migrate, "apply_async", broker_down)
    project = new_project(api, {"a.sql": "-- a"})
    refused = api.post(f"/api/v1/projects/{project}/runs")
    assert refused.status_code == 503
    listed = api.get(f"/api/v1/projects/{project}/runs").json()
    assert [r["status"] for r in listed] == ["failed"] and "could not be queued" in listed[0]["error"]


def test_the_demo_engine_refuses_outside_development():
    from app.orchestration.demo_engine import DemoModeRefused, run_demo_migration

    for env in (None, "pilot", "production"):
        with pytest.raises(DemoModeRefused):
            run_demo_migration([], admin_url="postgresql://x@localhost/y", pv_env=env, run_id="pv-x")


# ------------------------------------------------------------------ schema and sample target

def test_the_alembic_revision_creates_the_same_table(app_db, monkeypatch, tmp_path):
    """0002 upgrades a database created by 0001 to the same migration_runs table the model has."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    from app.config import settings

    server = psycopg.connect(_with_db(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    name = f"pv_alembic_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    url = _with_db(ADMIN_URL, name).replace("postgresql://", "postgresql+psycopg://", 1)
    try:
        monkeypatch.setattr(settings, "APP_DATABASE_URL", url)
        backend = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend / "alembic"))
        command.upgrade(cfg, "head")
        engine = create_engine(url)
        columns = {c["name"] for c in inspect(engine).get_columns("migration_runs")}
        indexes = {i["name"]: i for i in inspect(engine).get_indexes("migration_runs")}
        from app.database.models import Base

        for table in Base.metadata.sorted_tables:   # every model table, as Alembic made it (0003 too)
            made = {c["name"] for c in inspect(engine).get_columns(table.name)}
            assert made == set(table.c.keys()), table.name
        engine.dispose()
        assert columns == set(MigrationRunRecord.__table__.c.keys())
        assert indexes["uq_migration_runs_one_active"]["unique"]
        command.downgrade(cfg, "0001")
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


@pytest.mark.skipif(not (REPO / "samples" / "postgres").is_dir(), reason="samples/ not in this checkout")
@pytest.mark.parametrize("name", ["01_schema.sql", "02_seed_data.sql"])
def test_the_demo_sample_target_is_a_byte_for_byte_copy_of_samples_postgres(name):
    from app.orchestration.demo_engine import SAMPLE_TARGET

    assert (SAMPLE_TARGET / name).read_bytes() == (REPO / "samples" / "postgres" / name).read_bytes()


# ------------------------------------------------------------------ the real engine, no fakes

@pytest.mark.skipif(not (REPO / "samples" / "oracle").is_dir(), reason="samples/ not in this checkout")
def test_the_real_engine_runs_the_uploaded_sample_through_the_api(api):
    """Upload the 8-object sample, start a run, let the worker's code run the real engine (recorded
    Oracle answers, Gemini off, a throwaway target on the test server), then read the result: the
    same outcomes as the committed sample fixture, which build_run_fixture.py makes the same way."""
    files = {p.name: p.read_text(encoding="utf-8") for p in sorted((REPO / "samples" / "oracle").glob("*.sql"))}
    project = new_project(api, files)
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    assert migration_runs.execute_run(run_id, admin_url=ADMIN_URL, pv_env="development") == "completed"
    run = api.get(f"/api/v1/runs/{run_id}").json()
    fixture = sample_run().model_dump(mode="json")
    result = run["result"]
    assert run["status"] == "completed" and result["oracle_answers"] == "recorded"
    assert result["run_id"] == f"pv-{uuid.UUID(run_id).hex}"
    assert result["metrics"]["objects"] == fixture["metrics"]["objects"]
    assert {o["object_id"]: o["status"] for o in result["objects"]} == \
        {o["object_id"]: o["status"] for o in fixture["objects"]}
    assert [t["object_id"] for t in result["tickets"]] == [t["object_id"] for t in fixture["tickets"]]
    assert api.get(f"/api/v1/runs/{run_id}/report").status_code == 200
    with psycopg.connect(_with_db(ADMIN_URL, "postgres"), connect_timeout=3) as server:   # nothing left behind
        assert server.execute("SELECT count(*) FROM pg_database WHERE datname LIKE 'pv_run_%'").fetchone()[0] == 0
