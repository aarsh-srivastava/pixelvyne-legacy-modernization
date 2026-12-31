"""Regression tests for the issues confirmed in the review of 24 Nov (Aarsh's review request).

Each test failed, or would have, before its fix: see the review document for the evidence.
R1 contract: blocked_by roots. R2 migrate.py: a crash is not exit 1. R3 migrate.py: where the
connection settings come from. M2-R1 sampling both ends / keys in use (Aarsh's item 6).
M2-R2 noise columns. M2-R3 %TYPE parameters and coverage gaps. M2-R4 unique ids.
M2-R5 --with-generated: driver errors are not differences.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.contracts import MigrationRun, ObjectOutcome, RunMetrics, SchemaMigrationResult
from app.contracts.models import ExecutionError, ExecutionResult
from app.parsers.oracle_parser import parse_sources
from app.validation import generic
from tests.test_generic_m2 import (
    CALC_BONUS, CASES, COLUMNS, GET_EMP_GRADE, MONTHLY_PAYROLL, OBJECTS, SAMPLE, SEED_SAMPLE,
)


@pytest.fixture(autouse=True)
def _oracle_is_a_non_production_copy(monkeypatch):
    """migrate.py refuses live runs without this confirmation (P0); these tests are not about it."""
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")


FIXTURE = Path(__file__).parent / "fixtures" / "migration_run_sample.json"


# --- R1: the contract refuses blocked_by that names no real root ----------------------------------

def _run_with(mutate) -> dict:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    mutate(data)
    objs = [ObjectOutcome.model_validate(o) for o in data["objects"]]
    schema = SchemaMigrationResult.model_validate(data["schema_result"])
    data["metrics"] = json.loads(RunMetrics.of(objs, schema, len(data["discovered"])).model_dump_json())
    return data


def _block(data, object_id, roots):
    outcome = next(o for o in data["objects"] if o["object_id"] == object_id)
    outcome.update(status="not_converted", repair=None, blocked_by=roots, category=None,
                   reason="Not attempted: depends on another object.")


@pytest.mark.parametrize(("roots", "message"), [
    (["function:legacy.get_emp_grade"], "which ended passed"),               # E1: the root passed
    (["function:legacy.top_earners"], "cannot block itself"),                 # E2: itself
    (["procedure:legacy.ghost"], "which was not discovered"),                 # E3: never discovered
    (["unresolved:legacy.ghost"], "only the readiness report blocks on an unresolved"),
])
def test_r1_blocked_by_must_name_a_real_root(roots, message):
    data = _run_with(lambda d: _block(d, "function:legacy.top_earners", roots))
    with pytest.raises(ValueError, match=message):
        MigrationRun.model_validate(data)


def test_r1_a_root_is_never_itself_blocked_and_real_roots_are_accepted():
    def chain(data):
        _block(data, "function:legacy.top_earners", ["function:legacy.get_emp_grade"])
        _block(data, "function:legacy.get_emp_grade", ["view:legacy.org_chart"])   # org_chart: needs_human
    with pytest.raises(ValueError, match="which ended not_converted: .*blocked_by names root causes"):
        MigrationRun.model_validate(_run_with(chain))
    def real_root(data):
        _block(data, "function:legacy.get_emp_grade", ["view:legacy.org_chart"])
        next(t for t in data["tickets"] if t["object_id"] == "view:legacy.org_chart")["blocks"] = [
            "function:legacy.get_emp_grade"]
    good = _run_with(real_root)
    assert MigrationRun.model_validate(good).outcome("function:legacy.get_emp_grade").blocked_by == [
        "view:legacy.org_chart"]
    MigrationRun.model_validate(json.loads(FIXTURE.read_text(encoding="utf-8")))   # the fixture stays valid


def test_r1_a_not_converted_object_has_no_gemini_calls():
    call = dict(model="gemini-x", attempt=1, elapsed_ms=10, outcome="ok", timeout_s=30, prompt_chars=10,
                response_chars=5, cache="stored")
    with pytest.raises(ValueError, match="never reached the converter: it has no Gemini calls"):
        ObjectOutcome(object_id="view:legacy.org_chart", type="view", route="gemini", status="not_converted",
                      reason="Not attempted: depends on procedure:legacy.calc_bonus (needs_human).",
                      blocked_by=["procedure:legacy.calc_bonus"], gemini_calls=[call])


# --- R2 / R3: migrate.py ----------------------------------------------------------------------------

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
    # REDIS_URL is a laptop default like the other five (M1 v5, the reviewed version): .env is not read.
    monkeypatch.setattr(m.settings, "REDIS_URL", "redis://redis:6379/0")
    assert m.environment(gemini=True).redis_url.get_secret_value() == "redis://localhost:6379/0"
    assert "NOT read for" in m.__doc__ and "REDIS_URL" in m.__doc__


# --- M2-R1: sampling both ends; keys in use (Aarsh's item 6) ----------------------------------------

class _Cursor:
    """Answers sample_data's queries from {(table, column): sorted values} and a template row."""

    def __init__(self, table):
        self.table, self.sql, self.result = table, [], []

    def execute(self, sql, *args):
        self.sql.append(sql)
        column = sql.split("SELECT DISTINCT ")[1].split(" ")[0] if "DISTINCT" in sql else None
        count = int(sql.split("FETCH FIRST ")[1].split(" ")[0])
        values = sorted(self.table.get(column, []), reverse="DESC" in sql)
        self.result = [(v,) for v in values[:count]] if column else [(1,)]

    def fetchall(self):
        return self.result

    def fetchone(self):
        return None


def test_m2_r1_a_sample_holds_both_ends_of_a_large_column():
    cursor = _Cursor({"emp_id": list(range(101, 3101))})
    data = generic.sample_data(cursor, [("employees", "emp_id")], rows=50)
    sample = data.of("employees", "emp_id")
    assert len(sample) == 50 and sample[0] == 101 and sample[-1] == 3100 and list(sample) == sorted(sample)
    assert sum("ASC" in q for q in cursor.sql) == 1 and sum("DESC" in q for q in cursor.sql) == 1
    small = generic.sample_data(_Cursor({"emp_id": list(range(101, 112))}), [("employees", "emp_id")], rows=50)
    assert small.of("employees", "emp_id") == tuple(range(101, 112))   # a small column: every value, as before


def test_m2_r1_the_missing_key_and_fixture_keys_build_on_the_real_largest_key():
    data = generic.DataSample({**SEED_SAMPLE.values, "employees.emp_id": (101, 102, 3099, 3100)}, SEED_SAMPLE.rows)
    generated = generic.generate(OBJECTS, COLUMNS, data)
    missing = {c.inputs["p_emp_id"] for c in generated[GET_EMP_GRADE] if c.generation.category == "missing_key"}
    fixture = {c.fixture_rows["employees"][0]["emp_id"] for c in generated[MONTHLY_PAYROLL] if c.fixture_rows}
    assert missing == {4100} and min(fixture) == 5100


def test_m2_r1_keys_in_use_finds_clashing_missing_and_fixture_keys():
    first_50 = generic.DataSample({**SEED_SAMPLE.values, "employees.emp_id": tuple(range(101, 151))}, SEED_SAMPLE.rows)
    generated = generic.generate(OBJECTS, COLUMNS, first_50)       # what the old sampling produced on 3,000 rows
    real = set(range(101, 3101))
    clash = generic.keys_in_use(OBJECTS, generated, first_50, lambda t, c, v: t == "employees" and v in real)
    assert {CASES_BY(generated, k) for k in clash} >= {"missing_key", "month_end"}
    assert any("missing key employees.emp_id = 1150 exists" in why for why in clash.values())
    assert any("fixture key employees.emp_id = 2150 exists" in why for why in clash.values())
    assert generic.keys_in_use(OBJECTS, generic.generate(OBJECTS, COLUMNS, SEED_SAMPLE), SEED_SAMPLE,
                               lambda t, c, v: v in set(range(101, 112))) == {}


def CASES_BY(generated, test_id):  # noqa: N802 - helper: the category of a test_id
    return next(c.generation.category for cases in generated.values() for c in cases if c.test_id == test_id)


def test_db_m2_r1_on_a_3000_row_table_no_generated_key_exists():
    psycopg = pytest.importorskip("psycopg")
    from tests.target_pg import ADMIN_URL

    try:
        conn = psycopg.connect(ADMIN_URL, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    with conn:
        conn.execute("""CREATE TEMP TABLE employees (emp_id int PRIMARY KEY, full_name text, email text, dept_id int,
                        manager_id int, hire_date date, base_salary numeric, perf_rating text, status text)""")
        conn.execute("""INSERT INTO employees SELECT 100 + g, 'E' || g, NULL, 10, NULL,
                        DATE '2015-01-01' + (g * 1.4)::int, 1000, 'B', 'ACTIVE' FROM generate_series(1, 3000) g""")
        data = generic.sample_data(conn.cursor(), generic.sample_columns(OBJECTS),
                                   templates=generic.templates_for(OBJECTS))
        assert data.of("employees", "emp_id")[-1] == 3100
        assert data.of("employees", "hire_date")[-1] == dt.datetime(2026, 7, 2)   # the newest date is sampled

        def exists(t, c, v):
            return conn.execute(f"SELECT 1 FROM {t} WHERE {c} = %s", (v,)).fetchone() is not None
        generated = generic.generate(OBJECTS, COLUMNS, data)
        assert generic.keys_in_use(OBJECTS, generated, data, exists) == {}
        conn.rollback()


# --- M2-R2: noise columns ------------------------------------------------------------------------------

TABLE = "CREATE TABLE logs (id NUMBER PRIMARY KEY, at DATE, msg VARCHAR2(100));\n"


@pytest.mark.parametrize(("code", "expected"), [
    ("CREATE OR REPLACE TRIGGER logs_bi BEFORE INSERT ON logs FOR EACH ROW\nBEGIN\n  :NEW.id := logs_seq.NEXTVAL;\n"
     "  :NEW.at := SYSDATE;\nEND;\n/\n", {"id", "at"}),
    ("CREATE OR REPLACE TRIGGER logs_bi BEFORE INSERT ON logs FOR EACH ROW\nBEGIN\n"
     "  SELECT logs_seq.NEXTVAL INTO :NEW.id FROM dual;\nEND;\n/\n", {"id"}),
    ("CREATE OR REPLACE PROCEDURE log_it (p_msg VARCHAR2) IS\nBEGIN\n"
     "  INSERT INTO logs VALUES (logs_seq.NEXTVAL, SYSDATE, p_msg);\nEND log_it;\n/\n", {"id", "at"}),
    ("CREATE OR REPLACE PROCEDURE log_it (p_msg VARCHAR2) IS\nBEGIN\n"
     "  INSERT INTO logs (id, at, msg) SELECT logs_seq.NEXTVAL, SYSDATE, p_msg FROM dual;\nEND log_it;\n/\n", {"id", "at"}),
    ("CREATE OR REPLACE PROCEDURE log_it (p_msg VARCHAR2) IS\nBEGIN\n"
     "  INSERT INTO logs (id, at, msg) VALUES (1, NVL(NULL, 0), p_msg);\nEND log_it;\n/\n", set()),
])
def test_m2_r2_noise_from_triggers_positional_inserts_and_insert_select(code, expected):
    found = generic.noise_columns(parse_sources({**SAMPLE, "t.sql": TABLE, "p.sql": code}))
    assert found.get("logs", set()) == expected


def test_m2_r2_identity_columns_are_noise_and_the_sample_is_unchanged():
    from app.validation.golden_tests import MASKED_COLUMNS

    ddl = "CREATE TABLE logs (id NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY, at DATE, msg VARCHAR2(100));\n"
    assert generic.noise_columns(parse_sources({**SAMPLE, "t.sql": ddl}))["logs"] == {"id"}
    assert generic.noise_columns(OBJECTS) == MASKED_COLUMNS


# --- M2-R3: %TYPE parameters; coverage gaps -------------------------------------------------------------

def test_m2_r3_a_type_anchored_parameter_gets_its_columns_values_not_only_null():
    source = {**SAMPLE, "p.sql": ("CREATE OR REPLACE FUNCTION salary_band (p_salary employees.base_salary%TYPE)"
                                  " RETURN VARCHAR2 IS\nBEGIN\n  RETURN CASE WHEN p_salary > 100000 THEN 'H' ELSE 'L' END;\n"
                                  "END salary_band;\n/\n")}
    objects = parse_sources(source)
    band = next(o for o in objects if o.name.lower() == "salary_band")
    assert band.params[0].oracle_type == "EMPLOYEES.BASE_SALARY%TYPE"   # decision 3: the parser keeps the anchor
    columns = generic.columns_of(objects)
    assert generic.param_type(band, band.params[0], columns).upper().startswith("NUMBER")
    cases = generic.generate(objects, columns, SEED_SAMPLE)[band.object_id]
    assert len(cases) >= 10 and Decimal("0.5") in {c.inputs["p_salary"] for c in cases}
    assert generic.coverage_gaps(objects, {band.object_id: cases}, columns) == {}


def test_m2_r3_an_unknown_type_is_reported_as_a_coverage_gap():
    source = {**SAMPLE, "p.sql": ("CREATE OR REPLACE FUNCTION flag_it (p_flag BOOLEAN) RETURN NUMBER IS\n"
                                  "BEGIN\n  RETURN 1;\nEND flag_it;\n/\n")}
    objects = parse_sources(source)
    generated = generic.generate(objects, generic.columns_of(objects), SEED_SAMPLE)
    gaps = generic.coverage_gaps(objects, generated, generic.columns_of(objects))
    (why,) = [v for k, v in gaps.items() if k.endswith("flag_it")]
    assert "p_flag (BOOLEAN)" in why and "fewer than 10" in why
    assert generic.coverage_gaps(OBJECTS, generic.generate(OBJECTS, COLUMNS, SEED_SAMPLE), COLUMNS) == {}


# --- M2-R4: unique ids ----------------------------------------------------------------------------------

def test_m2_r4_colliding_test_ids_are_refused(monkeypatch):
    monkeypatch.setattr(generic, "_case_id", lambda obj, category, inputs, fixtures=None: "m2-same")
    with pytest.raises(ValueError, match="generated test_ids collide: m2-same"):
        generic.generate(OBJECTS, COLUMNS, SEED_SAMPLE)


# --- M2-R5: --with-generated, a driver error is not a difference -----------------------------------------

class _Ora:
    opened = 0

    def __init__(self):
        _Ora.opened += 1

    def cursor(self):
        return _Cursor({"emp_id": list(range(101, 112)), "dept_id": [10, 20, 30]})

    def rollback(self):
        pass

    def close(self):
        pass


def test_m2_r5_an_oracle_time_out_is_retried_once_then_not_judged(monkeypatch):
    from app.contracts import ObjectStatus
    from app.validation.generic_run import run_generated

    bonus = [c for c in CASES if c.object_id == CALC_BONUS]
    timeout_twice, timeout_once = bonus[0].test_id, bonus[1].test_id
    seen: dict[str, int] = {}

    def oracle(conn, obj, case, tables, objs):
        seen[case.test_id] = seen.get(case.test_id, 0) + 1
        if case.test_id == timeout_twice or (case.test_id == timeout_once and seen[case.test_id] == 1):
            return ExecutionResult(engine="oracle", test_id=case.test_id,
                                   error=ExecutionError(code="DPY-4024", message="DPY-4024: call timeout"))
        return ExecutionResult(engine="oracle", test_id=case.test_id, return_value=1)

    def postgres(conn, obj, case, tables, objs):
        return ExecutionResult(engine="postgres", test_id=case.test_id, return_value=1)

    class _Pg:
        def rollback(self):
            pass

    monkeypatch.setattr(generic, "sample_data", lambda *a, **k: SEED_SAMPLE)
    statuses = {CALC_BONUS: ObjectStatus.PASSED}
    _Ora.opened = 0
    report = run_generated(OBJECTS, statuses, oracle_connect=_Ora, postgres_runner=_Pg(), run_oracle=oracle,
                           run_postgres=postgres, exists=lambda t, c, v: False)
    assert report.not_judged == {timeout_twice: "Oracle did not answer: DPY-4024"}
    assert seen[timeout_twice] == 2 and seen[timeout_once] == 2          # retried once, on a fresh session
    assert report.differences == []                                       # never counted as a difference
    assert report.per_object[CALC_BONUS] == {"cases": len(bonus) - 1, "passed": len(bonus) - 1, "differences": 0,
                                             "could_not_run": 0, "not_judged": 1}
    assert _Ora.opened == 1 + 3                                           # a fresh session after each error


# =====================================================================================================
# Follow-up of 25 Nov: the five points raised on the fixes patch.
# =====================================================================================================

# --- P1: a readiness-stopped object names only its readiness entry's roots, in any run status --------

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
        objs = [ObjectOutcome.model_validate(o) for o in data["objects"]]
        schema = SchemaMigrationResult.model_validate(data["schema_result"])
        data["metrics"] = json.loads(RunMetrics.of(objs, schema, len(data["discovered"])).model_dump_json())
        with pytest.raises(ValueError, match="procedure:legacy.a, which is itself blocked by procedure:legacy.b"):
            MigrationRun.model_validate(data)
    MigrationRun.model_validate(json.loads(result.model_dump_json()))   # as the engine wrote it


# --- P2: fixture rows for a table whose key cannot be checked fail closed -----------------------------

@pytest.mark.parametrize("keys", [(("emp_id", "dept_id"), set()), ((), set()), (("emp_id",), {("email",)})])
def test_p2_a_fixture_row_whose_key_cannot_be_checked_is_reported(monkeypatch, keys):
    generated = generic.generate(OBJECTS, COLUMNS, SEED_SAMPLE)
    real = generic.table_keys(OBJECTS)
    monkeypatch.setattr(generic, "table_keys", lambda objects: {**real, "employees": keys})
    clash = generic.keys_in_use(OBJECTS, generated, SEED_SAMPLE, lambda t, c, v: False)
    fixture_cases = {c.test_id for c in generated[MONTHLY_PAYROLL] if c.fixture_rows}
    assert fixture_cases and fixture_cases <= set(clash)
    assert all("cannot be checked" in clash[t] for t in fixture_cases)


def test_p2_the_generator_itself_makes_no_rows_for_such_tables():
    obj = BY_ID_ALL[MONTHLY_PAYROLL]
    for keys in ((("emp_id", "dept_id"), set()), (("emp_id",), {("email",)})):
        table_keys = {**generic.table_keys(OBJECTS), "employees": keys}
        assert generic.date_fixture_cases(obj, COLUMNS, table_keys, SEED_SAMPLE, [-6], {"p_run_date": None}) == []


BY_ID_ALL = {o.object_id: o for o in OBJECTS}


# --- P3: the sample's split at small sizes -----------------------------------------------------------

@pytest.mark.parametrize(("rows", "expected"), [
    (1, (110,)),                        # one value: the largest, never the smallest alone
    (2, (101, 110)),
    (3, (101, 109, 110)),
    (4, (101, 102, 109, 110)),
    (50, tuple(range(101, 111))),       # more rows asked than the column has: every value once
])
def test_p3_small_samples_always_hold_the_largest_value(rows, expected):
    data = generic.sample_data(_Cursor({"emp_id": list(range(101, 111))}), [("employees", "emp_id")], rows=rows)
    assert data.of("employees", "emp_id") == expected


@pytest.mark.parametrize("rows", [0, -1])
def test_p3_a_sample_of_no_values_is_refused(rows):
    with pytest.raises(ValueError, match="at least 1 value per column"):
        generic.sample_data(_Cursor({"emp_id": [101]}), [("employees", "emp_id")], rows=rows)


# --- P4: which errors are "no answer", and what happens to each (second follow-up: split by kind) -----

SESSION_LOST = ["HARNESS", "DPY-4024", "DPY-4011", "DPY-1001", "ORA-03113", "ORA-03114", "ORA-03135",
                "ORA-00028", "ORA-01012", "ORA-02396"]
OBJECT_MISSING_OR_INVALID = ["ORA-00942", "ORA-06550", "ORA-04063", "PLS-00201"]
ANSWERS = ["ORA-01438", "ORA-00001", "ORA-06502", "ORA-01403", "ORA-20001", "ORA-30004", "ORA-12345"]


class _Pg:
    def rollback(self):
        pass


def _run_one_failing(monkeypatch, oracle_code=None, pg_code=None, connect=None):
    from app.contracts import ObjectStatus
    from app.validation.generic_run import run_generated

    target_id = next(c.test_id for c in CASES if c.object_id == CALC_BONUS)
    calls: list[str] = []

    def oracle(conn, obj, case, tables, objs):
        calls.append(case.test_id)
        if case.test_id == target_id and oracle_code:
            return ExecutionResult(engine="oracle", test_id=case.test_id,
                                   error=ExecutionError(code=oracle_code, message=f"{oracle_code}: message"))
        return ExecutionResult(engine="oracle", test_id=case.test_id, return_value=1)

    def postgres(conn, obj, case, tables, objs):
        if case.test_id == target_id and pg_code:
            return ExecutionResult(engine="postgres", test_id=case.test_id,
                                   error=ExecutionError(code=pg_code, message=f"{pg_code}: message"))
        return ExecutionResult(engine="postgres", test_id=case.test_id, return_value=1)

    monkeypatch.setattr(generic, "sample_data", lambda *a, **k: SEED_SAMPLE)
    report = run_generated(OBJECTS, {CALC_BONUS: ObjectStatus.PASSED}, oracle_connect=connect or _Ora,
                           postgres_runner=_Pg(), run_oracle=oracle, run_postgres=postgres,
                           exists=lambda t, c, v: False)
    return report, target_id, calls


@pytest.mark.parametrize("code", SESSION_LOST + OBJECT_MISSING_OR_INVALID + ANSWERS)
def test_p4_each_oracle_error_is_retried_listed_or_judged_by_its_kind(monkeypatch, code):
    from app.validation.errors import is_harness_error
    from app.validation.generic_run import no_answer

    report, target_id, calls = _run_one_failing(monkeypatch, oracle_code=code)
    result = ExecutionResult(engine="oracle", test_id="t", error=ExecutionError(code=code, message=code))
    if code in SESSION_LOST:            # gone: retried once on a fresh session, then not judged
        assert no_answer(result, "oracle") == "session" and is_harness_error("oracle", result.error)
        assert report.not_judged == {target_id: f"Oracle did not answer: {code}"} and calls.count(target_id) == 2
        assert report.could_not_run == {} and report.differences == []
    elif code in OBJECT_MISSING_OR_INVALID:   # never dropped: listed with Oracle's message, not retried
        assert no_answer(result, "oracle") == "object"
        assert report.could_not_run == {target_id: f"Oracle could not run it: {code}: message"}
        assert calls.count(target_id) == 1 and report.not_judged == {} and report.differences == []
    else:                               # Oracle's answer: judged, never retried
        assert no_answer(result, "oracle") is None
        assert report.not_judged == {} and report.could_not_run == {} and calls.count(target_id) == 1
        assert [d.test_id for d in report.differences] == [target_id]     # an error vs a value


@pytest.mark.parametrize(("code", "bucket"), [("08006", "not_judged"), ("08003", "not_judged"), ("57P01", "not_judged"),
                                              ("HARNESS", "not_judged"), ("42883", "could_not_run"),
                                              ("42P01", "could_not_run")])
def test_p4_a_target_that_cannot_answer_is_never_a_difference(monkeypatch, code, bucket):
    report, target_id, _ = _run_one_failing(monkeypatch, pg_code=code)
    assert target_id in getattr(report, bucket) and report.differences == []
    other = report.could_not_run if bucket == "not_judged" else report.not_judged
    assert target_id not in other


def test_p4_a_reconnect_that_fails_ends_with_a_report_not_an_exception(monkeypatch):
    opened = []

    def connect():
        opened.append(1)
        if len(opened) > 1:   # the first session works; every reconnect fails
            raise ConnectionError("DPY-6005: cannot connect")
        return _Ora()

    report, target_id, calls = _run_one_failing(monkeypatch, oracle_code="ORA-01438", connect=connect)
    bonus = [c.test_id for c in CASES if c.object_id == CALC_BONUS]
    after = bonus[bonus.index(target_id) + 1:]
    assert len(opened) == 3                                        # the first, then two tries
    assert target_id not in report.not_judged                      # its own answer (ORA-01438) was judged
    assert all(report.not_judged[t] == "Oracle unreachable after a reconnect (ConnectionError)" for t in after)
    assert report.per_object[CALC_BONUS]["not_judged"] == len(after)


# --- P5: noise detection across formatting, comments, strings and quoted identifiers ------------------

T = "CREATE TABLE logs (id NUMBER PRIMARY KEY, at DATE, msg VARCHAR2(100));\n"
TQ = 'CREATE TABLE "LOGS" ("ID" NUMBER PRIMARY KEY, "AT" DATE, "MSG" VARCHAR2(100));\n'


def _proc(body):
    return f"CREATE OR REPLACE PROCEDURE log_it (p_msg VARCHAR2) IS\nBEGIN\n{body}\nEND log_it;\n/\n"


def _trg(body, table="logs"):
    return f"CREATE OR REPLACE TRIGGER logs_bi BEFORE INSERT ON {table} FOR EACH ROW\nBEGIN\n{body}\nEND;\n/\n"


@pytest.mark.parametrize(("ddl", "code", "expected"), [
    pytest.param(T, _proc("  insert into logs\n    (id,\n     at, msg)\n  values\n    (logs_seq.nextval,\n     sysdate, p_msg);"),
                 {"id", "at"}, id="lower-case-multi-line"),
    pytest.param(T, _proc("  INSERT /*+ APPEND */ INTO logs (id, at, msg) VALUES (logs_seq.NEXTVAL, SYSDATE, p_msg);"),
                 {"id", "at"}, id="hint-comment"),
    pytest.param(T, _proc("  INSERT INTO legacy.logs (id, at, msg) VALUES (legacy.logs_seq.NEXTVAL, SYSTIMESTAMP, p_msg);"),
                 {"id", "at"}, id="schema-qualified"),
    pytest.param(T, _proc("  INSERT INTO logs(id,at,msg)SELECT logs_seq.NEXTVAL,SYSDATE,p_msg FROM dual;"),
                 {"id", "at"}, id="select-without-spaces"),
    pytest.param(T, _proc("  INSERT INTO logs (id, at, msg) SELECT NVL(MAX(id), 0) + 1, TRUNC(SYSDATE, 'MM'), "
                          "SUBSTR(p_msg, 1, 10) FROM logs;"), {"at"}, id="select-nested-commas"),
    pytest.param(TQ, _proc('  INSERT INTO "LOGS" ("ID", "AT", "MSG") VALUES (logs_seq.NEXTVAL, SYSDATE, p_msg);'),
                 {"id", "at"}, id="quoted-insert"),
    pytest.param(TQ, _proc('  INSERT INTO "LOGS" VALUES (logs_seq.NEXTVAL, SYSDATE, p_msg);'),
                 {"id", "at"}, id="quoted-positional-insert"),
    pytest.param(T, _trg("  : new . id := logs_seq.nextval;\n  :new.at:=sysdate;"), {"id", "at"}, id="trigger-spacing"),
    pytest.param(T, _trg('  :NEW."ID" := logs_seq.NEXTVAL;'), {"id"}, id="trigger-quoted-column"),
    pytest.param(T, _trg("  SELECT logs_seq.NEXTVAL,\n         SYSDATE\n    INTO :NEW.id,\n         :NEW.at\n    FROM dual;"),
                 {"id", "at"}, id="trigger-select-into-lines"),
    pytest.param(TQ, _trg('  :NEW."ID" := logs_seq.NEXTVAL;', table='"LOGS"'), {"id"}, id="trigger-quoted-table"),
    pytest.param("CREATE TABLE logs (id NUMBER GENERATED BY DEFAULT ON NULL AS IDENTITY (START WITH 1 INCREMENT BY 1) "
                 "PRIMARY KEY, msg VARCHAR2(10));\n", None, {"id"}, id="identity-on-null-options"),
    pytest.param('create table logs ("ID" number generated always as identity primary key, msg varchar2(10));\n',
                 None, {"id"}, id="identity-quoted-lower-case"),
    pytest.param("CREATE TABLE logs (\n  msg VARCHAR2(10),\n  id NUMBER\n     GENERATED ALWAYS AS IDENTITY,\n"
                 "  CONSTRAINT logs_pk PRIMARY KEY (id));\n", None, {"id"}, id="identity-over-lines"),
    pytest.param(T, _proc("  INSERT INTO logs (id, at, msg) VALUES (1, NULL, 'seq.NEXTVAL and SYSDATE');"),
                 set(), id="inside-a-string-is-not-noise"),
    pytest.param(T, _proc("  INSERT INTO logs (id, at, msg) VALUES (1, NULL /* SYSDATE */, p_msg);"),
                 set(), id="inside-a-comment-is-not-noise"),
])
def test_p5_noise_detection_variations(ddl, code, expected):
    files = {**SAMPLE, "t.sql": ddl, **({"p.sql": code} if code else {})}
    assert generic.noise_columns(parse_sources(files)).get("logs", set()) == expected


# --- Third follow-up (25 Nov): a reconnect whose first try fails and second succeeds --------------

def test_r3_a_reconnect_that_succeeds_on_its_second_try_lets_the_run_carry_on(monkeypatch):
    opened = []

    def connect():
        opened.append(1)
        if len(opened) == 2:   # the first reconnect try fails; the second succeeds, and so does every later one
            raise ConnectionError("DPY-6005: cannot connect")
        return _Ora()

    report, target_id, calls = _run_one_failing(monkeypatch, oracle_code="ORA-01438", connect=connect)
    bonus = [c.test_id for c in CASES if c.object_id == CALC_BONUS]
    after = bonus[bonus.index(target_id) + 1:]
    assert len(opened) == 3 and after                                  # the first, a failed try, a good one
    assert report.not_judged == {}                                     # nothing left marked unreachable
    assert all(t in calls for t in after)                              # every later case ran on Oracle
    assert report.per_object[CALC_BONUS] == {"cases": len(bonus), "passed": len(bonus) - 1, "differences": 1,
                                             "could_not_run": 0, "not_judged": 0}
