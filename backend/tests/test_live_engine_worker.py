"""P0 (10 Dec): the worker runs the live engine when PV_ENGINE=live, safely.

What runs for real here: the API, execute_run, the live engine's settings and lock, PipelineEngine
with live_stages, PreparedTargetSchema, the restricted deployer and runner on a real prepared
PostgreSQL target (the demo's sample_target), the comparator and the repair loop. Only Oracle is
stood in for: its session answers each test with Oracle's recorded answer (answer_key), so no
Oracle and no network are needed. The Oracle time limits are tested in test_source_dialect.py.

A recorded answer states only what EXPECTED.md states: it names the tables a test changes but not
their rows. So with this stand-in, the two sample objects whose tests are about row changes
(monthly_payroll, the salary audit trigger) cannot be judged and end needs_human; with real Oracle
the session returns the rows. The CLI parity test compares the worker with scripts/migrate.py on
the same stand-in, so it holds either way.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import uuid
from pathlib import Path

import psycopg
import pytest
from pydantic import SecretStr

from app.config import settings
from app.orchestration import fix_runs, live_engine, migration_runs
from app.orchestration.live_engine import (
    BUSY, DEMO_OUTSIDE_DEVELOPMENT, LIVE_LABEL, LIVE_LOCK_KEY, NON_PRODUCTION, NOT_CHOSEN, UNREACHABLE,
    LiveRunRefused, engine_name,
    live_target_lock,
)
from app.orchestration.oracle_dialect import OracleDialect
from app.orchestration.source_guard import NOT_DISPOSABLE
from app.validation.answer_key import recorded_result
from tests.marked_oracle import MarkerCursor
from tests.target_pg import ADMIN_URL
from tests.test_migration_runs import api, app_db, new_project  # noqa: F401 - fixtures

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = {p.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "samples" / "oracle").glob("*.sql"))}


#: Sample objects whose tests check return values and OUT parameters only (no row changes).
NO_ROW_CHANGES = ("function:legacy.get_emp_grade", "function:legacy.payroll_pkg.net_pay", "function:legacy.top_earners",
                  "procedure:legacy.calc_bonus", "procedure:legacy.payroll_pkg.close_month")


class RecordedOracle(OracleDialect):
    """Oracle's side of every test is its recorded answer. Never connects anywhere."""

    @contextlib.contextmanager
    def source_session(self, env):
        def run(obj, case, watch_tables, objects=None):
            return recorded_result(case)
        yield run


@pytest.fixture(scope="module")
def target():
    """A prepared target: the sample's tables and rows, pv_deployer and pv_runner (demo_engine)."""
    from app.orchestration.demo_engine import sample_target

    try:
        psycopg.connect(ADMIN_URL, connect_timeout=3).close()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for live-engine tests not reachable ({type(exc).__name__})")
    with sample_target(ADMIN_URL) as env:
        yield env


def _live(monkeypatch, env=None, **overrides):
    """Settings for a live run against ``env`` (or none), with Oracle stood in."""
    values = {"PV_ENGINE": "live", "PV_ORACLE_NON_PRODUCTION": True, "ORACLE_DSN": "oracle-copy:1521/X",
              "ORACLE_USER": "legacy", "ORACLE_PASSWORD": "sentinel-ora-pw"}
    if env is not None:
        values.update(TARGET_DEPLOYER_URL=env.deployer_url, TARGET_RUNNER_URL=env.runner_url,
                      TARGET_DATABASE_NAME=env.database_name)
    values.update(overrides)
    for name, value in values.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(live_engine, "source_dialect", lambda: RecordedOracle())


def _start(api, files=SAMPLE) -> str:
    project = new_project(api, files)
    return api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]


def _execute(run_id, pv_env="pilot"):
    return migration_runs.execute_run(run_id, admin_url="postgresql://unused@localhost/x", pv_env=pv_env)


def _row(app_db, run_id):
    session, _ = app_db
    with session() as db:
        return db.get(migration_runs.MigrationRunRecord, uuid.UUID(run_id))


# ------------------------------------------------------------------ engine choice

@pytest.mark.parametrize("pv_env, configured, expected", [
    ("development", None, "demo"), ("development", "live", "live"), ("development", "demo", "demo"),
    ("pilot", "live", "live"), ("production", "live", "live")])
def test_the_engine_is_pv_engine_else_demo_in_development(pv_env, configured, expected):
    assert engine_name(pv_env, configured) == expected


@pytest.mark.parametrize("pv_env", ["pilot", "production", None])
def test_outside_development_an_unset_engine_is_refused(pv_env):
    with pytest.raises(LiveRunRefused, match="PV_ENGINE is not set"):
        engine_name(pv_env, None)


@pytest.mark.parametrize("pv_env", ["pilot", "production", None])
def test_the_demo_is_refused_outside_development_even_when_chosen(pv_env):
    with pytest.raises(LiveRunRefused) as refused:
        engine_name(pv_env, "demo")
    assert str(refused.value) == DEMO_OUTSIDE_DEVELOPMENT


@pytest.mark.parametrize("pv_env", ["production", "pilot"])
def test_a_chosen_demo_outside_development_fails_the_run_with_its_reason(api, app_db, monkeypatch, pv_env):
    monkeypatch.setattr(settings, "PV_ENGINE", "demo")
    ran = []
    monkeypatch.setattr("app.orchestration.demo_engine.run_demo_migration", lambda *a, **k: ran.append(1))
    run_id = _start(api)
    assert _execute(run_id, pv_env=pv_env) == "failed"
    assert _row(app_db, run_id).error == DEMO_OUTSIDE_DEVELOPMENT and not ran


def test_the_worker_still_runs_the_demo_by_default_in_development(monkeypatch):
    called = []
    monkeypatch.setattr(settings, "PV_ENGINE", None)
    monkeypatch.setattr("app.orchestration.demo_engine.run_demo_migration", lambda *a, **k: called.append(k) or "run")
    assert live_engine.run_configured_engine([], admin_url="u", pv_env="development", run_id="r") == "run"
    assert called and called[0]["pv_env"] == "development"


# ------------------------------------------------------------------ refusals, through the worker

def test_an_unset_engine_outside_development_fails_the_run_with_its_reason(api, app_db, monkeypatch):
    monkeypatch.setattr(settings, "PV_ENGINE", None)
    run_id = _start(api)
    assert _execute(run_id, pv_env="production") == "failed"
    assert _row(app_db, run_id).error == NOT_CHOSEN


def test_live_needs_the_non_production_confirmation(api, app_db, monkeypatch, target):
    _live(monkeypatch, target, PV_ORACLE_NON_PRODUCTION=False)
    run_id = _start(api)
    assert _execute(run_id) == "failed"
    assert _row(app_db, run_id).error == NON_PRODUCTION


def test_live_needs_both_target_urls_and_names_them(api, app_db, monkeypatch):
    _live(monkeypatch, None, TARGET_DEPLOYER_URL=None, TARGET_RUNNER_URL=None)
    run_id = _start(api)
    assert _execute(run_id) == "failed"
    error = _row(app_db, run_id).error
    assert "TARGET_DEPLOYER_URL and TARGET_RUNNER_URL" in error and "Nothing was run" in error


def test_an_invalid_url_is_named_never_echoed(api, app_db, monkeypatch):
    _live(monkeypatch, None, TARGET_DEPLOYER_URL=SecretStr("mysql://pv_deployer:sentinel-dep-pw@h/t"),
          TARGET_RUNNER_URL=SecretStr("postgresql://pv_runner:sentinel-run-pw@h/t"))
    run_id = _start(api)
    assert _execute(run_id) == "failed"
    error = _row(app_db, run_id).error
    assert "TARGET_DEPLOYER_URL" in error and "sentinel" not in error


def test_an_unreachable_target_fails_fast_with_a_clear_reason(api, app_db, monkeypatch):
    _live(monkeypatch, None, TARGET_DEPLOYER_URL=SecretStr("postgresql://pv_deployer:sentinel-dep-pw@127.0.0.1:1/t"),
          TARGET_RUNNER_URL=SecretStr("postgresql://pv_runner:sentinel-run-pw@127.0.0.1:1/t"))
    run_id = _start(api)
    assert _execute(run_id) == "failed"
    row = _row(app_db, run_id)
    assert row.error == UNREACHABLE and "sentinel" not in json.dumps(row.error)


# ------------------------------------------------------------------ the live run

def test_a_live_run_from_the_api_completes_on_the_prepared_target(api, app_db, monkeypatch, target):
    _live(monkeypatch, target)
    run_id = _start(api)
    assert _execute(run_id) == "completed"
    result = api.get(f"/api/v1/runs/{run_id}").json()["result"]
    assert result["oracle_answers"] == "live" and result["engine"] == LIVE_LABEL
    assert result["options"]["gemini"] is False and result["metrics"]["gemini_requests"] == 0
    statuses = {o["object_id"]: o["status"] for o in result["objects"]}
    # Objects whose tests compare return values and OUT parameters pass on the live path. The stand-in
    # cannot judge row changes: a recorded answer names changed tables without their rows (answer_key),
    # so monthly_payroll and the audit trigger are not compared here; real Oracle returns its rows.
    assert all(statuses[o] == "passed" for o in NO_ROW_CHANGES)
    assert result["metrics"]["validated"] >= len(NO_ROW_CHANGES)
    assert api.get(f"/api/v1/runs/{run_id}/report").status_code == 200


def test_the_worker_gives_the_same_statuses_as_the_cli(api, monkeypatch, target, tmp_path):
    _live(monkeypatch, target)
    run_id = _start(api)
    assert _execute(run_id) == "completed"
    worker = {o["object_id"]: o["status"] for o in api.get(f"/api/v1/runs/{run_id}").json()["result"]["objects"]}

    spec = importlib.util.spec_from_file_location("migrate_cli", ROOT / "scripts" / "migrate.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    from app.orchestration.stages import live_stages_with

    monkeypatch.setattr(cli, "dialect_for", lambda name: RecordedOracle())
    monkeypatch.setattr(cli, "live_stages", live_stages_with(dialect=RecordedOracle()))
    for name, value in {"ORACLE_DSN": "oracle-copy:1521/X", "ORACLE_USER": "legacy", "ORACLE_PASSWORD": "x",
                        "TARGET_DEPLOYER_URL": target.deployer_url.get_secret_value(),
                        "TARGET_RUNNER_URL": target.runner_url.get_secret_value(),
                        "PV_ORACLE_NON_PRODUCTION": "true"}.items():
        monkeypatch.setenv(name, value)
    folder = tmp_path / "sql"
    folder.mkdir()
    for name, text in SAMPLE.items():
        (folder / name).write_text(text, encoding="utf-8")
    cli.main([str(folder), "-o", str(tmp_path / "out")])
    run = json.loads((tmp_path / "out" / "migration_run.json").read_text(encoding="utf-8"))
    assert {o["object_id"]: o["status"] for o in run["objects"]} == worker


def test_an_unprepared_target_deploys_nothing(api, app_db, monkeypatch, target):
    from app.orchestration.demo_engine import with_database

    bare = f"pv_bare_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(with_database(ADMIN_URL, "postgres"), autocommit=True) as server:
        server.execute(f'CREATE DATABASE "{bare}"')
    try:
        with psycopg.connect(with_database(ADMIN_URL, bare), autocommit=True) as admin:
            admin.execute(f'GRANT CONNECT, CREATE, TEMP ON DATABASE "{bare}" TO pv_deployer, pv_runner')
        url = lambda u: SecretStr(u.get_secret_value().rsplit("/", 1)[0] + f"/{bare}")  # noqa: E731
        _live(monkeypatch, target, TARGET_DEPLOYER_URL=url(target.deployer_url),
              TARGET_RUNNER_URL=url(target.runner_url), TARGET_DATABASE_NAME=bare)
        run_id = _start(api)
        assert _execute(run_id) == "completed"
        result = _row(app_db, run_id).result
        assert result["status"] == "not_run" and result["problems"] and result["metrics"]["deployed"] == 0
        with psycopg.connect(with_database(ADMIN_URL, bare)) as admin:
            assert admin.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                                 "WHERE n.nspname = 'public'").fetchone()[0] == 0
    finally:
        with psycopg.connect(with_database(ADMIN_URL, "postgres"), autocommit=True) as server:
            server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (bare,))
            server.execute(f'DROP DATABASE IF EXISTS "{bare}"')


# ------------------------------------------------------------------ one live run per target

def _wait_for_the_ended_session_to_release_the_lock(target):
    """Return once a session that has just ended has released the live-run lock.

    Closing or terminating a session returns before its PostgreSQL process has exited, and only that
    exit releases the lock. PostgreSQL wakes this blocking request when it happens. A lock that is
    never released still fails the test (LockNotAvailable).
    """
    with psycopg.connect(target.deployer_url.get_secret_value(), autocommit=True) as waiter:
        waiter.execute("SET lock_timeout = '30s'")
        waiter.execute("SELECT pg_advisory_lock(%s)", (LIVE_LOCK_KEY,))
        assert waiter.execute("SELECT pg_advisory_unlock(%s)", (LIVE_LOCK_KEY,)).fetchone()[0]


def test_a_second_live_run_on_the_same_target_fails_fast(api, app_db, monkeypatch, target):
    _live(monkeypatch, target)
    with psycopg.connect(target.deployer_url.get_secret_value(), autocommit=True) as other:
        assert other.execute("SELECT pg_try_advisory_lock(%s)", (LIVE_LOCK_KEY,)).fetchone()[0]
        run_id = _start(api)
        assert _execute(run_id) == "failed"
        assert _row(app_db, run_id).error == BUSY
    _wait_for_the_ended_session_to_release_the_lock(target)
    with live_target_lock(target):      # the other run's session ended: free again
        pass


def test_the_lock_is_released_when_the_run_fails(api, app_db, monkeypatch, target):
    _live(monkeypatch, target)

    def boom(self, *a, **k):
        raise RuntimeError("engine crashed")
    monkeypatch.setattr("app.orchestration.pipeline.PipelineEngine.run_migration", boom)
    run_id = _start(api)
    assert _execute(run_id) == "failed"
    with psycopg.connect(target.deployer_url.get_secret_value(), autocommit=True) as probe:
        assert probe.execute("SELECT pg_try_advisory_lock(%s)", (LIVE_LOCK_KEY,)).fetchone()[0]
        probe.execute("SELECT pg_advisory_unlock(%s)", (LIVE_LOCK_KEY,))    # free now, for the next test


def test_the_lock_is_released_when_the_worker_dies(target):
    """A killed worker's connection ends, and PostgreSQL releases a session lock with it."""
    from app.orchestration.demo_engine import with_database

    holder = psycopg.connect(target.deployer_url.get_secret_value(), autocommit=True)
    assert holder.execute("SELECT pg_try_advisory_lock(%s)", (LIVE_LOCK_KEY,)).fetchone()[0]
    pid = holder.info.backend_pid
    with pytest.raises(LiveRunRefused, match="Another live run"):
        with live_target_lock(target):
            pass
    with psycopg.connect(with_database(ADMIN_URL, "postgres"), autocommit=True) as admin:   # the worker dies
        admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
    with contextlib.suppress(psycopg.Error):
        holder.close()
    _wait_for_the_ended_session_to_release_the_lock(target)
    with live_target_lock(target):
        pass


# ------------------------------------------------------------------ secrets

def test_the_target_urls_are_masked(monkeypatch):
    from app.security.masking import configured_secrets, mask

    monkeypatch.setattr(settings, "TARGET_DEPLOYER_URL", SecretStr("postgresql://pv_deployer:sentinel-dep-pw@h/t"))
    monkeypatch.setattr(settings, "TARGET_RUNNER_URL", SecretStr("postgresql://pv_runner:sentinel-run-pw@h/t"))
    assert {"sentinel-dep-pw", "sentinel-run-pw"} <= set(configured_secrets())
    assert "sentinel" not in mask("connect failed: postgresql://pv_runner:sentinel-run-pw@h/t and sentinel-dep-pw")


def test_no_credential_reaches_the_run_job_or_audit_records(api, app_db, monkeypatch, target):
    _live(monkeypatch, target)
    run_id = _start(api)
    assert _execute(run_id) == "completed"
    session, _ = app_db
    from app.database.models import AuditEvent, Job

    with session() as db:
        row = db.get(migration_runs.MigrationRunRecord, uuid.UUID(run_id))
        stored = json.dumps([row.result, row.error, row.inputs], default=str)
        stored += json.dumps([j.__dict__.get(k) for j in db.query(Job).all() for k in ("stage", "error")], default=str)
        stored += json.dumps([a.__dict__.get("detail") for a in db.query(AuditEvent).all()], default=str)
    stored += api.get(f"/api/v1/runs/{run_id}/report").text
    for secret in (target.deployer_url.get_secret_value(), target.runner_url.get_secret_value(),
                   "sentinel-ora-pw", ":pv_deployer@", ":pv_runner@"):
        assert secret not in stored, secret


# ------------------------------------------------------------------ fix checks on live runs

def _live_run_with_ticket(api, app_db, monkeypatch, target) -> tuple[str, str]:
    _live(monkeypatch, target)
    run_id = _start(api)
    assert _execute(run_id) == "completed"
    session, _ = app_db
    with session() as db:       # give the live run a ticket, as one with a failing object would have
        row = db.get(migration_runs.MigrationRunRecord, uuid.UUID(run_id))
        result = dict(row.result)
        object_id = result["objects"][0]["object_id"]
        result["tickets"] = [{"ticket_id": "t-1", "object_id": object_id}]
        row.result = result
        db.commit()
    return run_id, object_id


def test_a_fix_on_a_live_run_is_refused_when_submitted(api, app_db, monkeypatch, target):
    run_id, object_id = _live_run_with_ticket(api, app_db, monkeypatch, target)
    answer = api.post(f"/api/v1/runs/{run_id}/tickets/{object_id}/fixes", json={"code": "SELECT 1;"})
    assert answer.status_code == 409 and answer.json()["detail"] == fix_runs.LIVE_FIX_REFUSED


def test_a_queued_fix_on_a_live_run_is_never_replayed(api, app_db, monkeypatch, target):
    run_id, object_id = _live_run_with_ticket(api, app_db, monkeypatch, target)
    session, _ = app_db
    real_is_live = fix_runs.is_live
    fix_runs.is_live = lambda run: False        # queued another way (e.g. before the refusal existed)
    try:
        with session() as db:
            fix_id = fix_runs.submit_fix(db, uuid.UUID(run_id), object_id, "SELECT 1;").id
    finally:
        fix_runs.is_live = real_is_live
    called = []
    assert fix_runs.execute_fix(fix_id, verify=lambda *a, **k: called.append(1)) == "failed"
    assert not called
    with session() as db:
        assert db.get(fix_runs.FixVerificationRecord, fix_id).error == fix_runs.LIVE_FIX_REFUSED


# ------------------------------------------------------------------ the CLI under the same rules (11 Dec)

def _cli():
    spec = importlib.util.spec_from_file_location("migrate_cli", ROOT / "scripts" / "migrate.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    return cli


def test_the_cli_and_the_worker_share_one_lock_per_target(monkeypatch, target, tmp_path, capsys):
    """A CLI run on a target a worker run holds is refused, with nothing run."""
    cli = _cli()
    for name, value in {"ORACLE_DSN": "oracle-copy:1521/X", "ORACLE_USER": "legacy", "ORACLE_PASSWORD": "x",
                        "TARGET_DEPLOYER_URL": target.deployer_url.get_secret_value(),
                        "TARGET_RUNNER_URL": target.runner_url.get_secret_value(),
                        "PV_ORACLE_NON_PRODUCTION": "true"}.items():
        monkeypatch.setenv(name, value)
    started = []
    monkeypatch.setattr(cli, "PipelineEngine", lambda *a, **k: started.append(1))
    folder = tmp_path / "sql"
    folder.mkdir()
    (folder / "f.sql").write_text(next(iter(SAMPLE.values())), encoding="utf-8")
    with live_target_lock(target):      # a worker's live run holds the target
        assert cli.main([str(folder), "-o", str(tmp_path / "out")]) == cli.EXIT_NOT_RUN
    assert BUSY in capsys.readouterr().out and not started


def test_the_cli_refuses_without_the_non_production_confirmation(monkeypatch, tmp_path, capsys):
    cli = _cli()
    monkeypatch.delenv("PV_ORACLE_NON_PRODUCTION", raising=False)
    started = []
    monkeypatch.setattr(cli, "PipelineEngine", lambda *a, **k: started.append(1))
    folder = tmp_path / "sql"
    folder.mkdir()
    (folder / "f.sql").write_text(next(iter(SAMPLE.values())), encoding="utf-8")
    assert cli.main([str(folder), "-o", str(tmp_path / "out")]) == cli.EXIT_NOT_RUN
    assert "PV_ORACLE_NON_PRODUCTION=true" in capsys.readouterr().out and not started


def test_the_oracle_limits_are_configurable(monkeypatch):
    from app.orchestration.oracle_dialect import oracle_time_limits

    assert oracle_time_limits() == (10.0, 60_000)
    monkeypatch.setattr(settings, "ORACLE_CONNECT_TIMEOUT_SECONDS", 5)
    monkeypatch.setattr(settings, "ORACLE_CALL_TIMEOUT_SECONDS", 300)
    assert oracle_time_limits() == (5.0, 300_000)


def test_the_clis_generated_tests_use_the_same_oracle_limits(monkeypatch):
    """--with-generated connects to Oracle itself: the run's limits, not a fixed 30 s (Validator, 11 Dec)."""
    from app.contracts import TargetEnvironment

    cli = _cli()
    seen = {}

    class Conn:
        def __setattr__(self, name, value):
            seen[name] = value

        def cursor(self):
            return MarkerCursor(marked)

    marked = True

    class Driver:
        @staticmethod
        def connect(**kw):
            seen.update(kw)
            return Conn()

    env = TargetEnvironment(oracle_dsn="copy:1521/X", oracle_user="u", oracle_password="p",
                            deployer_url="postgresql://d:d@h/t", runner_url="postgresql://r:r@h/t", database_name="t")
    cli.oracle_connector(env, Driver)()
    assert (seen["tcp_connect_timeout"], seen["call_timeout"]) == (10.0, 60_000)
    monkeypatch.setattr(settings, "ORACLE_CONNECT_TIMEOUT_SECONDS", 5)
    monkeypatch.setattr(settings, "ORACLE_CALL_TIMEOUT_SECONDS", 120)
    cli.oracle_connector(env, Driver)()
    assert (seen["tcp_connect_timeout"], seen["call_timeout"]) == (5.0, 120_000)
    marked = False      # --with-generated runs code on Oracle too: only on a marked throwaway copy
    with pytest.raises(LiveRunRefused, match="PV_DISPOSABLE_COPY"):
        cli.oracle_connector(env, Driver)()


def test_a_live_run_on_an_unmarked_oracle_fails_with_its_reason_and_deploys_nothing(api, app_db, monkeypatch, target):
    class Conn:
        call_timeout = 0
        cursor = staticmethod(lambda: MarkerCursor(marked=False))

    class Driver:
        connect = staticmethod(lambda **kw: contextlib.nullcontext(Conn()))

    def routines():
        with psycopg.connect(target.deployer_url.get_secret_value()) as conn:
            return conn.execute("SELECT p.oid, p.xmin::text FROM pg_proc p JOIN pg_namespace n "
                                "ON n.oid = p.pronamespace WHERE n.nspname NOT IN ('pg_catalog', "
                                "'information_schema') ORDER BY 1").fetchall()

    _live(monkeypatch, target)
    monkeypatch.setattr(live_engine, "source_dialect", lambda: OracleDialect(driver=Driver))
    before = routines()
    run_id = _start(api)
    assert _execute(run_id) == "failed"
    assert _row(app_db, run_id).error == NOT_DISPOSABLE and routines() == before
