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
    monkeypatch.setattr(m, "PreparedTargetSchema", FakeSchemaMigrator)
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
