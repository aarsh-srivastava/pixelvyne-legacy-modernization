"""The LEGACY / HR / FINANCE scenario through the whole pipeline (samples/multi_schema).

Real: the parser, readiness and routing, M3a planning (its statements create the target), the
prepared-target check, the converter (rules; Gemini off), the restricted deployer, and PostgreSQL
validation as pv_runner. Stood in: Oracle's answers, written below by hand from the seed rows,
because no live Oracle runs are authorised. Schema map: legacy -> public, hr -> hr_target;
FINANCE is unmapped. Needs the test database (PV_TEST_ADMIN_URL); skipped without it.
"""

from __future__ import annotations

import contextlib
import uuid
from decimal import Decimal
from pathlib import Path

import pytest

from app.contracts import (
    ExecutionResult,
    MigrationOptions,
    ObjectStatus,
    RunStatus,
    SchemaObjectStatus,
    SourceFile,
    TestCase,
    TestStatus,
    ValidationResult,
    ValidationStatus,
)
from app.schema.active import schema_map_in_use

psycopg = pytest.importorskip("psycopg")

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = ROOT / "samples" / "multi_schema" / "oracle"
MAP = {"legacy": "public", "hr": "hr_target"}

SEED = """
INSERT INTO hr_target.departments VALUES (10, 'Sales'), (20, 'Operations');
INSERT INTO hr_target.employees VALUES (1, 'Asha Verma', 10, 5000.00), (2, 'Rohan Mehta', 10, 7000.50),
                                       (3, 'Mira Iyer', 20, 4000.00);
INSERT INTO public.employees VALUES (101, 'Old Account A', 1), (102, 'Old Account B', NULL);
INSERT INTO public.payroll VALUES (1, 101, 900.00);
"""

#: Oracle's answers for the same rows (stand-in: written by hand, never by PostgreSQL).
CASES = {
    "function:legacy.local_count": [("ms-local", {}, Decimal(2))],
    "function:legacy.hr_staff": [("ms-hr-staff", {}, Decimal(3))],
    "function:legacy.dept_payroll": [("ms-pay-10", {"p_dept": 10}, Decimal("12000.50")),
                                     ("ms-pay-20", {"p_dept": 20}, Decimal("4000.00")),
                                     ("ms-pay-99", {"p_dept": 99}, Decimal(0))],
    "function:legacy.all_staff": [("ms-all", {}, Decimal(5))],
    "function:legacy.fin_total": [("ms-fin", {}, Decimal(0))],
    "function:legacy.fin_per_head": [("ms-fin-head", {}, Decimal(0))],
    "function:hr.headcount": [("ms-hr-head", {}, Decimal(3))],
    "function:legacy.uses_hr_code": [("ms-uses-hr", {}, Decimal(3))],
    "function:legacy.contractors": [("ms-contractors", {}, Decimal(0))],
}
ANSWERS = {test_id: answer for cases in CASES.values() for test_id, _, answer in cases}


def sources() -> list[SourceFile]:
    return [SourceFile.of(p.name, p.read_text(encoding="utf-8")) for p in sorted(SCENARIO.glob("*.sql"))]


def scenario_cases(object_id: str, with_edge_cases: bool = False) -> list[TestCase]:
    return [TestCase(test_id=t, object_id=object_id, description="multi-schema scenario", inputs=inputs,
                     origin="golden") for t, inputs, _ in CASES.get(object_id, [])]


def stand_in_stages(env, objects, options, llm):
    """The real converter and deployer, and validation on PostgreSQL as pv_runner; Oracle's side of
    each test is its answer above."""
    from app.migration.postgres_deployer import PostgresDeployer
    from app.orchestration.oracle_dialect import ORACLE
    from app.orchestration.stages import ObjectStages, _tables
    from app.validation.comparator import compare
    from app.validation.harness import _guarded
    from app.validation.postgres_runner import run_postgres

    @contextlib.contextmanager
    def opened():
        by_id, tables = {o.object_id: o for o in objects}, _tables(objects)
        with psycopg.connect(env.deployer_url.get_secret_value()) as deployer, \
                psycopg.connect(env.runner_url.get_secret_value()) as runner:
            converter = ORACLE.translator(PostgresDeployer(deployer, database=env.database_name), objects, llm)

            def validate(obj, cases, version):
                outcomes = []
                for case in cases:
                    target = _guarded("postgres", run_postgres, runner, obj, case, tables, by_id)
                    source = ExecutionResult(engine="oracle", test_id=case.test_id,
                                             return_value=ANSWERS[case.test_id])
                    outcomes.append(compare(case, source, target))
                runner.rollback()
                failed = sum(o.status is TestStatus.FAILED for o in outcomes)
                errors = sum(o.status is TestStatus.ERROR for o in outcomes)
                return ValidationResult(
                    object_id=obj.object_id, conversion_version=version, tests=outcomes,
                    passed=len(outcomes) - failed - errors, failed=failed,
                    status=(ValidationStatus.REQUIRES_REPAIR if failed else
                            ValidationStatus.NEEDS_HUMAN if errors else ValidationStatus.PASSED))

            yield ObjectStages(converter=converter, validate=validate, oracle_answers="recorded", stand_in=True)
    return opened()


@pytest.fixture(scope="module")
def scenario():
    """A throwaway target created from the M3a plan, the roles, the seed rows; then the run."""
    from app.migration.prepared_target import PreparedTargetSchema
    from app.migration.target_roles import ensure_roles
    from app.orchestration.pipeline import PipelineEngine, analyse
    from app.orchestration.oracle_dialect import ORACLE
    from app.schema.ddl import plan_schema
    from tests.test_prepared_target import environment
    from tests.target_pg import DEPLOYER_PASSWORD, RUNNER_PASSWORD, _admin_connect

    try:
        server = _admin_connect()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    name = f"pv_ms_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with schema_map_in_use(MAP):
            files = sources()
            objects = analyse(files, ORACLE).objects
            tables = [o.object_id for o in objects if o.type.value == "table"]
            sequences = [o.object_id for o in objects if o.type.value == "sequence"]
            plan = plan_schema([f.text for f in files], expected_tables=tables, expected_sequences=sequences)
            with _admin_connect(name) as admin:
                admin.execute("CREATE SCHEMA hr_target")          # part 2 will do this with the restricted role
                for statement in plan.statements:
                    admin.execute(statement)
                admin.execute(SEED)
                admin.autocommit = False
                ensure_roles(admin, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
                admin.execute("GRANT USAGE ON SCHEMA hr_target TO pv_deployer, pv_runner")
                admin.execute("GRANT SELECT, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA hr_target TO pv_deployer")
                admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA hr_target TO pv_runner")
                admin.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA hr_target TO pv_runner")
                admin.commit()
            engine = PipelineEngine(stand_in_stages, oracle_answers="recorded", tests_for=scenario_cases,
                                    redis_check=lambda url: None, gemini_configured=lambda: False)
            run = engine.run_migration(files, MigrationOptions(gemini=False), environment(name),
                                       schema=PreparedTargetSchema(), run_id="pv-multi-schema")
            with _admin_connect(name) as admin:
                deployed = dict(admin.execute(
                    "SELECT p.proname, pg_get_functiondef(p.oid) FROM pg_proc p "
                    "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public'").fetchall())
        yield plan, run, deployed
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


def test_db_the_plan_puts_every_object_where_the_map_says(scenario):
    plan, _, _ = scenario
    placed = {t.object_id: t.target_schema for t in plan.tables} | {s.object_id: s.target_schema for s in plan.sequences}
    assert placed == {"table:hr.departments": "hr_target", "table:hr.employees": "hr_target",
                      "sequence:hr.emp_seq": "hr_target", "table:legacy.employees": "public",
                      "table:legacy.payroll": "public", "sequence:legacy.payroll_seq": "public"}
    assert set(plan.refused) == {"table:finance.ledger", "table:finance.employees"}
    assert all("finance is not in the project's schema map" in r for r in plan.refused.values())
    assert ("table:legacy.employees", "table:hr.employees") in plan.references              # across schemas
    assert any("REFERENCES hr_target.employees (emp_id)" in s for s in plan.statements)
    assert plan.target_schemas == ["hr_target", "public"]


def test_db_the_run_completes_despite_the_unmapped_schema(scenario):
    _, run, _ = scenario
    assert run.status is RunStatus.COMPLETED and run.problems == []
    assert run.stand_in and run.oracle_answers == "recorded"


def test_db_the_target_check_finds_each_table_in_its_own_schema(scenario):
    _, run, _ = scenario
    by_id = {o.object_id: o for o in run.schema_result.objects}
    for object_id in ("table:hr.employees", "table:hr.departments", "sequence:hr.emp_seq"):
        assert by_id[object_id].status is SchemaObjectStatus.PRESENT, by_id[object_id].reason
        assert by_id[object_id].definition.target_schema == "hr_target"
    for object_id in ("table:legacy.employees", "table:legacy.payroll", "sequence:legacy.payroll_seq"):
        assert by_id[object_id].status is SchemaObjectStatus.PRESENT, by_id[object_id].reason
        assert by_id[object_id].definition.target_schema == "public"
    assert [c.name for c in by_id["table:hr.employees"].definition.columns] == ["emp_id", "full_name", "dept_id",
                                                                                "salary"]
    assert by_id["table:finance.ledger"].status is SchemaObjectStatus.MISSING
    assert "not in the project's schema map" in by_id["table:finance.ledger"].reason


def test_db_every_object_ends_as_the_scenario_says(scenario):
    _, run, _ = scenario
    status = {o.object_id: o.status for o in run.objects}
    for passed in ("function:legacy.local_count", "function:legacy.hr_staff", "function:legacy.dept_payroll",
                   "function:legacy.all_staff", "table:hr.employees", "table:legacy.employees",
                   "sequence:hr.emp_seq"):
        assert status[passed] is ObjectStatus.PASSED, (passed, run.outcome(passed).reason)
    assert status["table:finance.ledger"] is ObjectStatus.NEEDS_HUMAN
    assert status["function:hr.headcount"] is ObjectStatus.NEEDS_HUMAN
    assert "only routines of the upload schema" in run.outcome("function:hr.headcount").reason
    fin = run.outcome("function:legacy.fin_total")
    assert fin.status is ObjectStatus.NOT_CONVERTED and fin.blocked_by == ["table:finance.ledger"]
    head = run.outcome("function:legacy.fin_per_head")       # through fin_total, a call without brackets
    assert head.status is ObjectStatus.NOT_CONVERTED and head.blocked_by == ["table:finance.ledger"]
    uses = run.outcome("function:legacy.uses_hr_code")
    assert uses.status is ObjectStatus.NOT_CONVERTED and uses.blocked_by == ["function:hr.headcount"]
    contractors = run.outcome("function:legacy.contractors")
    assert contractors.status is ObjectStatus.NOT_CONVERTED and "hr.contractors" in contractors.reason


def test_db_the_deployed_code_uses_the_mapped_schemas_and_real_calls(scenario):
    _, _, deployed = scenario
    assert "hr_target.employees" in deployed["dept_payroll"] and "hr_target.departments" in deployed["dept_payroll"]
    assert "hr_target.employees" in deployed["hr_staff"]
    assert "LOCAL_COUNT() + HR_STAFF()" in deployed["all_staff"]
    assert "fin_total" not in deployed and "headcount" not in deployed and "contractors" not in deployed


def test_db_the_same_name_in_three_schemas_never_mixes(scenario):
    _, run, _ = scenario
    ids = {o.object_id for o in run.objects}
    assert {"table:legacy.employees", "table:hr.employees", "table:finance.employees"} <= ids
    local = run.outcome("function:legacy.local_count")
    assert local.status is ObjectStatus.PASSED                # 2 LEGACY rows, not HR's 3
