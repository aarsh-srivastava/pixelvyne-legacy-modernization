"""scripts/migrate.py (M1): readiness first, then the run; JSON and HTML out; exit codes; no secrets.

The engine runs with the fake converter and schema migrator from test_pipeline_engine.py, so
nothing here needs Oracle or PostgreSQL.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

from app.contracts import MigrationRun
from app.orchestration.pipeline import PipelineEngine
from tests.contract_fakes import FakeSchemaMigrator
from tests.test_pipeline_engine import FakeStages, one_test

ROOT = Path(__file__).resolve().parents[2]
SECRETS = {"ORACLE_PASSWORD": "sentinel-ora-pw", "TARGET_DEPLOYER_URL": "postgresql://pv_deployer:sentinel-dep-pw@h/t",
           "TARGET_RUNNER_URL": "postgresql://pv_runner:sentinel-run-pw@h/t"}


def _load():
    spec = importlib.util.spec_from_file_location("migrate_cli", ROOT / "scripts" / "migrate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # These tests' URLs reach no server, so the live-run lock is stubbed here. The real lock, CLI and
    # worker together, is tested on PostgreSQL in test_live_engine_worker.py.
    module.live_target_lock = lambda env: contextlib.nullcontext()
    return module


@pytest.fixture
def cli(monkeypatch):
    module = _load()
    stages = FakeStages()
    monkeypatch.setattr(module, "PipelineEngine", lambda *a, **k: PipelineEngine(
        stages, oracle_answers="recorded", tests_for=one_test, redis_check=lambda url: None,
        gemini_configured=lambda: True))
    monkeypatch.setattr(module, "schema_migrator", lambda *_: FakeSchemaMigrator())
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")
    module.stages = stages
    return module


def folder(tmp_path: Path, *names: str) -> Path:
    out = tmp_path / "sql"
    out.mkdir()
    for name in names:
        shutil.copy(ROOT / "samples" / "oracle" / name, out / name)
    return out


SAMPLE = sorted(p.name for p in (ROOT / "samples" / "oracle").glob("*.sql"))


def test_a_run_prints_readiness_first_and_writes_the_run_and_the_report(cli, tmp_path, capsys):
    code = cli.main([str(folder(tmp_path, *SAMPLE)), "-o", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert code == cli.EXIT_ALL_PASSED, out
    assert out.index("Readiness: 16 object(s) can proceed, 0 cannot.") < out.index("[1/")
    assert "SEMANTIC_RISK" in out and "05_procedures.sql:81" in out
    run = MigrationRun.model_validate_json((tmp_path / "out" / "migration_run.json").read_text(encoding="utf-8"))
    assert len(run.objects) == 16 and run.readiness.can_proceed
    assert (tmp_path / "out" / "migration_report.html").read_text(encoding="utf-8").startswith("<!doctype html>")
    assert "Exit 0 (ALL PASSED)" in out


def test_only_the_procedures_lists_what_is_missing_and_converts_nothing(cli, tmp_path, capsys):
    code = cli.main([str(folder(tmp_path, "05_procedures.sql")), "-o", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert code == cli.EXIT_NEEDS_HUMAN and cli.stages.converted == []
    assert "Readiness: 0 object(s) can proceed, 3 cannot." in out
    assert "STOPPED  procedure:legacy.calc_bonus  (blocked by unresolved:legacy.employees" in out
    assert out.index("STOPPED") < out.index("Wrote")
    report = (tmp_path / "out" / "migration_report.html").read_text(encoding="utf-8")   # nothing converted: still a report
    assert "No object was converted" in report and "<h2>Readiness</h2>" in report


def test_unusable_input_runs_nothing(cli, tmp_path, capsys):
    sql = folder(tmp_path, "04_functions.sql")
    shutil.copy(sql / "04_functions.sql", sql / "04_again.sql")
    assert cli.main([str(sql), "-o", str(tmp_path / "out")]) == cli.EXIT_NOT_RUN
    out = capsys.readouterr().out
    assert "The input cannot be migrated" in out and "Duplicate definitions" in out
    assert cli.stages.converted == [] and not (tmp_path / "out").exists()
    assert cli.main([str(tmp_path / "nowhere")]) == cli.EXIT_NOT_RUN


def test_selected_objects_only_and_the_exit_code_ignores_unselected_ones(cli, tmp_path, capsys):
    code = cli.main([str(folder(tmp_path, *SAMPLE)), "-o", str(tmp_path / "out"), "--objects", "calc_bonus"])
    assert code == cli.EXIT_ALL_PASSED and cli.stages.converted == ["procedure:legacy.calc_bonus"]


def test_a_target_that_is_not_ready_is_exit_2(cli, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "schema_migrator", lambda *_: FakeSchemaMigrator(missing={"table:legacy.employees"}))
    assert cli.main([str(folder(tmp_path, *SAMPLE)), "-o", str(tmp_path / "out")]) == cli.EXIT_NOT_RUN
    out = capsys.readouterr().out
    assert "The target is not ready. Nothing was converted and Gemini was not called" in out
    assert "table:legacy.employees is missing" in out


def test_no_secret_in_the_output_the_run_or_the_report(cli, tmp_path, capsys):
    cli.main([str(folder(tmp_path, *SAMPLE)), "-o", str(tmp_path / "out")])
    texts = [capsys.readouterr().out] + [p.read_text(encoding="utf-8") for p in (tmp_path / "out").iterdir()]
    for text in texts:
        assert not [s for s in ("sentinel-ora-pw", "sentinel-dep-pw", "sentinel-run-pw") if s in text]
    json.loads((tmp_path / "out" / "migration_run.json").read_text(encoding="utf-8"))


def test_connections_default_to_localhost_like_run_repair_not_to_the_docker_names_in_env(monkeypatch):
    # .env holds ORACLE_DSN=oracle:1521/FREEPDB1, which only resolves inside Docker; a laptop run
    # failed with getaddrinfo when migrate.py took it from settings (Tarun's live run, 23 Nov).
    module = _load()
    for name in module.HOST_DEFAULTS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")
    monkeypatch.setattr(module.settings, "ORACLE_DSN", "oracle:1521/FREEPDB1")
    env = module.environment(gemini=False)
    assert env.oracle_dsn == "localhost:1521/FREEPDB1" and env.oracle_user == "legacy"
    assert "localhost:5433" in env.deployer_url.get_secret_value() and env.redis_url is None
    rr = (ROOT / "scripts" / "run_repair.py").read_text(encoding="utf-8")
    for name, value in module.HOST_DEFAULTS.items():
        assert f'os.getenv("{name}", "{value}")' in rr     # the same defaults as run_repair.py
    monkeypatch.setenv("ORACLE_DSN", "dbhost:1521/X")
    assert module.environment(gemini=False).oracle_dsn == "dbhost:1521/X"


def test_a_budget_without_gemini_is_refused_before_anything_runs(cli, tmp_path, capsys):
    # --gemini-budget alone is ignored (Gemini off); --gemini with a zero budget is refused.
    assert cli.main([str(folder(tmp_path, *SAMPLE)), "--gemini", "--gemini-budget", "0",
                     "-o", str(tmp_path / "out")]) == cli.EXIT_NOT_RUN
    assert "with gemini on, state a request budget of at least 1" in capsys.readouterr().out
    assert cli.stages.converted == []


# ---------------------------------------------------------------- P0: the worker's safeguards (11 Dec)

@pytest.mark.parametrize("value", [None, "", "false", "0", "no", "maybe"])
def test_a_live_run_needs_the_non_production_confirmation(cli, tmp_path, capsys, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("PV_ORACLE_NON_PRODUCTION", raising=False)
    else:
        monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", value)
    assert cli.main([str(folder(tmp_path, *SAMPLE)), "-o", str(tmp_path / "out")]) == cli.EXIT_NOT_RUN
    out = capsys.readouterr().out
    assert "non-production copy of Oracle" in out and "Nothing was run." in out
    assert cli.stages.llm == "not opened" and not (tmp_path / "out").exists()


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes", "on"])
def test_the_confirmation_reads_like_the_worker_setting(cli, tmp_path, monkeypatch, value):
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", value)
    assert cli.environment(gemini=False).oracle_dsn


def test_a_target_in_use_by_another_live_run_is_not_run(cli, tmp_path, capsys, monkeypatch):
    from app.orchestration.live_engine import BUSY, LiveRunRefused

    @contextlib.contextmanager
    def busy(env):
        raise LiveRunRefused(BUSY)
        yield
    monkeypatch.setattr(cli, "live_target_lock", busy)
    assert cli.main([str(folder(tmp_path, *SAMPLE)), "-o", str(tmp_path / "out")]) == cli.EXIT_NOT_RUN
    assert BUSY in capsys.readouterr().out and cli.stages.llm == "not opened"


def test_tables_that_could_not_be_migrated_are_exit_4_with_a_run_file(cli, tmp_path, monkeypatch, capsys):
    from app.contracts import SchemaMigrationResult, SchemaObjectOutcome

    class Failing:
        def migrate(self, sources, env, *, expected_tables, expected_sequences):
            return SchemaMigrationResult(mode="migrated", migrator="m", database=env.database_name, problems=["a cause"], objects=[
                SchemaObjectOutcome(object_id=i, status="failed", reason="r") for i in expected_tables + expected_sequences])

    monkeypatch.setattr(cli, "schema_migrator", lambda *_: Failing())
    code = cli.main([str(folder(tmp_path, *SAMPLE)), "-o", str(tmp_path / "out"), "--with-generated"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_FAILED and cli.stages.converted == []
    assert "The tables could not be migrated" in out and "  - a cause" in out and "Exit 4 (FAILED)" in out
    assert "generated" not in out.lower()
    run = json.loads((tmp_path / "out" / "migration_run.json").read_text(encoding="utf-8"))
    assert run["status"] == "failed" and run["problems"] == ["a cause"]


@pytest.mark.parametrize("word, says", [("copy", "PV_TARGET_PREPARATION must be"), ("", "PV_TARGET_PREPARATION must be"),
                                        ("migrate", "needs TARGET_SCHEMA_OWNER_URL")])
def test_an_unusable_choice_of_who_makes_the_tables_runs_nothing(cli, tmp_path, monkeypatch, capsys, word, says):
    from app.orchestration.live_engine import schema_migrator

    monkeypatch.setattr(cli, "schema_migrator", schema_migrator)
    monkeypatch.setenv("PV_TARGET_PREPARATION", word)
    monkeypatch.delenv("TARGET_SCHEMA_OWNER_URL", raising=False)
    assert cli.main([str(folder(tmp_path, *SAMPLE)), "-o", str(tmp_path / "out")]) == cli.EXIT_NOT_RUN
    assert says in capsys.readouterr().out and cli.stages.converted == [] and not (tmp_path / "out").exists()
