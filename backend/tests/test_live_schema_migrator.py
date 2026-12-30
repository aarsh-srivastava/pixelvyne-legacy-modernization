"""PV_TARGET_PREPARATION=migrate: tables and rows from Oracle into an empty PostgreSQL, or nothing at all.

PostgreSQL, the three roles, the pipeline and the converted code are real. Oracle is a stand-in: its dictionary
is what a real Oracle answered for the sample (fixtures/oracle_dictionary_sample.json), with a few rows of the
tests' own. Each refusal and failure must leave the target as empty as it was.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import uuid
from decimal import Decimal

import psycopg
import pytest
from pydantic import SecretStr, ValidationError

from app.config import Settings, settings
from app.contracts import MigrationOptions, MigrationRun, ObjectStatus, RunStatus, SourceFile, TargetEnvironment
from app.migration.prepared_target import PreparedTargetSchema
from app.migration.target_roles import DEPLOYER_ROLE, SCHEMA_OWNER_ROLE, ensure_roles, ensure_schema_owner
from app.orchestration import live_engine
from app.orchestration.live_engine import NO_SCHEMA_OWNER, UNKNOWN_PREPARATION, LiveRunRefused, schema_migrator
from app.orchestration.migration_runs import SHOWN_REFUSALS, summary
from app.orchestration.oracle_dialect import OracleDialect
from app.orchestration.pipeline import PipelineEngine, StoppedWithTables, analyse
from app.orchestration.source_guard import NOT_DISPOSABLE
from app.orchestration.stages import live_stages_with
from app.reporting.run_report import evidence_lines, render_run_report
from app.schema.active import schema_map_in_use
from app.schema.migrator import LiveSchemaMigrator, contents, sequence_risks
from app.validation.answer_key import recorded_result
from tests.target_pg import ADMIN_URL, DEPLOYER_PASSWORD, RUNNER_PASSWORD, _admin_connect
from tests.test_structure_check import CATALOG, RECORDED, SOURCES, RecordedCursor

OWNER_PASSWORD = "owner-sentinel-pw"
HIRED = dt.datetime(2015, 1, 12, 9, 30)
ROWS = {
    "DEPARTMENTS": [{"DEPT_ID": 10, "DEPT_NAME": "Finance"}, {"DEPT_ID": 20, "DEPT_NAME": "Entwicklung für नेहा"}],
    "EMPLOYEES": [
        {"EMP_ID": 101, "FULL_NAME": "Asha", "BASE_SALARY": "85000.50", "DEPT_ID": 10, "HIRE_DATE": HIRED, "STATUS": "ACTIVE"},
        {"EMP_ID": 102, "FULL_NAME": "Rohan", "BASE_SALARY": "100", "DEPT_ID": 20, "HIRE_DATE": HIRED, "STATUS": "ACTIVE",
         "MANAGER_ID": 101}],
    "PAYROLL_RUNS": [], "SALARY_AUDIT": []}
TABLES = [f"table:legacy.{n.lower()}" for n in CATALOG.tables]
SEQUENCES = [f"sequence:legacy.{n.lower()}" for n in CATALOG.sequences]


def _sample_rows():
    """The rows of samples/oracle/02_seed_data.sql, which the recorded answers of the code were made with."""
    def value(text):
        if text.startswith("DATE"):
            return dt.datetime.fromisoformat(text.split("'")[1])
        return None if text == "NULL" else text.strip("'")

    found = {}
    [seed] = [s.text for s in SOURCES if "seed" in s.name]
    for table, values in re.findall(r"^INSERT INTO (\w+) VALUES \((.*?)\);", seed, re.M):
        names = [c.name for c in CATALOG.tables[table.upper()].columns]
        found.setdefault(table.upper(), []).append(
            dict(zip(names, map(value, re.split(r",\s*", values)), strict=True)))
    return found


class Cursor(RecordedCursor):
    """The dictionary, the rows as the driver gives them, and the same rows as Oracle writes them."""

    def __init__(self, oracle):
        super().__init__(**oracle.dictionary)
        self.oracle = oracle

    def execute(self, query):
        self.oracle.queries.append(query)
        table = next((t for t in CATALOG.tables if query.endswith(f'FROM "{t}"')), None)
        if query == "SET TRANSACTION READ ONLY":
            return
        if table is None:
            super().execute(query)
            return
        assert self.oracle.queries[0] == "SET TRANSACTION READ ONLY"
        columns = CATALOG.tables[table].columns
        rows = [[self._value(c, row.get(c.name)) for c in columns] for row in self.oracle.tables[table]]
        if query.startswith("SELECT MAX("):
            at = [c.name for c in columns].index(query.split('"')[1])
            self.found = [(max((r[at] for r in rows if r[at] is not None), default=None),)]
        elif "TO_CHAR" in query:
            self.found = [tuple(map(self.oracle.written, r)) for r in rows]
        else:
            self.found = [tuple(map(self.oracle.driver, r)) for r in rows]

    @staticmethod
    def _value(column, value):
        return Decimal(value) if column.data_type == "NUMBER" and value is not None else value

    def fetchone(self):
        return self.found[0]

    def fetchmany(self, size):
        batch, self.found = self.found[:size], self.found[size:]
        return batch


class Oracle(OracleDialect):
    """The marked copy. Its answers to the tests of the code are the recorded ones."""

    def __init__(self, tables=None, dictionary=None, marked=True, driver=lambda v: v):
        super().__init__()
        self.tables, self.dictionary = {**ROWS, **(tables or {})}, dictionary or {}
        self.marked, self.driver, self.queries = marked, driver, []

    @staticmethod
    def written(value):
        if isinstance(value, dt.datetime):
            return f" {value:%Y-%m-%d %H:%M:%S}"
        return format(value, "f") if isinstance(value, Decimal) else value

    @contextlib.contextmanager
    def source_connection(self, env):
        if not self.marked:
            raise LiveRunRefused(NOT_DISPOSABLE)
        yield self

    @contextlib.contextmanager
    def source_session(self, env):
        yield lambda obj, case, watch_tables, objects=None: recorded_result(case)

    def cursor(self):
        return Cursor(self)

    def rollback(self):
        self.queries.clear()


class Target:
    def __init__(self, name):
        def url(user, password):
            return SecretStr(_url(name, user, password))
        self.name, self.owner_url = name, url(SCHEMA_OWNER_ROLE, OWNER_PASSWORD)
        self.env = TargetEnvironment(oracle_dsn="copy:1521/X", oracle_user="legacy", oracle_password="ora-sentinel-pw",
                                     deployer_url=url(DEPLOYER_ROLE, DEPLOYER_PASSWORD),
                                     runner_url=url("pv_runner", RUNNER_PASSWORD), database_name=name)

    def admin(self):
        return _admin_connect(self.name)

    def migrate(self, oracle=None, sources=SOURCES, owner_url=None, connect=None):
        with schema_map_in_use({"legacy": "public"}):
            return LiveSchemaMigrator(owner_url or self.owner_url, oracle or Oracle(), connect).migrate(
                sources, self.env, expected_tables=TABLES, expected_sequences=SEQUENCES)

    def relations(self):
        with self.admin() as conn:
            return conn.execute("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace").fetchone()[0]


def _url(database, user, password):
    from urllib.parse import urlsplit
    at = urlsplit(ADMIN_URL)
    return f"postgresql://{user}:{password}@{at.hostname}:{at.port}/{database}"


@pytest.fixture
def target():
    try:
        server = _admin_connect()
    except Exception as exc:  # noqa: BLE001 - as target_pg.scratch_db
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    name = f"pv_empty_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with _admin_connect(name) as conn:
            ensure_roles(conn, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
            ensure_schema_owner(conn, password=OWNER_PASSWORD)
        yield Target(name)
    finally:
        server.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        server.close()


def _refused(target, result, *words, relations=0):
    assert {o.status.value for o in result.objects} == {"not_run"} and len(result.objects) == 6 and not result.rolled_back
    assert all(w in " | ".join(result.problems) for w in words), result.problems
    assert target.relations() == relations
    _no_secret(result)


def _failed(target, result, *words):
    assert {o.status.value for o in result.objects} == {"failed"} and len(result.objects) == 6 and result.rolled_back
    assert all(w in " | ".join(result.problems) for w in words), result.problems
    assert target.relations() == 0
    _no_secret(result)


def _no_secret(result):
    text = result.model_dump_json()
    assert OWNER_PASSWORD not in text and "ora-sentinel-pw" not in text and "Asha" not in text


# ------------------------------------------------------------------ success

def test_db_everything_is_created_copied_and_proven(target):
    oracle = Oracle()
    result = target.migrate(oracle)
    assert result.ok and result.parity == "verified" and not result.rolled_back, result.problems
    by_id = {o.object_id: o for o in result.objects}
    assert {i: o.rows_copied for i, o in by_id.items() if o.parity} == {
        "table:legacy.departments": 2, "table:legacy.employees": 2, "table:legacy.payroll_runs": 0,
        "table:legacy.salary_audit": 0}
    assert ["full_name" in d for d in by_id["table:legacy.employees"].known_differences] == [True]
    assert not by_id["table:legacy.payroll_runs"].known_differences
    assert not by_id["sequence:legacy.payroll_run_seq"].known_differences
    assert all(q.lstrip().startswith(("SELECT", "SET TRANSACTION READ ONLY")) for q in oracle.queries)
    with target.admin() as conn:
        assert conn.execute("SELECT dept_name FROM departments WHERE dept_id = 20").fetchone() == ("Entwicklung für नेहा",)
        assert conn.execute("SELECT DISTINCT pg_get_userbyid(relowner)::text FROM pg_class WHERE relnamespace = "
                            "'public'::regnamespace").fetchall() == [(SCHEMA_OWNER_ROLE,)]
        assert conn.execute("SELECT nextval('payroll_run_seq')").fetchone()[0] == CATALOG.sequences["PAYROLL_RUN_SEQ"].last_number


def test_db_the_worker_path_migrates_tables_and_code_and_never_runs_code_as_the_owner(target, monkeypatch):
    oracle = Oracle(tables=_sample_rows())
    for name, value in {"PV_ORACLE_NON_PRODUCTION": True, "PV_TARGET_PREPARATION": "migrate", "ORACLE_USER": "legacy",
                        "TARGET_DEPLOYER_URL": target.env.deployer_url, "TARGET_RUNNER_URL": target.env.runner_url,
                        "TARGET_SCHEMA_OWNER_URL": target.owner_url, "TARGET_DATABASE_NAME": target.name}.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(live_engine, "source_dialect", lambda: oracle)
    with schema_map_in_use({"legacy": "public"}):
        run = live_engine.run_live_migration(SOURCES, run_id="r-1")
        assert run.status is RunStatus.COMPLETED, run.problems
        again = live_engine.run_live_migration(SOURCES, run_id="r-2")
    status = {o.object_id: o.status for o in run.objects}
    assert status["table:legacy.employees"] is ObjectStatus.PASSED_NEEDS_REVIEW        # byte lengths
    assert status["table:legacy.payroll_runs"] is ObjectStatus.PASSED
    assert status["procedure:legacy.calc_bonus"] is ObjectStatus.PASSED                # not held back by its table's sign-off
    assert status["view:legacy.org_chart"] is ObjectStatus.NEEDS_HUMAN
    lines = dict(evidence_lines(run))
    assert "15 copied into 4 table(s)" in lines["Rows"] and "same on both databases" in lines["Rows"]
    assert "3 have a known difference" in lines["Tables and sequences"] and "live answers" in lines["Tests"]
    assert lines["Conversion"].startswith("5 of 9 ")   # not org_chart: it was tried, and has no code
    page = render_run_report(run)
    assert "What this run shows" in page and "copied rows do not show that the code works" in page
    # a second run finds the first one's tables and touches nothing
    assert again.status is RunStatus.NOT_RUN and "relation public.employees" in again.problems[0]
    assert {o.status for o in again.objects} == {ObjectStatus.NOT_CONVERTED}
    assert OWNER_PASSWORD not in run.model_dump_json() + again.model_dump_json()
    with target.admin() as conn:
        assert conn.execute("SELECT count(*) FROM pg_proc WHERE proowner = %s::regrole OR prosecdef AND "
                            "pronamespace <> 'pg_catalog'::regnamespace", (SCHEMA_OWNER_ROLE,)).fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM employees").fetchone()[0] == 11


# ------------------------------------------------------------------ refused before anything is created

def _changed(name, match, **new):
    """The recorded dictionary with other values in one row: column positions as in oracle_catalog.py."""
    rows = [list(r) for r in RECORDED[name]]
    [row] = [r for r in rows if all(m in r for m in match)]
    for at, value in new.items():
        row[int(at[1:])] = value
    return {name: rows}


@pytest.mark.parametrize("dictionary, words", [
    (_changed("columns", ("EMPLOYEES", "BASE_SALARY"), _2="BINARY_DOUBLE", _4=None, _5=None),
     ["table employees", "base_salary", "BINARY_DOUBLE"]),
    ({"constraints": [*RECORDED["constraints"], ["EMPLOYEES", "POSITIVE", "C", "base_salary > 0", None, None, None, None,
                                                 "ENABLED", "VALIDATED", "NOT DEFERRABLE", None]]}, ["CHECK constraint POSITIVE"]),
    ({"unique_indexes": [*RECORDED["unique_indexes"], ["EMPLOYEES", "ONE_MAIL"]]}, ["unique index ONE_MAIL"]),
    ({"objects": [*RECORDED["objects"], ["PROCEDURE", "FORGOTTEN", "VALID"]]}, ["procedure FORGOTTEN, which is not in the upload"]),
    ({"objects": [*RECORDED["objects"], ["SYNONYM", "EMP", "VALID"]]}, ["synonym EMP"]),
    ({"objects": [[k, n, "INVALID" if n == "CALC_BONUS" else s] for k, n, s in RECORDED["objects"]]},
     ["PROCEDURE CALC_BONUS is not valid in Oracle"]),
    ({"owner": [["LEGACY", "WE8ISO8859P1"]]}, ["WE8ISO8859P1"]),
    ({"owner": [["HR", "AL32UTF8"]]}, ["hr is not in the project's schema map", "Oracle schema(s) legacy"]),
    (_changed("sequences", ("PAYROLL_RUN_SEQ",), _2=1019, _5=1020), ["payroll_run_seq", "outside its range"]),
])
def test_db_what_oracle_holds_without_a_rule_is_refused(target, dictionary, words):
    _refused(target, target.migrate(Oracle(dictionary=dictionary)), *words)


def test_db_a_foreign_key_that_could_fire_converted_code_as_the_owner_is_refused(target):
    constraints = [[*r[:7], "CASCADE", *r[8:]] if r[2] == "R" and r[0] == "EMPLOYEES" else r for r in RECORDED["constraints"]]
    _refused(target, target.migrate(Oracle(dictionary={"constraints": constraints})),
             "ON DELETE CASCADE", "must never run converted code")


def test_db_a_next_number_that_the_copied_rows_already_hold_is_refused(target):
    run = {"RUN_ID": CATALOG.sequences["PAYROLL_RUN_SEQ"].last_number, "EMP_ID": 101}
    _refused(target, target.migrate(Oracle(tables={"PAYROLL_RUNS": [run]})), "payroll_runs.run_id already holds a number")


def test_db_a_sequence_that_no_code_uses_needs_a_sign_off(target):
    sources = [SourceFile.of(s.name, s.text.replace("payroll_run_seq.NEXTVAL", "e.emp_id")) for s in SOURCES]
    result = target.migrate(sources=sources)
    known = {o.object_id: o.known_differences for o in result.objects}
    assert "no code in the upload uses it" in known["sequence:legacy.payroll_run_seq"][0]


def test_db_an_unmarked_oracle_is_refused(target):
    _refused(target, target.migrate(Oracle(marked=False)), "PV_DISPOSABLE_COPY")


@pytest.mark.parametrize("statement, word, relations", [
    ("CREATE TABLE left_over (id int)", "relation public.left_over", 1), ("CREATE VIEW v AS SELECT 1 AS x", "relation public.v", 1),
    ("CREATE SEQUENCE s", "relation public.s", 1), ("CREATE TYPE mood AS ENUM ('ok')", "type public.mood", 0),
    ("CREATE FUNCTION f() RETURNS int LANGUAGE sql AS 'SELECT 1'", "routine public.f", 0),
    ("CREATE SCHEMA payroll_pkg", "schema payroll_pkg", 0), ("CREATE TABLE pv_compat.t (id int)", "relation pv_compat.t", 0),
    ("CREATE EXTENSION pg_trgm", "extension pg_trgm", 0),
    ("ALTER DEFAULT PRIVILEGES GRANT ALL ON TABLES TO PUBLIC", "default privileges", 0),
    ("CREATE FUNCTION pv_compat.more() RETURNS int LANGUAGE sql AS 'SELECT 1'", "pv_compat.more", 0),
    ("CREATE OR REPLACE FUNCTION pv_compat.connect_by_no_cycle(p_any_cycle boolean) RETURNS boolean LANGUAGE plpgsql STABLE "
     "SET search_path = pg_catalog, pg_temp AS 'BEGIN RETURN true; END'", "pv_compat.connect_by_no_cycle", 0),
    ("ALTER FUNCTION pv_compat.connect_by_no_cycle(boolean) SECURITY DEFINER", "pv_compat.connect_by_no_cycle", 0),
    ("DROP FUNCTION pv_compat.connect_by_no_cycle(boolean)", "connect_by_no_cycle", 0),
    ("CREATE FUNCTION public.t() RETURNS event_trigger LANGUAGE plpgsql AS 'BEGIN END'; "
     "CREATE EVENT TRIGGER e ON ddl_command_end EXECUTE FUNCTION public.t()", "event trigger e", 0),
    ("CREATE CAST (varchar AS numeric) WITH INOUT AS IMPLICIT", "cast character varying as numeric", 0),
    ("CREATE LANGUAGE plx HANDLER plpgsql_call_handler", "language plx", 0),
    ("CREATE FUNCTION pg_catalog.zz() RETURNS int LANGUAGE sql AS 'SELECT 1'", "routine pg_catalog.zz", 0),
    ("DO $$BEGIN EXECUTE format('ALTER DATABASE %I SET session_replication_role = replica', current_database()); END$$",
     "database setting session_replication_role", 0),
])
def test_db_a_target_that_is_not_empty_is_refused_and_left_as_it_is(target, statement, word, relations):
    with target.admin() as conn:
        conn.execute(statement)
        before = contents(conn, "public")
    result = target.migrate()
    with target.admin() as conn:
        assert contents(conn, "public") == before and before
        if "EXTENSION" not in statement:
            _refused(target, result, word, relations=relations)
    assert word in " ".join(result.problems)
    with contextlib.suppress(Exception), target.admin() as conn:
        conn.execute("DROP EVENT TRIGGER IF EXISTS e")


def test_db_the_owner_connection_must_be_the_restricted_owner_of_the_same_database(target):
    _refused(target, target.migrate(owner_url=target.env.deployer_url), "runs as pv_deployer, not pv_schema_owner")
    other = SecretStr(_url("postgres", SCHEMA_OWNER_ROLE, OWNER_PASSWORD))
    _refused(target, target.migrate(owner_url=other), "on database postgres", "do not reach the same database")
    _refused(target, target.migrate(owner_url=SecretStr(_url("no_such_db", SCHEMA_OWNER_ROLE, OWNER_PASSWORD))), "OperationalError")
    with target.admin() as conn:
        try:
            conn.execute(f"GRANT {SCHEMA_OWNER_ROLE} TO {DEPLOYER_ROLE}")
            _refused(target, target.migrate(), "pv_deployer can act as pv_schema_owner")
        finally:
            conn.execute(f"REVOKE {SCHEMA_OWNER_ROLE} FROM {DEPLOYER_ROLE}")
        conn.execute(f"REVOKE CREATE ON SCHEMA public FROM {SCHEMA_OWNER_ROLE}")
    _refused(target, target.migrate(), "may not create in schema public")


# ------------------------------------------------------------------ failed after it began: all of it is rolled back

def _employee(**changed):
    return {"EMPLOYEES": [ROWS["EMPLOYEES"][0], {**ROWS["EMPLOYEES"][1], **changed}]}


@pytest.mark.parametrize("oracle, words", [
    (lambda: Oracle(driver=lambda v: float(v) if isinstance(v, Decimal) else v), ["dept_id", "read as float"]),
    (lambda: Oracle(driver=lambda v: v.rstrip("a") if isinstance(v, str) else v),
     ["table employees: the rows differ after the copy", "checksums differ"]),
    (lambda: Oracle(tables=_employee(EMP_ID=101)), ["UniqueViolation", "table employees"]),
    (lambda: Oracle(tables=_employee(DEPT_ID=99)), ["ForeignKeyViolation", "SQLSTATE 23503"]),
    (lambda: Oracle(tables=_employee(FULL_NAME=None)), ["NotNullViolation"]),
])
def test_db_any_error_or_difference_rolls_everything_back(target, oracle, words):
    _failed(target, target.migrate(oracle()), *words)
    assert target.migrate().ok                      # nothing was left behind


def test_db_an_upload_that_differs_from_oracle_is_not_created(target):
    sources = [SourceFile.of(s.name, s.text.replace("base_salary  NUMBER(10,2)", "base_salary  NUMBER(12,2)")) for s in SOURCES]
    assert [s.text for s in sources] != [s.text for s in SOURCES]
    _failed(target, target.migrate(sources=sources), "base_salary is numeric(12,2)", "NUMBER(10,2)")


def test_db_a_commit_that_was_not_confirmed_is_never_created(target):
    class Lost(psycopg.Connection):
        def commit(self):
            self.close()
            raise psycopg.OperationalError(f"connection to {OWNER_PASSWORD} lost")

    result = target.migrate(connect=lambda url: (Lost if SCHEMA_OWNER_ROLE in url else psycopg.Connection).connect(url))
    _failed(target, result, "did not confirm the commit")
    assert "rolled back" not in " ".join(o.reason for o in result.objects)


class _LostAnswer(psycopg.Connection):
    """The commit is done, but its answer never arrives."""

    def commit(self):
        super().commit()
        raise psycopg.OperationalError("lost")


def _run(target, oracle=None, options=None, sources=SOURCES, connect=None, **engine):
    oracle = oracle or Oracle()
    with schema_map_in_use({"legacy": "public"}):
        return PipelineEngine(live_stages_with(dialect=oracle), dialect=oracle, **engine).run_migration(
            sources, options or MigrationOptions(), target.env, schema=LiveSchemaMigrator(target.owner_url, oracle, connect))


def test_db_after_a_lost_answer_the_report_does_not_say_what_is_in_the_target(target):
    run = _run(target, connect=lambda url: (_LostAnswer if SCHEMA_OWNER_ROLE in url else psycopg.Connection).connect(url))
    assert run.status is RunStatus.FAILED and target.relations()
    assert all(text.startswith("Not known: ") for _, text in evidence_lines(run)[:3])
    page = render_run_report(run)
    assert "It is not known whether the tables were migrated" in page and "The tables could not be migrated" not in page
    assert summary(json.loads(run.model_dump_json()))["outcome"] == "outcome_unknown"


def test_db_gemini_without_its_key_is_refused_before_anything_is_created(target):
    run = _run(target, options=MigrationOptions(gemini=True, gemini_request_budget=5), gemini_configured=lambda: False)
    assert run.status is RunStatus.NOT_RUN and target.relations() == 0
    assert len(run.problems) == 2 and "GEMINI_API_KEY" in run.problems[0] and "Redis" in run.problems[1]
    assert {o.status.value for o in run.schema_result.objects} == {"not_run"}
    assert _run(target).status is RunStatus.COMPLETED           # so the next run can start


def test_db_a_crash_after_the_commit_says_that_the_tables_are_there(target):
    class Gone(Oracle):
        @contextlib.contextmanager
        def source_session(self, env):
            raise RuntimeError("ora-sentinel-pw")
            yield

    with pytest.raises(StoppedWithTables, match=r"\(RuntimeError\) after the tables were created.*another empty target") as stopped:
        _run(target, Gone())
    assert "sentinel" not in str(stopped.value) and target.relations()
    with pytest.raises(StoppedWithTables) as stopped:
        raise StoppedWithTables("X")
    assert type(stopped.value).__name__ in SHOWN_REFUSALS       # the run page shows this text, not "Nothing was kept"


def test_db_a_table_keeps_both_reasons_for_its_sign_off(target):
    unread = SourceFile.of("99.sql", "ALTER TABLE employees ADD SUPPLEMENTAL LOG DATA (ALL) COLUMNS;\n")
    run = _run(target, sources=[*SOURCES, unread])
    [reason] = [o.reason for o in run.objects if o.object_id == "table:legacy.employees"]
    assert reason.startswith("Needs sign-off: ") and "99.sql line 1" in reason and "in bytes" in reason


def test_db_an_owner_who_may_create_schemas_through_public_is_refused(target):
    with target.admin() as conn:
        conn.execute(f'GRANT CREATE ON DATABASE "{target.name}" TO PUBLIC')
    _refused(target, target.migrate(), f"{SCHEMA_OWNER_ROLE} has CREATE on the database")


@pytest.mark.parametrize("statement, words", [
    ("ALTER ROLE pv_runner IN DATABASE {db} SET session_replication_role = replica",
     ["for pv_runner", "session_replication_role is 'replica'"]),
    ("ALTER ROLE pv_schema_owner IN DATABASE {db} SET session_replication_role = replica", ["for pv_schema_owner"]),
    ("ALTER ROLE pv_deployer IN DATABASE {db} SET check_function_bodies = off", ["for pv_deployer", "check_function_bodies"]),
    ("ALTER ROLE pv_runner IN DATABASE {db} SET plpgsql.variable_conflict = use_column", ["plpgsql.variable_conflict"]),
    ("ALTER ROLE pv_runner IN DATABASE {db} SET search_path = other, public", ["for pv_runner", "search_path"]),
    ("ALTER ROLE pv_runner IN DATABASE {db} SET session_preload_libraries = 'auto_explain'", ["session_preload_libraries is set"]),
])
def test_db_a_setting_that_changes_how_code_runs_is_refused(target, statement, words):
    with target.admin() as conn:
        conn.execute(statement.format(db=f'"{target.name}"'))
    _refused(target, target.migrate(), *words)
    with target.admin() as conn:            # the check a prepared target gets has the same answer
        problems = PreparedTargetSchema().migrate(SOURCES, target.env, expected_tables=[], expected_sequences=[]).problems
    assert "pv_schema_owner" in statement or any(words[-1] in p for p in problems)


def test_db_a_right_to_change_a_superuser_setting_is_refused(target):
    with target.admin() as conn:
        conn.execute("GRANT SET ON PARAMETER session_replication_role TO pv_runner")
    try:
        _refused(target, target.migrate(), "pv_runner may change the PostgreSQL setting session_replication_role")
    finally:
        with target.admin() as conn:
            conn.execute("REVOKE SET ON PARAMETER session_replication_role FROM pv_runner")


def test_db_the_report_says_that_the_uploaded_rows_were_not_converted(target):
    inserts = SourceFile.of("90_rows.sql", "INSERT INTO departments (dept_id, dept_name) VALUES (77, 'only in the file');\n")
    run = _run(target, sources=[*SOURCES, inserts])
    rows = dict(evidence_lines(run))["Rows"]
    assert "2 table(s)" not in rows and "were not converted or run" in rows and "both databases" in rows
    assert "were not converted or run" in render_run_report(run)
    with target.admin() as conn:
        assert conn.execute("SELECT count(*) FROM departments WHERE dept_id = 77").fetchone() == (0,)


def test_db_a_package_body_that_only_oracle_has_is_refused(target):
    sources = [SourceFile.of(s.name, re.sub(r"CREATE OR REPLACE PACKAGE BODY.*?\n/", "", s.text, flags=re.S)) for s in SOURCES]
    assert [s.text for s in sources] != [s.text for s in SOURCES]
    _refused(target, target.migrate(sources=sources), "Oracle has a body of package payroll_pkg")


def test_db_a_failed_migration_is_a_failed_run_that_converts_nothing(target):
    def stages(*_args, **_kwargs):
        raise AssertionError("nothing may be converted")

    oracle = Oracle(tables=_employee(DEPT_ID=99))
    with schema_map_in_use({"legacy": "public"}):
        run = PipelineEngine(stages, dialect=oracle).run_migration(
            SOURCES, MigrationOptions(), target.env, schema=LiveSchemaMigrator(target.owner_url, oracle))
    assert run.status is RunStatus.FAILED and len(run.problems) == 1 and "ForeignKeyViolation" in run.problems[0]
    status = {o.object_id: o.status.value for o in run.objects}
    assert status["table:legacy.employees"] == "needs_human" and status["procedure:legacy.calc_bonus"] == "not_converted"
    assert "The tables could not be migrated, so nothing was converted:" in render_run_report(run)
    assert dict(evidence_lines(run))["Rows"] == "Nothing from this run is in the target."
    stored = json.loads(run.model_dump_json())
    assert MigrationRun.model_validate(stored) == run
    for change, message in (({"status": "not_run"}, "failed exactly when"), ({"status": "completed"}, "failed exactly when"),
                            ({"contract_version": "0.10"}, "cannot end failed")):
        with pytest.raises(ValidationError, match=message):
            MigrationRun.model_validate(stored | change)


# ------------------------------------------------------------------ the switch

def test_only_the_two_words_are_known_and_neither_replaces_the_other(monkeypatch):
    owner = SecretStr("postgresql://pv_schema_owner:x@h/d")
    assert schema_migrator("prepared", owner, None).name == "PreparedTargetSchema"
    assert schema_migrator("migrate", owner, None).name == "LiveSchemaMigrator"
    for word in ("Migrate", "", None, "copy"):
        with pytest.raises(LiveRunRefused) as refused:
            schema_migrator(word, owner, None)
        assert str(refused.value) == UNKNOWN_PREPARATION
    for url in (None, SecretStr(""), SecretStr("mysql://secret@h/d")):
        with pytest.raises(LiveRunRefused) as refused:
            schema_migrator("migrate", url, None)
        assert str(refused.value) == NO_SCHEMA_OWNER
    monkeypatch.delenv("PV_TARGET_PREPARATION", raising=False)
    assert Settings.model_fields["PV_TARGET_PREPARATION"].default == "prepared"
    monkeypatch.setenv("PV_TARGET_PREPARATION", "copy")
    with pytest.raises(ValidationError, match="PV_TARGET_PREPARATION"):
        Settings()


def test_the_sample_names_a_column_for_every_use_of_its_sequences():
    objects = analyse(SOURCES).objects
    oracle = Oracle()
    oracle.cursor().execute("SET TRANSACTION READ ONLY")
    assert [sequence_risks(oracle.cursor(), CATALOG, s, objects) for s in CATALOG.sequences.values()] == [([], []), ([], [])]


_INTO_RUNS = "INSERT INTO payroll_runs (run_id, emp_id) VALUES (%s, 1);"


@pytest.mark.parametrize("body, safe", [
    (_INTO_RUNS % "payroll_run_seq.NEXTVAL", True),
    (_INTO_RUNS % "legacy.payroll_run_seq.NEXTVAL", True),
    (_INTO_RUNS % "payroll_run_seq.NEXTVAL - 900", False),
    (_INTO_RUNS % "payroll_run_seq.NEXTVAL * 10", False),
    (_INTO_RUNS % "MOD(payroll_run_seq.NEXTVAL, 100)", False),
    (_INTO_RUNS % "TO_NUMBER('9' || payroll_run_seq.NEXTVAL)", False),
    ("v := payroll_run_seq.NEXTVAL; " + _INTO_RUNS % "v", False),
    (_INTO_RUNS % "payroll_run_seq.NEXTVAL" + " INSERT INTO salary_audit (audit_id) VALUES (payroll_run_seq.CURRVAL);", False),
    (_INTO_RUNS % "payroll_run_seq.NEXTVAL" + " EXECUTE IMMEDIATE 'BEGIN :1 := payroll_run_seq.NEXTVAL; END;' USING OUT v;", False),
    (_INTO_RUNS % "payroll_run_seq.NEXTVAL" + " EXECUTE IMMEDIATE 'SELECT payroll_' || 'run_seq.NEXTVAL FROM dual' INTO v;", False),
])
def test_only_a_plain_next_number_says_which_column_is_safe(body, safe):
    """The column holds 500 and the next number is 1000: safe for the plain number, unknown for anything else."""
    code = SourceFile.of("p.sql", f"CREATE OR REPLACE PROCEDURE p IS\n v NUMBER;\nBEGIN\n{body}\nEND;\n/\n")
    oracle = Oracle(tables={"PAYROLL_RUNS": [{"RUN_ID": 500, "EMP_ID": 101}]})
    oracle.cursor().execute("SET TRANSACTION READ ONLY")
    with schema_map_in_use({"legacy": "public"}):
        objects = analyse([*[s for s in SOURCES if "schema" in s.name], code]).objects
    unsafe, unknown = sequence_risks(oracle.cursor(), CATALOG, CATALOG.sequences["PAYROLL_RUN_SEQ"], objects)
    assert unsafe == [] and bool(unknown) is not safe
    assert all("not ruled out" in text for text in unknown)
