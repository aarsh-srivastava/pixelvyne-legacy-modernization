"""Decision 14, the source-dialect boundary: its two acceptance conditions.

1. Oracle works exactly as before through OracleDialect: the whole suite runs through it
   (the engine's default dialect), and the checks below compare it with the parser directly.
2. A fake second dialect ("toy") passes through the engine end to end, on a real PostgreSQL
   target, while every Oracle-specific function the engine could reach is a tripwire. A
   tripwire records its call (the engine turns exceptions into outcomes, so a raise could
   hide); the test then requires that none was called.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import os
import re
import sys
import uuid

import pytest

from app.contracts import (
    ConversionResult,
    ConversionTool,
    ExecutionError,
    ExecutionResult,
    IRObject,
    MigrationInputError,
    MigrationOptions,
    ObjectStatus,
    ObjectType,
    Param,
    ReadinessReport,
    Route,
    RunStatus,
    SchemaMigrationResult,
    SourceFile,
    TargetEnvironment,
    TestCase,
)
from app.contracts.readiness import ReadinessObject
from app.orchestration.dialect import Detection, ParsedSources, SourceDialect, dialect_for
from app.orchestration.oracle_dialect import ORACLE, OracleDialect
from app.orchestration.pipeline import PipelineEngine, analyse
from tests.marked_oracle import MarkerCursor
from tests.test_pipeline_engine import SAMPLE

ADMIN_URL = os.getenv("PV_TEST_ADMIN_URL", "postgresql://sandbox:sandbox@localhost:5433/postgres")


# --- 1. Oracle through the boundary ---------------------------------------------------------

def test_oracle_is_a_source_dialect_and_the_only_one():
    assert isinstance(ORACLE, SourceDialect)
    assert dialect_for("oracle") is ORACLE and dialect_for(" Oracle ") is ORACLE
    for name in ("sqlserver", "db2", "", None):
        with pytest.raises(ValueError, match="only 'oracle'"):
            dialect_for(name)


def test_the_oracle_dialect_parses_exactly_as_the_parser_does():
    from app.parsers.oracle_parser import parse_sources_detailed

    direct = parse_sources_detailed(dict(SAMPLE))
    through = ORACLE.parse(SAMPLE)
    assert [o.model_dump() for o in through.objects] == [o.model_dump() for o in direct.objects]
    assert dict(through.locations) == direct.locations and dict(through.declared_names) == direct.declared_names


def test_the_oracle_dialect_detects_exactly_what_the_engine_built_before():
    from app.orchestration.readiness import build_readiness
    from app.orchestration.run_result import routes_for
    from app.parsers.dependency_analyzer import analyze_dependencies
    from app.parsers.oracle_parser import parse_sources_detailed
    from app.parsers.references import references_by_line

    parsed = parse_sources_detailed(dict(SAMPLE))
    graph = analyze_dependencies(parsed.objects)
    references = references_by_line(parsed.objects, graph, parsed.locations, parsed.declared_names)
    readiness = build_readiness(parsed.objects, routes_for(parsed.objects), graph, references, parsed.locations,
                                unread=parsed.unread)
    analysis = analyse([SourceFile.of(n, t) for n, t in SAMPLE.items()])
    assert analysis.readiness == readiness and analysis.references == references
    assert analysis.routes == routes_for(parsed.objects)


def test_unusable_oracle_input_is_still_a_migration_input_error():
    twice = {"a.sql": "CREATE TABLE t (x NUMBER);", "b.sql": "CREATE TABLE t (x NUMBER);"}
    with pytest.raises(MigrationInputError):
        ORACLE.parse(twice)


def test_oracle_errors_are_classified_as_before():
    from app.validation.errors import HARNESS, categorize

    for code in ("ORA-01403", "ORA-00001", "ORA-20001", "ORA-03113", "HARNESS", "DPY-4011", "ORA-99999"):
        error = ExecutionError(code=code, message="m")
        assert ORACLE.categorize(error) == categorize("oracle", error)
    assert ORACLE.categorize(ExecutionError(code="ORA-03113", message="lost")) == HARNESS
    assert ORACLE.categorize(None) is None


def test_the_oracle_session_connects_with_the_environment_and_closes():
    seen = {}

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            seen["closed"] = True

        def __setattr__(self, name, value):
            seen[name] = value

        def cursor(self):
            return MarkerCursor()

    class Driver:
        @staticmethod
        def connect(**kw):
            seen.update(kw)
            return Conn()

    env = TargetEnvironment(oracle_dsn="db:1521/X", oracle_user="u", oracle_password="p",
                            deployer_url="postgresql://d:d@h/t", runner_url="postgresql://r:r@h/t", database_name="t")
    with OracleDialect(driver=Driver).source_session(env) as run:
        assert callable(run)
    # P0: a 10 s connect limit and a 60 s limit on every round-trip (python-oracledb units: s, ms)
    assert seen == {"user": "u", "password": "p", "dsn": "db:1521/X", "tcp_connect_timeout": 10,
                    "call_timeout": 60_000, "closed": True}


def test_a_source_without_the_marker_is_refused_before_anything_runs_on_it(monkeypatch):
    """The operator's word is not enough: one wrong ORACLE_DSN would run the code on production."""
    from app.orchestration.live_engine import LiveRunRefused
    from app.orchestration.source_guard import NOT_DISPOSABLE

    closed = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            closed.append(True)

        def cursor(self):
            return MarkerCursor(marked=False)       # any other statement fails its assertion

    class Driver:
        connect = staticmethod(lambda **kw: Conn())

    env = TargetEnvironment(oracle_dsn="db:1521/X", oracle_user="u", oracle_password="p",
                            deployer_url="postgresql://d:d@h/t", runner_url="postgresql://r:r@h/t", database_name="t")
    with pytest.raises(LiveRunRefused) as refused:
        with OracleDialect(driver=Driver).source_session(env):
            pytest.fail("a session was given")
    assert str(refused.value) == NOT_DISPOSABLE and closed == [True]


def test_migrate_cli_accepts_only_the_oracle_dialect():
    from tests.test_migrate_cli import _load

    m = _load()
    with pytest.raises(SystemExit):
        m.main(["--dialect", "sqlserver"])


# --- 2. a fake second dialect, end to end ---------------------------------------------------

#: A toy language: one routine per line, "function NAME(ARG) = EXPR".
_TOY = re.compile(r"^function (\w+)\((\w+)\) = (.+)$")


@dataclass(frozen=True)
class Where:
    file: str
    line: int


class ToyDialect:
    """A second source language that shares nothing with Oracle."""

    name = "toy"

    def __init__(self, translate_wrong: set[str] = frozenset(), session_fails: set[str] = frozenset()):
        self.translate_wrong, self.session_fails = set(translate_wrong), set(session_fails)
        self.sessions = 0

    def parse(self, sources):
        objects, locations = [], {}
        for file, text in sorted(sources.items()):
            for n, line in enumerate(text.splitlines(), 1):
                m = _TOY.match(line.strip())
                if not m:
                    raise MigrationInputError(f"{file} line {n}: not a toy routine")
                name, arg, expr = m.groups()
                object_id = f"function:legacy.{name}"
                locations[object_id] = Where(file, n)
                objects.append(IRObject(object_id=object_id, name=name, type=ObjectType.FUNCTION,
                                        params=[Param(name=arg, oracle_type="NUMBER")], return_type="NUMBER",
                                        source_code=line.strip(), source_file=file))
        return ParsedSources(objects, locations, {o.object_id: o.name for o in objects})

    def detect(self, parsed, graph):
        routes = {o.object_id: Route.RULES for o in parsed.objects}
        entries = [ReadinessObject(object_id=o.object_id, type=o.type, route=Route.RULES, source_file=o.source_file,
                                   line=parsed.locations[o.object_id].line, can_proceed=True) for o in parsed.objects]
        return Detection(routes=routes, references={}, readiness=ReadinessReport.of(entries, []))

    def translator(self, deployer, objects, llm):
        dialect, attempts = self, {}

        class Translate:
            def convert(self, obj, feedback=None, *, context=None, run_id=None):
                from app.migration.postgres_deployer import DeployTarget

                arg, expr = _TOY.match(obj.source_code).group(2, 3)
                if obj.name in dialect.translate_wrong:
                    expr = f"({expr}) + 1000"
                code = (f"CREATE OR REPLACE FUNCTION {obj.name}({arg} numeric) RETURNS numeric "
                        f"LANGUAGE sql AS $$ SELECT {expr} $$;")
                result = deployer.deploy(code, DeployTarget(kind="function", name=obj.name))
                version = attempts[obj.object_id] = attempts.get(obj.object_id, 0) + 1
                return ConversionResult(object_id=obj.object_id, version=version, tool=ConversionTool.MANUAL,
                                        target_code=code, compiled_ok=result.ok, compile_error=result.error,
                                        failure_code=None if result.ok else "compile_error")
        return Translate()

    @contextlib.contextmanager
    def source_session(self, env):
        self.sessions += 1

        def run(obj, case, watch_tables, objects=None):
            if obj.name in self.session_fails:
                return ExecutionResult(engine="oracle", test_id=case.test_id,
                                       error=ExecutionError(code="TOY-LOST", message="the toy server went away"))
            arg, expr = _TOY.match(obj.source_code).group(2, 3)
            value = eval(expr, {"__builtins__": {}}, {arg: case.inputs[arg]})   # noqa: S307 - the toy's own text
            return ExecutionResult(engine="oracle", test_id=case.test_id, return_value=value)
        yield run

    def categorize(self, error):
        if error is None:
            return None
        from app.validation.errors import HARNESS

        return HARNESS if error.code == "TOY-LOST" else f"other:{error.code}"


def toy_tests(object_id, with_edge_cases=False):
    name = object_id.split(".")[-1]
    return [TestCase(test_id=f"toy-{name}-{x}", object_id=object_id, description=f"{name}({x})", inputs={"x": x})
            for x in (0, 1, 41)]


class NoTables:
    """Schema migration is M3's (and the prepared target's checks read Oracle DDL): a toy
    upload has no tables, so the schema step only has to report nothing to create."""

    name = "no-tables"

    def migrate(self, sources, env, *, expected_tables, expected_sequences):
        assert expected_tables == [] and expected_sequences == []
        return SchemaMigrationResult(migrator=self.name, mode="prepared", database=env.database_name, objects=[])


#: Every Oracle-specific function the engine could reach, by module.
ORACLE_ONLY = {
    "app.parsers.oracle_parser": ["parse_sources", "parse_sources_detailed"],
    "app.parsers.references": ["references_by_line"],
    "app.migration.features": ["detect_features", "analyze_package", "mask_oracle", "known_names", "semantic_risks"],
    "app.migration.converter": ["OracleToPostgresConverter"],
    "app.orchestration.readiness": ["build_readiness", "feature_reports"],
    "app.orchestration.run_result": ["routes_for"],
    "app.validation.oracle_runner": ["run_oracle"],
}


@pytest.fixture
def tripwires(monkeypatch):
    """Replace each Oracle-only function wherever it is reachable (its module and every app.*
    module that imported it by name); categorize("oracle", ...) too. Yields the calls."""
    import importlib

    calls: list[str] = []
    for module_name, names in ORACLE_ONLY.items():
        module = importlib.import_module(module_name)
        for name in names:
            original = getattr(module, name)

            def wire(*args, _what=f"{module_name}.{name}", **kwargs):
                calls.append(_what)
                raise AssertionError(f"the engine reached Oracle-specific code: {_what}")
            for loaded in [m for n, m in list(sys.modules.items()) if n.startswith("app.") and m is not None]:
                if getattr(loaded, name, None) is original:
                    monkeypatch.setattr(loaded, name, wire)
    from app.validation import errors

    real = errors.categorize

    def categorize(engine, error):
        if engine == "oracle":
            calls.append("app.validation.errors.categorize(oracle)")
        return real(engine, error)
    for loaded in [m for n, m in list(sys.modules.items()) if n.startswith("app.") and m is not None]:
        if getattr(loaded, "categorize", None) is real:
            monkeypatch.setattr(loaded, "categorize", categorize)
    monkeypatch.setitem(sys.modules, "oracledb", None)   # importing the Oracle driver fails
    yield calls


def _with_db(url: str, database: str, user: str | None = None, password: str | None = None) -> str:
    from app.orchestration.demo_engine import with_database

    return with_database(url, database, user=user, password=password)


@pytest.fixture
def toy_target():
    """A throwaway PostgreSQL target with the two roles, as the demo engine makes one."""
    import psycopg

    from app.migration.target_roles import ensure_roles

    try:
        server = psycopg.connect(_with_db(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for the toy target not reachable ({type(exc).__name__})")
    name = f"pv_toy_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with psycopg.connect(_with_db(ADMIN_URL, name)) as admin:
            ensure_roles(admin, deployer_password="pv_deployer", runner_password="pv_runner")
            admin.commit()
        yield TargetEnvironment(
            oracle_dsn="not-used", oracle_user="not-used", oracle_password="not-used",
            deployer_url=_with_db(ADMIN_URL, name, "pv_deployer", "pv_deployer"),
            runner_url=_with_db(ADMIN_URL, name, "pv_runner", "pv_runner"), database_name=name)
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


TOY_FILES = {"toy.txt": "function add_one(x) = x + 1\nfunction triple(x) = x * 3\nfunction broken(x) = x - 1\n"
                        "function remote(x) = x\n"}


def test_a_second_dialect_runs_end_to_end_without_any_oracle_code(tripwires, toy_target):
    toy = ToyDialect(translate_wrong={"broken"}, session_fails={"remote"})
    engine = PipelineEngine(dialect=toy, oracle_answers="live", label="toy engine", tests_for=toy_tests)
    run = engine.run_migration([SourceFile.of(n, t) for n, t in TOY_FILES.items()],
                               MigrationOptions(max_repair_attempts=2), toy_target, schema=NoTables(),
                               run_id="toy-run")
    assert tripwires == []
    assert run.status is RunStatus.COMPLETED and toy.sessions == 1
    status = {o.object_id: o.status for o in run.objects}
    assert status == {
        "function:legacy.add_one": ObjectStatus.PASSED,       # translated, deployed, same answers as the toy
        "function:legacy.triple": ObjectStatus.PASSED,
        "function:legacy.broken": ObjectStatus.NEEDS_HUMAN,   # PostgreSQL answers differently: repair, then a human
        "function:legacy.remote": ObjectStatus.NEEDS_HUMAN,   # the toy's session error is HARNESS, by its own rule
    }
    broken = next(o for o in run.objects if o.object_id == "function:legacy.broken")
    diffs = [d for t in broken.repair.final_validation.tests for d in t.diffs]
    assert diffs and all(d.path == "return_value" for d in diffs)
    remote = next(o for o in run.objects if o.object_id == "function:legacy.remote")
    assert {t.status.value for t in remote.repair.final_validation.tests} == {"error"}
    assert sorted(t.object_id for t in run.tickets) == ["function:legacy.broken", "function:legacy.remote"]


def test_the_engine_uses_the_dialects_live_stages_when_none_are_given():
    toy = ToyDialect()
    assert PipelineEngine(dialect=toy).stages is not PipelineEngine().stages
    from app.orchestration.stages import live_stages

    assert PipelineEngine().stages is live_stages


def test_a_project_in_another_language_cannot_start_a_run(monkeypatch):
    from app.orchestration import migration_runs

    class Db:
        def get(self, model, key):
            return type("P", (), {"source_dialect": "sqlserver"})()

    with pytest.raises(migration_runs.UnsupportedSourceDialect, match="only 'oracle'"):
        migration_runs.create_run(Db(), uuid.uuid4())
