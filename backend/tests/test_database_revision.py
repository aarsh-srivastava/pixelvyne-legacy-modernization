"""Explicit migrations: nothing migrates on start, and code never runs on another revision's database.

Every database here is a throwaway one, migrated by the real Alembic scripts. What the tests hold the
code to: the four kinds of mismatch are told apart; the API stays alive but is not ready and serves
nothing; the worker does not start, and does not take a task; concurrent migrations take turns; a
blocked migration gives up in a bounded time and changes nothing.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.util import CommandError  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import revision  # noqa: E402

ADMIN_URL = os.getenv("PV_TEST_ADMIN_URL", "postgresql://sandbox:sandbox@localhost:5433/postgres")
BACKEND = Path(__file__).resolve().parents[1]
HEAD = max(p.name[:4] for p in (BACKEND / "alembic" / "versions").glob("[0-9]*.py"))
PREVIOUS = f"{int(HEAD) - 1:04d}"


def _config() -> Config:
    config = Config()                  # no file: fileConfig would disable the suite's loggers
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    return config


@pytest.fixture
def db(monkeypatch):
    """An empty throwaway database, which the settings (and so Alembic) point at."""
    from app.orchestration.demo_engine import with_database

    try:
        server = psycopg.connect(with_database(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for revision tests not reachable ({type(exc).__name__})")
    name = f"pv_revision_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    url = with_database(ADMIN_URL, name).replace("postgresql://", "postgresql+psycopg://", 1)
    monkeypatch.setattr(settings, "APP_DATABASE_URL", url)
    engine = create_engine(url)
    try:
        yield engine
    finally:
        engine.dispose()
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


def _stamp(engine, value: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": value})


def _version(engine) -> str | None:
    with engine.connect() as conn:
        if conn.scalar(text("SELECT to_regclass('alembic_version')")) is None:
            return None
        return conn.scalar(text("SELECT version_num FROM alembic_version"))


# ------------------------------------------------------------------ telling the states apart

def test_a_database_at_the_codes_revision_is_current(db):
    command.upgrade(_config(), "head")
    found = revision.check(db)
    assert found.ok and found.state == "current"


@pytest.mark.parametrize("prepare, state, shown", [
    (lambda e: None, "empty", "none"),
    (lambda e: command.upgrade(_config(), PREVIOUS), "behind", PREVIOUS),
    (lambda e: (command.upgrade(_config(), "head"), _stamp(e, "9999")), "newer", "9999"),
    (lambda e: (command.upgrade(_config(), "head"), _stamp(e, "ab12cd34ef")), "unknown", "ab12cd34ef"),
])
def test_every_mismatch_is_named_with_both_revisions(db, prepare, state, shown):
    prepare(db)
    found = revision.check(db)
    assert not found.ok and found.state == state
    assert f"database revision: {shown}" in found.message and f"code expects: {HEAD}" in found.message


def test_only_an_empty_or_older_database_is_told_to_upgrade(db):
    assert revision.UPGRADE_COMMAND in revision.check(db).message
    command.upgrade(_config(), PREVIOUS)
    assert revision.UPGRADE_COMMAND in revision.check(db).message
    _stamp(db, "9999")
    assert revision.UPGRADE_COMMAND not in revision.check(db).message


def test_tables_without_a_recorded_revision_are_unknown_not_empty(db):
    with db.begin() as conn:
        conn.execute(text("CREATE TABLE projects (id int)"))
    found = revision.check(db)
    assert found.state == "unknown" and revision.UPGRADE_COMMAND not in found.message


def test_checking_changes_nothing(db):
    revision.check(db)
    assert _version(db) is None


def test_checking_a_current_database_logs_nothing(db, caplog):
    """The API looks every few seconds: a line each time would bury everything else in its log."""
    command.upgrade(_config(), "head")
    caplog.clear()
    with caplog.at_level("INFO"):
        assert revision.check(db).ok
    assert caplog.records == []


def test_an_unreachable_database_is_not_ok_and_its_password_is_not_shown():
    found = revision.check(create_engine("postgresql+psycopg://someone:s3cret-pw@127.0.0.1:1/none"))
    assert not found.ok and found.state == "unreachable"
    assert "s3cret-pw" not in found.message


# ------------------------------------------------------------------ the API

@pytest.fixture
def client(db, monkeypatch):
    """The real app, started (lifespan and all) against the throwaway database; Redis answers."""
    from app import main
    from app.database.session import get_db

    class Up:
        def ping(self):
            return True

    def session():
        from sqlalchemy.orm import Session

        with Session(db) as s:
            yield s

    monkeypatch.setattr(main, "engine", db)
    monkeypatch.setattr(main.redis.Redis, "from_url", staticmethod(lambda *a, **k: Up()))
    monkeypatch.setattr(revision, "RECHECK_SECONDS", 0)
    monkeypatch.setitem(main.app.dependency_overrides, get_db, session)
    with TestClient(main.app) as started:
        yield started


def test_the_api_on_an_old_database_is_alive_but_not_ready_and_serves_nothing(db, client):
    command.upgrade(_config(), PREVIOUS)
    alive, ready = client.get("/api/v1/health"), client.get("/api/v1/health/ready")
    assert alive.status_code == 200 and alive.json()["status"] == "degraded"
    assert ready.status_code == 503 and PREVIOUS in ready.json()["checks"]["schema"]
    for method, path in (("GET", "/api/v1/projects"), ("POST", "/api/v1/projects"), ("POST", "/api/v1/auth/login")):
        refused = client.request(method, path, json={"name": "x"} if method == "POST" else None)
        assert refused.status_code == 503, path
        assert PREVIOUS in refused.json()["detail"] and HEAD in refused.json()["detail"]
    assert _version(db) == PREVIOUS         # and starting it migrated nothing


def test_the_api_serves_once_the_database_is_migrated_without_a_restart(db, client):
    assert client.get("/api/v1/projects").status_code == 503
    command.upgrade(_config(), "head")
    assert client.get("/api/v1/health/ready").status_code == 200
    assert client.post("/api/v1/projects", json={"name": "x"}).status_code == 201


def test_the_api_stops_serving_when_the_database_moves_under_it(db, client):
    command.upgrade(_config(), "head")
    assert client.get("/api/v1/projects").status_code == 200
    _stamp(db, "9999")
    assert client.get("/api/v1/health/ready").status_code == 503
    assert client.get("/api/v1/projects").status_code == 503


def test_requests_at_the_same_moment_share_one_look_at_the_revision(monkeypatch):
    looks, served = [], []

    def slow_check(_engine):
        looks.append(1)
        time.sleep(0.1)
        return revision.Revision("current", "ok")

    async def app(scope, _receive, _send):
        if scope["type"] == "http":
            served.append(scope["path"])
            return
        guard.last = None                   # started; its last look has expired
        looks.clear()
        await asyncio.gather(*(guard({"type": "http", "path": "/api/v1/projects"}, None, None) for _ in range(10)))

    monkeypatch.setattr(revision, "check", slow_check)
    guard = revision.SchemaGuard(app, engine=lambda: None)
    asyncio.run(guard({"type": "lifespan"}, None, None))
    assert len(served) == 10 and len(looks) == 1


# ------------------------------------------------------------------ the worker

def _worker(url: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "APP_DATABASE_URL": url, "PV_ENV": "development", "REDIS_URL": "redis://127.0.0.1:1/0"}
    return subprocess.run([sys.executable, "-m", "celery", "-A", "app.worker:celery_app", "worker", "--pool=solo"],
                          cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60)


def test_the_worker_does_not_start_on_another_revision(db):
    command.upgrade(_config(), PREVIOUS)
    stopped = _worker(settings.APP_DATABASE_URL)
    output = stopped.stdout + stopped.stderr
    assert stopped.returncode == 1, output
    assert f"database revision: {PREVIOUS}" in output and f"code expects: {HEAD}" in output
    assert _version(db) == PREVIOUS


@pytest.mark.parametrize("name", ["ping", "migrate", "verify_fix"])
def test_a_task_is_put_back_not_run_when_the_revision_no_longer_matches(db, monkeypatch, name):
    from celery.exceptions import Retry

    from app.database import session
    from app.orchestration import fix_runs, migration_runs, tasks

    def must_not_run(*_args, **_kwargs):
        raise AssertionError("the task ran on another revision's database")

    monkeypatch.setattr(session, "engine", db)
    monkeypatch.setattr(migration_runs, "execute_run", must_not_run)
    monkeypatch.setattr(fix_runs, "execute_fix", must_not_run)
    monkeypatch.setattr(tasks, "update_job", must_not_run)
    task, put_back = getattr(tasks, name), []

    def retry(**options):
        put_back.append(options)
        return Retry()

    monkeypatch.setattr(task, "retry", retry)
    command.upgrade(_config(), PREVIOUS)
    with pytest.raises(Retry):
        task(str(uuid.uuid4()))
    assert put_back == [{"countdown": tasks.RECHECK_SECONDS, "max_retries": tasks.RECHECKS}]


def test_a_task_runs_when_the_revision_matches(db, monkeypatch):
    from app.database import session
    from app.orchestration import migration_runs, tasks

    monkeypatch.setattr(session, "engine", db)
    monkeypatch.setattr(migration_runs, "execute_run", lambda run_id: f"ran {run_id}")
    command.upgrade(_config(), "head")
    assert tasks.migrate("r1") == "ran r1"


# ------------------------------------------------------------------ the migration lock

def test_two_migrations_at_once_take_turns(db):
    errors: list[Exception] = []
    ready = threading.Barrier(2)
    script = "import sys; from alembic.config import main; sys.stdin.readline(); main(['upgrade', 'head'])"
    env = {**os.environ, "APP_DATABASE_URL": settings.APP_DATABASE_URL, "PV_ENV": "development"}

    def upgrade() -> None:              # a process each, as two containers would be
        ready.wait()
        done = subprocess.run([sys.executable, "-c", script], cwd=BACKEND, env=env, input="\n",
                              capture_output=True, text=True, timeout=60)
        if done.returncode:
            errors.append(RuntimeError(done.stderr[-500:]))

    threads = [threading.Thread(target=upgrade) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and _version(db) == HEAD


def test_a_migration_gives_up_when_another_one_holds_the_lock(db, monkeypatch):
    monkeypatch.setattr(settings, "MIGRATION_LOCK_TIMEOUT_SECONDS", 1)
    with db.connect() as other:
        other.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": revision.MIGRATION_LOCK_KEY})
        with pytest.raises(CommandError, match="another migration"):
            command.upgrade(_config(), "head")
    assert _version(db) is None


def test_a_migration_gives_up_when_a_table_stays_in_use_and_changes_nothing(db, monkeypatch):
    command.upgrade(_config(), "0004")
    monkeypatch.setattr(settings, "MIGRATION_LOCK_TIMEOUT_SECONDS", 1)
    with db.connect() as other:
        other.execute(text("SELECT count(*) FROM migration_runs"))       # an open transaction keeps its lock
        with pytest.raises(CommandError, match="Stop the API and the worker"):
            command.upgrade(_config(), "0005")
    assert _version(db) == "0004"
    command.upgrade(_config(), "0005")
    assert _version(db) == "0005"
