"""M1 review fixes (24-25 Nov): migrate.py exit codes and connection settings, and the contract's
root-cause rule on runs the engine writes.

R2: a crash exits 4 (FAILED), never 1 (NEEDS HUMAN); bad options still exit 2. R3: every
connection setting, REDIS_URL included (decision 8), comes from the shell or a laptop default,
never from .env. P1/Q1: contract 0.8's blocked_by rule holds on engine-built runs too
(test_contract_v08_review.py checks it on runs built without the engine).
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
from pathlib import Path

import pytest

from app.contracts import MigrationRun, ObjectOutcome, RunMetrics, SchemaMigrationResult


@pytest.fixture(autouse=True)
def _oracle_is_a_non_production_copy(monkeypatch):
    """migrate.py refuses live runs without this confirmation (P0); these tests are not about it."""
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")


ROOT = Path(__file__).resolve().parents[2]


def _with_metrics(data: dict) -> dict:
    objs = [ObjectOutcome.model_validate(o) for o in data["objects"]]
    schema = SchemaMigrationResult.model_validate(data["schema_result"])
    data["metrics"] = json.loads(RunMetrics.of(objs, schema, len(data["discovered"])).model_dump_json())
    return data


def _block(data, object_id, roots):
    outcome = next(o for o in data["objects"] if o["object_id"] == object_id)
    outcome.update(status="not_converted", repair=None, blocked_by=roots, category=None,
                   reason="Not attempted: depends on another object.")


def _cli(monkeypatch, stages):
    from app.orchestration.pipeline import PipelineEngine
    from tests.contract_fakes import FakeSchemaMigrator
    from tests.test_migrate_cli import SECRETS, _load
    from tests.test_pipeline_engine import one_test

    m = _load()
    monkeypatch.setattr(m, "PipelineEngine", lambda *a, **k: PipelineEngine(
        stages, oracle_answers="live", tests_for=one_test, redis_check=lambda url: None, gemini_configured=lambda: True))
    monkeypatch.setattr(m, "schema_migrator", lambda *_: FakeSchemaMigrator())
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    return m


def test_r2_an_unreachable_database_exits_4_not_1_and_prints_no_details(monkeypatch, tmp_path, capsys):
    from tests.test_migrate_cli import SAMPLE as FILES
    from tests.test_migrate_cli import SECRETS, folder

    @contextlib.contextmanager
    def down(env, objects, options, llm):
        raise ConnectionError(f"cannot connect to {SECRETS['TARGET_RUNNER_URL']}")
        yield

    m = _cli(monkeypatch, down)
    code = m.main([str(folder(tmp_path, *FILES)), "-o", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert code == m.EXIT_FAILED == 4 and code != m.EXIT_NEEDS_HUMAN
    assert "The run stopped unexpectedly (ConnectionError). No run file was written." in out
    assert not [s for s in SECRETS.values() if s in out] and not (tmp_path / "out").exists()


def test_r2_an_invalid_run_is_not_reported_as_nothing_was_run(monkeypatch, tmp_path, capsys):
    import pydantic

    from app.orchestration import pipeline
    from tests.test_migrate_cli import SAMPLE as FILES
    from tests.test_migrate_cli import folder
    from tests.test_pipeline_engine import FakeStages

    m = _cli(monkeypatch, FakeStages())

    def broken(**kwargs):
        raise pydantic.ValidationError.from_exception_data("MigrationRun", [])
    monkeypatch.setattr(pipeline, "build_migration_run", broken)
    code = m.main([str(folder(tmp_path, *FILES)), "-o", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert code == 4 and "Nothing was run" not in out and "objects may have been deployed" in out


def test_r2_bad_options_still_exit_2_before_anything_runs(monkeypatch, tmp_path, capsys):
    from tests.test_migrate_cli import SAMPLE as FILES
    from tests.test_migrate_cli import folder
    from tests.test_pipeline_engine import FakeStages

    m = _cli(monkeypatch, FakeStages())
    assert m.main([str(folder(tmp_path, *FILES)), "--gemini", "--gemini-budget", "0"]) == 2
    assert "Nothing was run" in capsys.readouterr().out


def test_r3_every_connection_variable_overrides_its_laptop_default_and_env_files_are_not_read(monkeypatch):
    from tests.test_migrate_cli import _load

    m = _load()
    for name in m.HOST_DEFAULTS:
        monkeypatch.delenv(name, raising=False)
    for name in ("ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD"):   # the ones settings (and so .env) carries
        monkeypatch.setattr(m.settings, name, "from-dotenv")
    env = m.environment(gemini=False)
    assert (env.oracle_dsn, env.oracle_user) == ("localhost:1521/FREEPDB1", "legacy")
    assert env.oracle_password.get_secret_value() == "legacy"
    overrides = {"ORACLE_DSN": "db:1521/X", "ORACLE_USER": "u2", "ORACLE_PASSWORD": "p2",
                 "TARGET_DEPLOYER_URL": "postgresql://d:dp@h:1/t", "TARGET_RUNNER_URL": "postgresql://r:rp@h:1/t"}
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)
    env = m.environment(gemini=False)
    assert (env.oracle_dsn, env.oracle_user, env.oracle_password.get_secret_value()) == ("db:1521/X", "u2", "p2")
    assert env.deployer_url.get_secret_value() == overrides["TARGET_DEPLOYER_URL"]
    assert env.runner_url.get_secret_value() == overrides["TARGET_RUNNER_URL"]
    # The docstring names the six settings .env is not read for; REDIS_URL is one (decision 8)
    assert ".env is NOT read for these six" in m.__doc__ and "REDIS_URL" in m.HOST_DEFAULTS


def _readiness_runs():
    from tests.contract_fakes import FakeSchemaMigrator
    from tests.test_pipeline_engine import FakeStages, run
    from tests.test_pipeline_g5 import TABLE, proc

    files = {"t.sql": TABLE, "m.sql": proc("m", "SELECT COUNT(*) INTO x FROM ghost;"),
             "u.sql": proc("u", "SELECT COUNT(*) INTO x FROM t;")}
    completed = run(files, stages=FakeStages())
    not_run = run(files, stages=FakeStages(), schema=FakeSchemaMigrator(missing={"table:legacy.t"}))
    return completed, not_run


@pytest.mark.parametrize("extra", ["unresolved:legacy.unrelated", "procedure:legacy.u"])
def test_p1_a_readiness_stopped_object_cannot_gain_an_unrelated_root(extra):
    completed, not_run = _readiness_runs()
    assert completed.status.value == "completed" and not_run.status.value == "not_run"
    for run, message in ((completed, "blocked_by must be the readiness report's"),
                         (not_run, "which its readiness entry does not name")):
        data = json.loads(run.model_dump_json())
        m = next(o for o in data["objects"] if o["object_id"] == "procedure:legacy.m")
        m["blocked_by"] = sorted({*m["blocked_by"], extra})
        with pytest.raises(ValueError, match=message):
            MigrationRun.model_validate(data)
    MigrationRun.model_validate(json.loads(not_run.model_dump_json()))   # as the engine wrote it: valid


def test_q1_a_readiness_link_in_a_chain_is_never_a_root():
    """b stops on an unresolved reference; a calls b (stopped, blocked by b); c and d may not name a."""
    from tests.test_pipeline_engine import FakeStages, run
    from tests.test_pipeline_g5 import TABLE, proc

    files = {"t.sql": TABLE, "b.sql": proc("b", "SELECT COUNT(*) INTO x FROM ghost;"), "a.sql": proc("a", "b;"),
             "c.sql": proc("c", "SELECT COUNT(*) INTO x FROM t;"), "d.sql": proc("d", "a;")}
    result = run(files, stages=FakeStages())
    entry = {e.object_id: e for e in result.readiness.objects}
    assert entry["procedure:legacy.a"].blocked_by == ["procedure:legacy.b"]
    assert entry["procedure:legacy.d"].blocked_by == ["procedure:legacy.b"]   # readiness names the root

    def c_names_a(data):
        _block(data, "procedure:legacy.c", ["procedure:legacy.a"])
    def d_names_a(data):
        next(o for o in data["readiness"]["objects"] if o["object_id"] == "procedure:legacy.d")["blocked_by"] = [
            "procedure:legacy.a"]
        next(o for o in data["objects"] if o["object_id"] == "procedure:legacy.d")["blocked_by"] = [
            "procedure:legacy.a"]
    for mutate in (c_names_a, d_names_a):
        data = json.loads(result.model_dump_json())
        mutate(data)
        _with_metrics(data)
        with pytest.raises(ValueError, match="procedure:legacy.a, which is itself blocked by procedure:legacy.b"):
            MigrationRun.model_validate(data)
    MigrationRun.model_validate(json.loads(result.model_dump_json()))   # as the engine wrote it


def test_r3_redis_url_comes_from_the_shell_or_localhost_never_from_dotenv(monkeypatch):
    """Decision 8: the Docker .env says redis://redis:6379/0, which a laptop cannot resolve."""
    from tests.test_migrate_cli import _load

    m = _load()
    monkeypatch.setattr(m.settings, "REDIS_URL", "redis://redis:6379/0")      # what .env carries
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert m.environment(gemini=True).redis_url.get_secret_value() == "redis://localhost:6379/0"
    assert m.environment(gemini=False).redis_url is None                       # no Gemini, no Redis
    monkeypatch.setenv("REDIS_URL", "redis://cache.example:6380/1")
    assert m.environment(gemini=True).redis_url.get_secret_value() == "redis://cache.example:6380/1"


def _load_run_repair():
    spec = importlib.util.spec_from_file_location("run_repair_redis", ROOT / "scripts" / "run_repair.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_r3_run_repair_takes_redis_url_from_the_shell_or_localhost_never_from_dotenv(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "REDIS_URL", "redis://redis:6379/0")         # what .env carries
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert _load_run_repair().REDIS_URL == "redis://localhost:6379/0"
    monkeypatch.setenv("REDIS_URL", "redis://cache.example:6380/1")
    assert _load_run_repair().REDIS_URL == "redis://cache.example:6380/1"


# --- Review of 25 Nov: a deployment that fails after a successful conversion -----------------------

class _DeployFailsFor:
    """A deployer that accepts every object except ``broken``, for which the target refuses."""

    def __init__(self, broken: str, error: Exception):
        self.broken, self.error, self.deployed = broken, error, []

    def deploy(self, code, target):
        from app.migration.postgres_deployer import DeployResult

        if target is not None and target.name.lower() == self.broken:
            raise self.error
        self.deployed.append(target.name.lower() if target is not None else None)
        return DeployResult(ok=True)


def _real_converter_stages(deployer):
    from app.migration.converter import OracleToPostgresConverter
    from app.orchestration.stages import ObjectStages
    from tests.test_pipeline_engine import FakeStages

    validate = FakeStages().validate               # every test passes once the object is deployed

    @contextlib.contextmanager
    def stages(env, objects, options, llm):
        yield ObjectStages(converter=OracleToPostgresConverter(deployer, objects), validate=validate,
                           oracle_answers="recorded", stand_in=True)
    return stages


def test_a_failed_deployment_needs_a_human_blocks_its_dependents_and_spares_the_rest():
    """The real converter translates every object; the deployer then fails for ``a``. A failed
    deployment is not an engine crash: the converter reports it (compiled_ok False, the deployer's
    error kept), the repair loop retries, and the object ends needs_human with that evidence.
    ``b`` (calls a) and ``c`` (calls b) are not converted, blocked by a only; ``d`` carries on."""
    from app.contracts import ObjectStatus
    from tests.test_pipeline_engine import run
    from tests.test_pipeline_g5 import TABLE, p, proc

    files = {"t.sql": TABLE, "a.sql": proc("a", "UPDATE t SET v = v + 1;"), "b.sql": proc("b", "a;"),
             "c.sql": proc("c", "b;"), "d.sql": proc("d", "UPDATE t SET v = 0;")}
    deployer = _DeployFailsFor("a", ConnectionError("server closed the connection unexpectedly"))
    result = run(files, stages=_real_converter_stages(deployer))

    a = result.outcome(p("a"))
    assert a.status is ObjectStatus.NEEDS_HUMAN
    assert a.repair.attempts and all(not att.compiled_ok for att in a.repair.attempts)
    assert "Deployer error: ConnectionError" in a.repair.attempts[-1].compile_error
    for blocked in ("b", "c"):
        outcome = result.outcome(p(blocked))
        assert outcome.status is ObjectStatus.NOT_CONVERTED and outcome.blocked_by == [p("a")]
    assert result.outcome(p("d")).status is ObjectStatus.PASSED
    assert "d" in deployer.deployed and "b" not in deployer.deployed and "c" not in deployer.deployed
    (ticket,) = [t for t in result.tickets if t.object_id == p("a")]
    assert ticket.blocks == [p("b"), p("c")] and "Deployer error" in ticket.evidence.last_error



# --- Review of 25 Nov: development defaults stay in development; one Redis name -------------------

def test_outside_development_the_app_refuses_its_built_in_connection_defaults():
    from pydantic import ValidationError

    from app.config import DEVELOPMENT_DEFAULTS, Settings

    assert Settings(_env_file=None).ORACLE_PASSWORD == "legacy"            # development: unchanged
    with pytest.raises(ValidationError) as bad:                              # any settings error, before
        Settings(_env_file=None, ORACLE_PASSWORD="hunter2", GEMINI_TIMEOUT_SECONDS=1)
    assert "hunter2" not in str(bad.value)                                   # this echoed the password
    for env in ("pilot", "production"):
        with pytest.raises(ValidationError) as refused:
            Settings(_env_file=None, PV_ENV=env, ORACLE_DSN="db:1521/X")
        message = str(refused.value)
        assert f"PV_ENV={env}" in message and "db:1521" not in message       # names, never values
        assert all(name in message for name in DEVELOPMENT_DEFAULTS if name != "ORACLE_DSN")
    explicit = {name: f"set-{name.lower()}" for name in DEVELOPMENT_DEFAULTS}
    assert Settings(_env_file=None, PV_ENV="production", **explicit).ORACLE_USER == "set-oracle_user"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, PV_ENV="staging")                             # only the three values


def test_outside_development_migrate_py_refuses_its_localhost_defaults(monkeypatch, tmp_path, capsys):
    from tests.test_migrate_cli import SAMPLE as FILES
    from tests.test_migrate_cli import _load, folder

    m = _load()
    for name in m.HOST_DEFAULTS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(m.settings, "PV_ENV", "pilot")
    with pytest.raises(ValueError, match="PV_ENV=pilot: set ORACLE_DSN, ORACLE_USER, ORACLE_PASSWORD, "
                                         "TARGET_DEPLOYER_URL, TARGET_RUNNER_URL in the shell"):
        m.environment(gemini=False)
    assert m.main([str(folder(tmp_path, *FILES)), "-o", str(tmp_path / "out")]) == m.EXIT_NOT_RUN
    assert "Nothing was run" in capsys.readouterr().out and not (tmp_path / "out").exists()
    for name in m.HOST_DEFAULTS:
        monkeypatch.setenv(name, "postgresql://u:p@db:5432/t" if name.endswith("_URL") else "x")
    assert m.environment(gemini=True).oracle_user == "x"                       # all given: runs


def test_outside_development_run_repair_py_refuses_its_localhost_defaults(monkeypatch, capsys):
    script = _load_run_repair()
    for name in ("ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD", "TARGET_DEPLOYER_URL", "TARGET_RUNNER_URL",
                 "TARGET_DATABASE_URL_HOST", "REDIS_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(script.settings, "PV_ENV", "production")
    monkeypatch.setattr("sys.argv", ["run_repair.py", "all"])
    assert script.main() == script.EXIT_NOT_RUN
    out = capsys.readouterr().out
    assert "PV_ENV=production: set ORACLE_DSN" in out and "Nothing was run" in out


def _load_check_env():
    spec = importlib.util.spec_from_file_location("check_env_redis", ROOT / "scripts" / "check_env.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_check_env_reads_redis_url_like_the_other_scripts_and_still_accepts_the_old_name(monkeypatch, capsys):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("REDIS_URL_HOST", raising=False)
    assert _load_check_env().REDIS_URL == "redis://localhost:6379/0"
    monkeypatch.setenv("REDIS_URL", "redis://cache.example:6380/1")
    monkeypatch.setenv("REDIS_URL_HOST", "redis://old.example:6379/0")
    assert _load_check_env().REDIS_URL == "redis://cache.example:6380/1"       # the shared name wins
    monkeypatch.delenv("REDIS_URL")
    capsys.readouterr()
    assert _load_check_env().REDIS_URL == "redis://old.example:6379/0"
    assert "REDIS_URL_HOST is deprecated; set REDIS_URL instead" in capsys.readouterr().out


# --- Review of 25 Nov: old vs new run_repair.py (comparison on the sample, recorded Oracle answers) ---

def test_run_repair_names_stopped_and_not_converted_objects_together():
    """Found by comparing run_repair.py before and after M1: when an object was blocked (not
    converted), the exit line named only it and dropped the objects that stopped. Exit 1 either way."""
    from app.contracts import RepairOutcome
    from tests.test_validation_7b import _run

    script = _load_run_repair()
    runs = [_run("a", RepairOutcome.PASSED), _run("trg", RepairOutcome.NEEDS_HUMAN)]
    code, why = script.exit_status(runs, ["procedure:legacy.apply_raise"])
    assert code == script.EXIT_NEEDS_HUMAN
    assert why == ("Exit 1 (NEEDS HUMAN): 1 object(s) stopped: trg; "
                   "1 object(s) were not converted: procedure:legacy.apply_raise.")
    code, why = script.exit_status([_run("a", RepairOutcome.PASSED)], ["procedure:legacy.b"])
    assert code == script.EXIT_NEEDS_HUMAN and why.endswith("1 object(s) were not converted: procedure:legacy.b.")
    assert script.exit_status([], ["procedure:legacy.b"])[0] == script.EXIT_NEEDS_HUMAN    # blocked: not "not run"
    assert script.exit_status([_run("a", RepairOutcome.PASSED)])[0] == script.EXIT_ALL_PASSED


# --- Review of 25 Nov, v3: fail-safe PV_ENV, real process start-up, dev scripts, logging, exit 4 -----

import os  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402

CONNECTION = ("APP_DATABASE_URL", "TARGET_DATABASE_URL", "ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD", "REDIS_URL",
              "TARGET_DEPLOYER_URL", "TARGET_RUNNER_URL", "TARGET_DATABASE_URL_HOST", "APP_DATABASE_URL_HOST",
              "REDIS_URL_HOST", "PV_ENV")
SECRET_VALUE = "hunter2-must-not-print"


def _script(name: str, *args: str, cwd: Path, **env: str):
    """A fresh Python process, as a user starts the script: none of this test run's settings."""
    clean = {k: v for k, v in os.environ.items() if k not in CONNECTION}
    started = time.monotonic()
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / name), *args], cwd=cwd, capture_output=True,
                          text=True, timeout=120, env={**clean, **env})
    return done, time.monotonic() - started


def test_with_pv_env_unset_the_app_refuses_its_built_in_defaults(monkeypatch):
    """Fail safe: a machine is a development machine only when it says so."""
    from pydantic import ValidationError

    from app.config import Settings

    monkeypatch.delenv("PV_ENV", raising=False)
    with pytest.raises(ValidationError, match="PV_ENV is not set: set APP_DATABASE_URL"):
        Settings(_env_file=None)
    monkeypatch.setenv("PV_ENV", "development")
    assert Settings(_env_file=None).ORACLE_USER == "legacy"


@pytest.mark.parametrize("script", ["migrate.py", "run_repair.py"])
@pytest.mark.parametrize("pv_env", [None, "production"])
def test_a_fresh_process_without_its_settings_stops_cleanly(script, pv_env, tmp_path):
    """Before: Settings is built when the script imports app.config, so a refused configuration
    surfaced as an import-time traceback, not the documented exit 2. No connection is attempted
    (nothing is reachable at the given address, and the process ends at once), and the one
    connection setting given, a password, is never printed."""
    args = [str(ROOT / "samples" / "oracle"), "-o", str(tmp_path / "out")] if script == "migrate.py" else ["all"]
    env = {"ORACLE_PASSWORD": SECRET_VALUE, **({"PV_ENV": pv_env} if pv_env else {})}
    done, seconds = _script(script, *args, cwd=tmp_path, **env)      # tmp_path: no .env to read
    out = done.stdout + done.stderr
    assert done.returncode == 2, out
    assert "The configuration was refused: " in done.stdout and "Nothing was run." in done.stdout
    assert ("PV_ENV=production" if pv_env else "PV_ENV is not set") in done.stdout
    assert "Traceback" not in out and SECRET_VALUE not in out
    assert not (tmp_path / "out").exists() and seconds < 60


def test_a_fresh_migrate_process_with_app_settings_but_no_shell_connection_stops_cleanly(tmp_path):
    """The second layer: app settings given (production), migrate.py's own connection settings not."""
    given = {name: f"postgresql://app:{SECRET_VALUE}@127.0.0.1:1/x" if name.endswith("_URL") else SECRET_VALUE
             for name in ("APP_DATABASE_URL", "TARGET_DATABASE_URL", "ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD",
                          "REDIS_URL")}
    done, _ = _script("migrate.py", str(ROOT / "samples" / "oracle"), "-o", str(tmp_path / "out"), cwd=tmp_path,
                      PV_ENV="production", **{k: v for k, v in given.items() if k not in ("ORACLE_DSN", "ORACLE_USER")},
                      ORACLE_DSN="127.0.0.1:1/x", ORACLE_USER="LEGACY_PROD")
    out = done.stdout + done.stderr
    assert done.returncode == 2, out
    assert "PV_ENV=production: set TARGET_DEPLOYER_URL, TARGET_RUNNER_URL in the shell" in done.stdout
    assert "Traceback" not in out and SECRET_VALUE not in out


@pytest.mark.parametrize("script", ["seed_oracle.py", "seed_target.py", "setup_target_roles.py", "check_env.py"])
@pytest.mark.parametrize("pv_env", [None, "production"])
def test_development_scripts_refuse_to_run_outside_development(script, pv_env, tmp_path):
    """They drop and recreate sample objects with built-in passwords. Each stops before connecting:
    every address given points nowhere, so a connection attempt would show as an error."""
    nowhere = {"ORACLE_DSN": "127.0.0.1:1/x", "TARGET_DATABASE_URL_HOST": "postgresql://u:p@127.0.0.1:1/x",
               "APP_DATABASE_URL_HOST": "postgresql://u:p@127.0.0.1:1/x", "REDIS_URL": "redis://127.0.0.1:1/0"}
    done, seconds = _script(script, cwd=tmp_path, **nowhere, **({"PV_ENV": pv_env} if pv_env else {}))
    out = done.stdout + done.stderr
    assert done.returncode == 2, out
    assert f"{script} is a development-only tool" in done.stdout and "Nothing was changed." in done.stdout
    assert ("PV_ENV is production" if pv_env else "PV_ENV is not set") in done.stdout
    assert "Traceback" not in out and "refused" not in out.lower() and seconds < 30


def test_the_development_guard_reads_pv_env_from_the_shell_then_the_repository_env_file(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import dev_only
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    monkeypatch.setattr(dev_only, "ROOT", tmp_path)
    monkeypatch.delenv("PV_ENV", raising=False)
    assert dev_only.environment() is None                                   # no shell value, no .env
    (tmp_path / ".env").write_text("# local\nPV_ENV=development   # this laptop\n", encoding="utf-8")
    assert dev_only.environment() == "development"
    monkeypatch.setenv("PV_ENV", "production")
    assert dev_only.environment() == "production"                            # the shell wins


def test_an_engine_error_is_logged_without_its_message(caplog):
    """log.exception printed the exception's message and traceback; a driver's message can carry a
    connection string. The log now has the object, the type and the frames, never the message."""
    import logging

    from app.contracts import ObjectStatus
    from tests.test_pipeline_engine import FakeStages, run
    from tests.test_pipeline_g5 import TABLE, p, proc

    class _Leaky(FakeStages):
        def convert(self, obj, feedback=None, *, context=None, run_id=None):
            if obj.object_id in self.boom:
                raise RuntimeError(f"could not connect to postgresql://deployer:{SECRET_VALUE}@db:5432/target")
            return super().convert(obj, feedback, context=context, run_id=run_id)

    files = {"t.sql": TABLE, "a.sql": proc("a", "SELECT COUNT(*) INTO x FROM t;")}
    with caplog.at_level(logging.DEBUG):
        result = run(files, stages=_Leaky(boom={p("a")}))
    assert result.outcome(p("a")).status is ObjectStatus.ERROR
    logged = "\n".join(r.getMessage() + (str(r.exc_info) if r.exc_info else "") for r in caplog.records)
    assert f"engine error on {p('a')}: RuntimeError" in logged and "in convert" in logged
    assert SECRET_VALUE not in logged and "deployer:" not in logged


def test_run_repair_exits_4_when_the_engine_crashes(monkeypatch, capsys):
    """migrate.py's failure contract, now in run_repair.py too: never a traceback, never exit 1."""
    script = _load_run_repair()

    def crash(*args, **kwargs):
        raise ConnectionError(f"server closed the connection: postgresql://u:{SECRET_VALUE}@db/x")

    monkeypatch.setattr(script, "run_real", crash)
    monkeypatch.setattr("sys.argv", ["run_repair.py", "all", "--converter", "real"])
    monkeypatch.setitem(sys.modules, "oracledb", type(sys)("oracledb"))
    assert script.main() == script.EXIT_FAILED == 4
    out = capsys.readouterr().out
    assert "Exit 4 (FAILED): the run stopped unexpectedly (ConnectionError)" in out and SECRET_VALUE not in out


# --- Review of 25 Nov, v3 round: no development fallback anywhere, empty PV_ENV fails closed ---------

def test_docker_compose_sets_no_pv_env_of_its_own():
    """v3 set PV_ENV: ${PV_ENV:-development} for the api and worker, so the same compose file run
    without PV_ENV became development. Now compose passes .env through and sets nothing: a stack
    started without PV_ENV refuses to start (app/config.py) instead of assuming development."""
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "PV_ENV" not in compose
    assert ":-development" not in compose


@pytest.mark.parametrize("shell_value", ["", "   ", "Development", "prod"])
def test_the_development_guard_refuses_an_empty_or_unknown_shell_value_even_if_env_says_development(
        shell_value, tmp_path, monkeypatch):
    """A PV_ENV present in the shell decides, even empty: it never falls back to a permissive .env."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import dev_only
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    monkeypatch.setattr(dev_only, "ROOT", tmp_path)
    (tmp_path / ".env").write_text("PV_ENV=development\n", encoding="utf-8")
    monkeypatch.setenv("PV_ENV", shell_value)
    assert dev_only.environment() != "development"
    with pytest.raises(SystemExit) as stopped:
        dev_only.require_development("seed_target.py")
    assert stopped.value.code == 2


def test_an_empty_pv_env_stops_a_development_script_in_a_fresh_process(tmp_path):
    done, _ = _script("seed_target.py", cwd=tmp_path, PV_ENV="")
    assert done.returncode == 2 and "PV_ENV is empty" in done.stdout and "Nothing was changed." in done.stdout


def test_the_scripts_say_their_connection_settings_come_from_the_shell_only(monkeypatch):
    """By design (F6): migrate.py and run_repair.py never read these from .env (Docker host names).
    The refusal says so, so a deployment with them only in .env learns why at once."""
    from tests.test_migrate_cli import _load

    m = _load()
    for name in m.HOST_DEFAULTS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(m.settings, "PV_ENV", "production")
    with pytest.raises(ValueError, match=r"in the shell \(this script never reads them from \.env\)"):
        m.environment(gemini=False)
