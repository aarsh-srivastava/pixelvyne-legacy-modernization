"""Multi-schema uploads (Aarsh's decision, 16 Dec): one upload holds LEGACY, HR and FINANCE.

* every object keeps the schema its CREATE names (the upload schema when it names none);
* names resolve as Oracle resolves them in stored code: unqualified in the object's own schema,
  ``schema.name`` in that schema; never in another schema by the name alone;
* the same name in two schemas is two objects; the same name twice in one schema, or two
  spellings of one schema that fold together, are refused rather than guessed;
* the persisted schema map decides where each schema goes; an unmapped schema, and whatever
  uses it, goes to REVIEW, and nothing is ever checked or created in public in its place;
* single-schema uploads behave as before (the whole suite, and the real sample run, are unchanged).
"""

from __future__ import annotations

import pytest

from app.contracts import ConversionResult, ConversionTool, SchemaObjectStatus
from app.migration.features import Handling, detect_features
from app.migration.plsql_translator import build_contexts, column_types_from_ddl, translate_plsql
from app.orchestration.run_result import routes_for
from app.parsers.dependency_analyzer import analyze_dependencies, classify_reference
from app.parsers.oracle_parser import AmbiguousSchemaError, DuplicateDefinitionError, parse_sources_detailed
from app.schema.active import schema_map_in_use

MAP = {"legacy": "public", "hr": "hr_target"}          # FINANCE deliberately unmapped

FILES = {
    "hr_tables.sql": """CREATE TABLE hr.employees (emp_id NUMBER PRIMARY KEY, salary DATE, dept_id NUMBER);
CREATE SEQUENCE hr.emp_seq START WITH 100;
""",
    "hr_code.sql": """CREATE OR REPLACE FUNCTION hr.headcount RETURN NUMBER AS v NUMBER;
BEGIN SELECT COUNT(*) INTO v FROM employees; RETURN v; END;
/
CREATE OR REPLACE PACKAGE hr.pay_pkg AS
  FUNCTION net(p NUMBER) RETURN NUMBER;
END pay_pkg;
/
CREATE OR REPLACE PACKAGE BODY hr.pay_pkg AS
  FUNCTION net(p NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p;
  END net;
END pay_pkg;
/
""",
    "finance_tables.sql": """CREATE TABLE finance.ledger (id NUMBER PRIMARY KEY, amount NUMBER);
CREATE TABLE finance.employees (id NUMBER PRIMARY KEY, salary NUMBER);
""",
    "legacy_tables.sql": """CREATE TABLE employees (emp_id NUMBER PRIMARY KEY, full_name VARCHAR2(50));
CREATE TABLE legacy.depts (dept_id NUMBER PRIMARY KEY, boss_id NUMBER REFERENCES hr.employees);
""",
    "legacy_code.sql": """CREATE OR REPLACE FUNCTION local_count RETURN NUMBER AS v NUMBER;
BEGIN SELECT COUNT(*) INTO v FROM employees; RETURN v; END;
/
CREATE OR REPLACE FUNCTION hr_total RETURN NUMBER AS v NUMBER; BEGIN
  SELECT COUNT(*) INTO v FROM hr.employees e JOIN depts d ON d.dept_id = e.dept_id; RETURN v; END;
/
CREATE OR REPLACE FUNCTION hr_last RETURN NUMBER AS BEGIN RETURN hr.emp_seq.CURRVAL; END;
/
CREATE OR REPLACE FUNCTION fin_total RETURN NUMBER AS v NUMBER; BEGIN SELECT SUM(amount) INTO v FROM finance.ledger; RETURN v; END;
/
CREATE OR REPLACE FUNCTION both_totals RETURN NUMBER AS BEGIN RETURN fin_total() + hr_total(); END;
/
CREATE OR REPLACE FUNCTION uses_hr_code RETURN NUMBER AS BEGIN RETURN hr.pay_pkg.net(1) + hr.headcount; END;
/
CREATE OR REPLACE FUNCTION hr_gap RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM hr.contractors; RETURN v; END;
/
""",
}
TABLE_SOURCES = [FILES["hr_tables.sql"], FILES["finance_tables.sql"], FILES["legacy_tables.sql"]]


@pytest.fixture(scope="module")
def parsed():
    return parse_sources_detailed(FILES)


def deps(parsed, object_id: str) -> list[str]:
    return next(o for o in parsed.objects if o.object_id == object_id).depends_on


# ------------------------------------------------------------------ ownership and identity

def test_every_object_keeps_its_own_schema_and_same_names_are_different_objects(parsed):
    ids = {o.object_id for o in parsed.objects}
    assert {"table:hr.employees", "table:finance.employees", "table:legacy.employees"} <= ids
    assert {"sequence:hr.emp_seq", "function:hr.headcount", "package:hr.pay_pkg", "function:hr.pay_pkg.net",
            "table:finance.ledger", "table:legacy.depts", "function:legacy.hr_total"} <= ids
    assert parsed.declared_schemas == {"finance": "FINANCE", "hr": "HR", "legacy": "LEGACY"}
    assert parsed.locations["table:finance.employees"].file == "finance_tables.sql"


def test_the_same_object_twice_in_one_schema_is_still_a_duplicate():
    with pytest.raises(DuplicateDefinitionError, match="table:hr.t is defined in 2 places"):
        parse_sources_detailed({"a.sql": "CREATE TABLE hr.t (x NUMBER);\n", "b.sql": "CREATE TABLE HR.T (y NUMBER);\n"})
    parsed = parse_sources_detailed({"a.sql": "CREATE TABLE hr.t (x NUMBER);\n", "b.sql": "CREATE TABLE t (y NUMBER);\n"})
    assert {o.object_id for o in parsed.objects} == {"table:hr.t", "table:legacy.t"}


@pytest.mark.parametrize("files, words", [
    ({"a.sql": "CREATE TABLE hr.a (x NUMBER);\n", "b.sql": 'CREATE TABLE "Hr".b (x NUMBER);\n'}, "all become schema hr"),
    ({"a.sql": 'CREATE TABLE "legacy".a (x NUMBER);\n'}, r"LEGACY \(the upload schema\)"),
    ({"a.sql": 'CREATE TABLE "my schema".a (x NUMBER);\n'}, "is not a schema name PixelVyne supports"),
])
def test_schemas_that_cannot_be_told_apart_are_refused(files, words):
    with pytest.raises(AmbiguousSchemaError, match=words):
        parse_sources_detailed(files)


# ------------------------------------------------------------------ name resolution

def test_unqualified_names_resolve_in_the_objects_own_schema(parsed):
    assert deps(parsed, "function:hr.headcount") == ["table:hr.employees"]
    assert deps(parsed, "function:legacy.local_count") == ["table:legacy.employees"]


def test_qualified_names_resolve_across_schemas(parsed):
    assert deps(parsed, "function:legacy.hr_total") == ["table:hr.employees", "table:legacy.depts"]
    assert deps(parsed, "function:legacy.hr_last") == ["sequence:hr.emp_seq"]
    assert deps(parsed, "function:legacy.fin_total") == ["table:finance.ledger"]
    assert deps(parsed, "table:legacy.depts") == ["table:hr.employees"]                     # a cross-schema FK
    assert set(deps(parsed, "function:legacy.uses_hr_code")) == {"function:hr.headcount", "function:hr.pay_pkg.net"}


def test_a_missing_object_of_an_uploaded_schema_is_missing_not_external(parsed):
    assert deps(parsed, "function:legacy.hr_gap") == ["unresolved:hr.contractors"]
    assert classify_reference("unresolved:hr.contractors", {"legacy", "hr", "finance"}) == "missing"
    graph = analyze_dependencies(parsed.objects)
    assert {u.reference: u.kind for u in graph.unresolved} == {"unresolved:hr.contractors": "missing"}


def test_a_routine_of_another_schema_is_never_found_by_its_name_alone():
    parsed = parse_sources_detailed({
        "hr.sql": "CREATE OR REPLACE FUNCTION hr.calc RETURN NUMBER AS BEGIN RETURN 1; END;\n/\n",
        "legacy.sql": "CREATE OR REPLACE FUNCTION f RETURN NUMBER AS BEGIN RETURN calc(); END;\n/\n"})
    assert deps(parsed, "function:legacy.f") == []
    contexts = build_contexts(parsed.objects)
    assert "calc" not in contexts["function:legacy.f"].known_functions       # the translator will not call it


# ------------------------------------------------------------------ the map: routing and readiness

def test_routes_follow_the_schema_map(parsed):
    with schema_map_in_use(MAP):
        routes = {k: v.value for k, v in routes_for(parsed.objects).items()}
    assert routes["function:legacy.local_count"] == "rules"
    assert routes["function:legacy.hr_total"] == "rules"                     # HR is mapped: the rules apply it
    assert routes["function:legacy.hr_last"] == "review"                     # hands a sequence number on
    assert routes["function:legacy.fin_total"] == "review"                   # FINANCE is not
    assert routes["function:hr.headcount"] == "review"                       # routines outside the upload schema
    assert routes["function:legacy.uses_hr_code"] == "review"
    assert routes["table:finance.ledger"] == "schema"                        # the contract's route for tables


def test_readiness_explains_every_unmapped_or_missing_object():
    from app.contracts import SourceFile
    from app.orchestration.oracle_dialect import ORACLE
    from app.orchestration.pipeline import analyse

    with schema_map_in_use(MAP):
        report = analyse([SourceFile.of(n, t) for n, t in FILES.items()], ORACLE).readiness
    found = {(f.object_id, f.code.value) for f in report.findings}
    assert ("table:finance.ledger", "REVIEW_FEATURE") in found and ("table:finance.employees", "REVIEW_FEATURE") in found
    assert ("function:legacy.fin_total", "REVIEW_FEATURE") in found
    assert ("function:legacy.hr_gap", "UNRESOLVED_REFERENCE") in found                 # stops it: a file is missing
    details = {f.object_id: f.detail for f in report.findings if f.code.value == "REVIEW_FEATURE"}
    assert "Oracle schema finance, which is not in the project's schema map" in details["table:finance.ledger"]
    assert not any(f.object_id == "function:legacy.hr_total" for f in report.findings if f.severity.value != "warning")


def test_with_every_schema_mapped_nothing_goes_to_review_for_its_schema(parsed):
    with schema_map_in_use({**MAP, "finance": "finance_pg"}):
        routes = {k: v.value for k, v in routes_for(parsed.objects).items()}
        report = detect_features("x", references=["table:finance.ledger"])
    assert routes["function:legacy.fin_total"] == "rules" and report.handling is Handling.RULE


# ------------------------------------------------------------------ translation with per-schema column types

def test_same_named_tables_keep_their_own_column_types():
    types = column_types_from_ddl(TABLE_SOURCES)
    assert types["hr.employees.salary"] == "DATE" and types["finance.employees.salary"] == "NUMBER"
    assert "employees.salary" not in types                     # unqualified means the upload schema's employees
    assert types["employees.full_name"] == "VARCHAR2(50)"


def test_a_cross_schema_routine_translates_to_the_mapped_names(parsed):
    obj = next(o for o in parsed.objects if o.object_id == "function:legacy.hr_total")
    context = build_contexts(parsed.objects)[obj.object_id]
    with schema_map_in_use(MAP):
        result = translate_plsql(obj.source_code, kind="function", name="hr_total", context=context)
    assert result.unsupported == []
    assert "FROM hr_target.employees AS e JOIN depts AS d" in result.code
    last = next(o for o in parsed.objects if o.object_id == "function:legacy.hr_last")
    with schema_map_in_use(MAP):
        result = translate_plsql(last.source_code, kind="function", name="hr_last",
                                 context=build_contexts(parsed.objects)[last.object_id])
    assert "CURRVAL('hr_target.emp_seq')" in result.code


# ------------------------------------------------------------------ a whole run (fake stages)

def test_a_multi_schema_run_converts_only_what_the_map_allows():
    from tests.test_pipeline_engine import FakeStages, run, statuses

    class RoutingStages(FakeStages):
        """Converts like the real converter routes: a review route is never converted by rules."""
        def convert(self, obj, feedback=None, *, context=None, run_id=None):
            report = detect_features(obj.source_code, references=[obj.object_id, *obj.depends_on])
            if report.handling is Handling.REVIEW:
                return ConversionResult(object_id=obj.object_id, version=1, tool=ConversionTool.SQLGLOT,
                                        target_code="", compiled_ok=False, compile_error=report.review_reason(),
                                        needs_review=True, failure_code="review_required")
            return super().convert(obj, feedback, context=context, run_id=run_id)

    stages = RoutingStages()
    with schema_map_in_use(MAP):
        result = run(FILES, stages=stages)
    got = statuses(result)
    assert got["function:legacy.local_count"] == "passed" and got["function:legacy.hr_total"] == "passed"
    # The fake migrator calls finance's table present; the engine never believes that of an unmapped schema.
    assert got["function:legacy.fin_total"] == "not_converted" and got["function:hr.headcount"] == "needs_human"
    assert got["function:legacy.both_totals"] == "not_converted"            # depends on a review object
    assert got["function:legacy.hr_gap"] == "not_converted"                 # stopped by readiness
    assert got["function:legacy.uses_hr_code"] == "not_converted"           # calls HR routines
    assert {"function:legacy.fin_total", "function:hr.headcount", "function:hr.pay_pkg.net"}.isdisjoint(stages.converted)


# ------------------------------------------------------------------ the prepared target, per mapped schema

psycopg = pytest.importorskip("psycopg")

from tests.test_prepared_target import _admin_connect, environment  # noqa: E402
from app.migration.prepared_target import PreparedTargetSchema  # noqa: E402
from app.migration.target_roles import ensure_roles  # noqa: E402
from tests.target_pg import DEPLOYER_PASSWORD, RUNNER_PASSWORD  # noqa: E402


@pytest.fixture
def two_schema_target():
    import uuid

    try:
        server = _admin_connect()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    name = f"pv_test_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with _admin_connect(name) as admin:
            admin.execute("""
                CREATE TABLE public.employees (emp_id numeric PRIMARY KEY, full_name varchar(50));
                CREATE SCHEMA hr_target;
                CREATE TABLE hr_target.employees (emp_id numeric PRIMARY KEY, salary timestamp(0), dept_id numeric);
                CREATE SEQUENCE hr_target.emp_seq START WITH 100;
            """)
            admin.autocommit = False
            ensure_roles(admin, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
            admin.execute("GRANT USAGE ON SCHEMA hr_target TO pv_deployer, pv_runner")
            admin.execute("GRANT SELECT, REFERENCES, TRIGGER ON hr_target.employees TO pv_deployer")
            admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON hr_target.employees TO pv_runner")
            admin.execute("GRANT USAGE, SELECT ON hr_target.emp_seq TO pv_runner")
            admin.commit()
        yield name
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


def _check(name: str, tables: list[str], sequences: list[str], schema_map=MAP):
    from app.contracts import SourceFile

    sources = [SourceFile.of(n, t) for n, t in FILES.items()]
    with schema_map_in_use(schema_map):
        result = PreparedTargetSchema().migrate(sources, environment(name), expected_tables=tables,
                                                expected_sequences=sequences)
    return result, {o.object_id: o for o in result.objects}


def test_db_each_table_is_checked_in_its_mapped_schema(two_schema_target):
    result, got = _check(two_schema_target, ["table:legacy.employees", "table:hr.employees", "table:finance.ledger"],
                         ["sequence:hr.emp_seq"])
    assert [o.object_id for o in result.objects] == ["table:finance.ledger", "table:hr.employees",
                                                     "table:legacy.employees", "sequence:hr.emp_seq"]
    assert got["table:legacy.employees"].status is SchemaObjectStatus.PRESENT
    assert got["table:legacy.employees"].definition.target_schema == "public"
    hr = got["table:hr.employees"]
    assert hr.status is SchemaObjectStatus.PRESENT, hr.reason
    assert hr.definition.target_schema == "hr_target" and [c.name for c in hr.definition.columns] == [
        "emp_id", "salary", "dept_id"]                                       # hr's columns, not public's
    assert got["sequence:hr.emp_seq"].status is SchemaObjectStatus.PRESENT
    assert got["sequence:hr.emp_seq"].definition.target_schema == "hr_target"
    finance = got["table:finance.ledger"]
    assert finance.status is SchemaObjectStatus.MISSING and "not in the project's schema map" in finance.reason
    assert result.problems == []


def test_db_a_same_named_table_in_public_never_passes_for_another_schemas(two_schema_target):
    # hr mapped to a schema without the table: public.employees (legacy's) must not be taken for it
    with _admin_connect(two_schema_target) as admin:
        admin.execute("CREATE SCHEMA hr_empty; GRANT USAGE ON SCHEMA hr_empty TO pv_deployer, pv_runner")
    result, got = _check(two_schema_target, ["table:hr.employees"], [], {"legacy": "public", "hr": "hr_empty"})
    assert got["table:hr.employees"].status is SchemaObjectStatus.MISSING
    assert got["table:hr.employees"].reason.startswith("not in schema hr_empty")
    assert any("missing table(s) in hr_empty: employees" in p for p in result.problems)


def test_db_a_mapped_schema_without_rights_or_that_does_not_exist_is_a_problem(two_schema_target):
    with _admin_connect(two_schema_target) as admin:
        admin.execute("REVOKE USAGE ON SCHEMA hr_target FROM pv_runner")
    result, _ = _check(two_schema_target, ["table:hr.employees"], [])
    assert any("pv_runner lacks USAGE on schema hr_target" in p for p in result.problems)
    result, _ = _check(two_schema_target, ["table:hr.employees"], [], {"legacy": "public", "hr": "hr_nowhere"})
    assert any("schema hr_nowhere (in the schema map) does not exist in the target" in p for p in result.problems)
