"""Schema-aware translation and review routing (milestone "schema-aware migration", part B).

Every translation path resolves an Oracle schema qualifier through the run's schema map: SQL
(tables, columns, joins, DML, NEXTVAL/CURRVAL, calls), PL/SQL bodies (SELECT INTO, assignments,
cursor loops, DML), anchored types (%TYPE, %ROWTYPE, parameters) and expressions. A schema the map
leaves out is never guessed: the object goes to review (features) or the translator reports it.
"""

from __future__ import annotations

import os
import uuid

import pytest

from app.migration.features import OUTSIDE_SCHEMA_MAP, Handling, detect_features, schema_map_findings
from app.migration.plsql_translator import translate_plsql, translate_type
from app.migration.sql_translator import translate_expression, translate_sql
from app.schema.active import NoSchemaMapInUse, active_schema_map, schema_map_in_use
from app.schema.schema_map import SchemaMapError

MAP = {"legacy": "public", "hr": "hr_target"}          # finance is deliberately left out


def sql(text: str, schema_map=MAP) -> str:
    result = translate_sql(text, schema_map=schema_map)
    assert result.successful, result.unsupported_features
    return result.target_sql


def problems(text: str, schema_map=MAP) -> list[str]:
    result = translate_sql(text, schema_map=schema_map)
    assert not result.successful
    return result.unsupported_features


# ------------------------------------------------------------------ SQL

@pytest.mark.parametrize("oracle, postgres", [
    ("SELECT legacy.emp_seq.NEXTVAL FROM dual", "SELECT NEXTVAL('public.emp_seq')"),
    ("SELECT hr.emp_seq.NEXTVAL FROM dual", "SELECT NEXTVAL('hr_target.emp_seq')"),
    ("SELECT HR.EMP_SEQ.CURRVAL FROM dual", "SELECT CURRVAL('hr_target.emp_seq')"),
    ('SELECT "LEGACY"."EMP_SEQ".NEXTVAL FROM dual', "SELECT NEXTVAL('public.emp_seq')"),
    ('SELECT LEGACY."EmpSeq".NEXTVAL FROM dual', "SELECT NEXTVAL('public.\"EmpSeq\"')"),
    ('SELECT legacy."Emp""Seq".NEXTVAL FROM dual', "SELECT NEXTVAL('public.\"Emp\"\"Seq\"')"),
    ("SELECT emp_seq.NEXTVAL FROM dual", "SELECT NEXTVAL('emp_seq')"),        # unqualified: unchanged
])
def test_sequences_are_named_by_their_target_schema_with_their_case(oracle, postgres):
    assert sql(oracle) == postgres


def test_tables_columns_joins_and_dml_use_the_target_schema():
    assert sql("SELECT e.salary FROM hr.employees e JOIN legacy.depts d ON d.dept_id = e.dept_id") == (
        "SELECT e.salary FROM hr_target.employees AS e JOIN public.depts AS d ON d.dept_id = e.dept_id")
    assert sql("SELECT hr.employees.salary FROM hr.employees") == (
        "SELECT hr_target.employees.salary FROM hr_target.employees")
    assert sql("INSERT INTO hr.employees (emp_id) VALUES (1)") == "INSERT INTO hr_target.employees (emp_id) VALUES (1)"
    assert sql("UPDATE legacy.depts SET name = 'x' WHERE dept_id = 1") == (
        "UPDATE public.depts SET name = 'x' WHERE dept_id = 1")
    assert sql("DELETE FROM hr.employees WHERE emp_id = 1") == "DELETE FROM hr_target.employees WHERE emp_id = 1"


def test_quoted_names_follow_oracle_case_rules():
    assert sql('SELECT "SALARY" FROM "HR"."EMPLOYEES"') == "SELECT salary FROM hr_target.employees"
    assert sql('SELECT "USER" FROM hr.employees') == 'SELECT "user" FROM hr_target.employees'   # reserved
    assert sql('SELECT "Mixed" FROM hr."Odd Table"') == 'SELECT "Mixed" FROM hr_target."Odd Table"'


@pytest.mark.parametrize("oracle, words", [
    ("SELECT finance.ledger_seq.NEXTVAL FROM dual", "finance"),
    ("SELECT amount FROM finance.ledger", "finance"),
    ("SELECT l.amount FROM legacy.depts d JOIN finance.ledger l ON l.dept_id = d.dept_id", "finance"),
    ("INSERT INTO finance.ledger (id) VALUES (1)", "finance"),
    ("SELECT x FROM db.hr.employees", "three parts"),
])
def test_a_schema_outside_the_map_is_reported_never_guessed(oracle, words):
    found = problems(oracle)
    assert any(words in p for p in found), found


def test_calls_into_the_upload_schema_drop_the_schema_and_other_schemas_are_reported():
    known = {"calc", "payroll_pkg.net_pay"}
    assert translate_sql("SELECT legacy.calc(1) FROM dual", schema_map=MAP, known_functions=known).target_sql == \
        "SELECT CALC(1)"
    assert translate_sql("SELECT legacy.payroll_pkg.net_pay(1) FROM dual", schema_map=MAP,
                         known_functions=known).target_sql == "SELECT payroll_pkg.net_pay(1)"
    assert any("not deployed yet" in p for p in problems("SELECT hr.calc(1) FROM dual"))
    assert problems("SELECT finance.calc(1) FROM dual")


def test_without_an_explicit_map_the_map_in_force_applies():
    assert translate_sql("SELECT hr.emp_seq.NEXTVAL FROM dual").unsupported_features    # default: legacy only
    with schema_map_in_use(MAP):
        assert active_schema_map() == {"hr": "hr_target", "legacy": "public"}
        assert translate_sql("SELECT hr.emp_seq.NEXTVAL FROM dual").target_sql == "SELECT NEXTVAL('hr_target.emp_seq')"
        assert translate_expression("hr.emp_seq.NEXTVAL + 1").target_sql == "NEXTVAL('hr_target.emp_seq') + 1"
    assert active_schema_map() == {"legacy": "public"}


def test_an_invalid_map_never_comes_into_force():
    with pytest.raises(SchemaMapError):
        with schema_map_in_use({"legacy": "public", "hr": "pg_catalog"}):
            pass                                                                    # pragma: no cover
    assert active_schema_map() == {"legacy": "public"}


def test_connect_by_maps_its_table_once():
    got = sql("SELECT emp_id, LEVEL AS lvl FROM hr.employees START WITH manager_id IS NULL "
              "CONNECT BY PRIOR emp_id = manager_id")
    assert "hr_target.employees" in got and " hr.employees" not in got


# ------------------------------------------------------------------ PL/SQL

PROCEDURE = """CREATE OR REPLACE PROCEDURE give_raise(p_id IN hr.employees.emp_id%TYPE) AS
  v_sal hr.employees.salary%TYPE;
  v_row legacy.audit_log%ROWTYPE;
  v_id NUMBER;
BEGIN
  SELECT salary INTO v_sal FROM hr.employees WHERE emp_id = p_id;
  v_id := legacy.audit_seq.NEXTVAL;
  FOR r IN (SELECT emp_id FROM hr.employees e JOIN legacy.depts d ON d.dept_id = e.dept_id) LOOP
    UPDATE hr.employees SET salary = salary + 1 WHERE emp_id = r.emp_id;
  END LOOP;
  INSERT INTO legacy.audit_log (id, emp_id) VALUES (v_id, p_id);
END;"""


def test_every_plsql_path_uses_the_target_schema():
    with schema_map_in_use(MAP):
        result = translate_plsql(PROCEDURE, kind="procedure", name="give_raise")
    assert result.unsupported == []
    code = result.code
    for expected in ("p_id hr_target.employees.emp_id%TYPE", "v_sal hr_target.employees.salary%TYPE",
                     "v_row public.audit_log%ROWTYPE", "INTO STRICT v_sal FROM hr_target.employees",
                     "v_id := NEXTVAL('public.audit_seq')",
                     "FOR r IN SELECT emp_id FROM hr_target.employees AS e JOIN public.depts AS d",
                     "UPDATE hr_target.employees SET", "INSERT INTO public.audit_log"):
        assert expected in code, (expected, code)
    assert "hr." not in code.replace("hr_target.", "") and "legacy." not in code


@pytest.mark.parametrize("change", [
    ("v_sal hr.employees.salary%TYPE", "v_sal finance.ledger.amount%TYPE"),
    ("v_row legacy.audit_log%ROWTYPE", "v_row finance.ledger%ROWTYPE"),
    ("p_id IN hr.employees.emp_id%TYPE", "p_id IN finance.ledger.id%TYPE"),
    ("FROM hr.employees WHERE emp_id = p_id", "FROM finance.ledger WHERE id = p_id"),
    ("legacy.audit_seq.NEXTVAL", "finance.audit_seq.NEXTVAL"),
    ("UPDATE hr.employees", "UPDATE finance.employees"),
])
def test_an_unmapped_schema_anywhere_in_plsql_stops_the_rules(change):
    with schema_map_in_use(MAP):
        result = translate_plsql(PROCEDURE.replace(*change), kind="procedure", name="give_raise")
    assert any("finance" in p and "schema map" in p for p in result.unsupported), result.unsupported


def test_anchored_types():
    columns = {"employees.salary": "NUMBER(10,2)", "hr.employees.salary": "NUMBER(10,2)"}
    with schema_map_in_use(MAP):
        assert translate_type("employees.salary%TYPE", columns) == ("employees.salary%TYPE", "number")
        assert translate_type("hr.employees.salary%TYPE", columns) == ("hr_target.employees.salary%TYPE", "number")
        assert translate_type('"HR"."EMPLOYEES"."SALARY"%TYPE', columns)[0] == "hr_target.employees.salary%TYPE"
        assert translate_type('legacy."Emp Table"%ROWTYPE') == ('public."Emp Table"%ROWTYPE', "other")
        assert translate_type("c_emps%ROWTYPE") == ("c_emps%ROWTYPE", "other")       # a cursor's row
        with pytest.raises(ValueError, match="finance"):
            translate_type("finance.ledger.amount%TYPE")


def test_triggers_on_tables_of_another_schema_are_never_attached_to_the_wrong_table():
    trigger = ("CREATE OR REPLACE TRIGGER audit_trg AFTER UPDATE ON {} FOR EACH ROW BEGIN "
               "INSERT INTO legacy.audit_log (id) VALUES (legacy.audit_seq.NEXTVAL); END;")
    with schema_map_in_use(MAP):
        for table in ("employees", "legacy.employees", "LEGACY.EMPLOYEES"):
            result = translate_plsql(trigger.format(table), kind="trigger", name="audit_trg")
            assert result.unsupported == [] and "AFTER update ON employees" in result.code
            assert "NEXTVAL('public.audit_seq')" in result.code
        hr = translate_plsql(trigger.format("hr.employees"), kind="trigger", name="audit_trg")
        fin = translate_plsql(trigger.format("finance.ledger"), kind="trigger", name="audit_trg")
    assert hr.unsupported == ["trigger on hr.employees: triggers on tables outside the upload schema (legacy) "
                              "are not deployed yet"]
    assert fin.unsupported == ["trigger table finance.ledger is in Oracle schema finance, which is not in the "
                               "project's schema map"]


def test_schema_qualified_package_members_are_package_references():
    constants = {"payroll_pkg.c_allowance": "2500"}
    got = translate_sql("SELECT legacy.payroll_pkg.c_allowance FROM dual", schema_map=MAP, constants=constants)
    assert got.target_sql == "SELECT 2500" and got.successful
    other = translate_sql("SELECT hr.payroll_pkg.c_allowance FROM dual", schema_map=MAP, constants=constants)
    assert any("package member in Oracle schema hr" in p for p in other.unsupported_features)
    assert sql("SELECT legacy.employees.salary FROM legacy.employees") == (   # a table, not a package
        "SELECT public.employees.salary FROM public.employees")


def test_ctes_subqueries_and_merge_are_mapped():
    assert sql("WITH h AS (SELECT * FROM hr.employees) SELECT * FROM h") == (
        "WITH h AS (SELECT * FROM hr_target.employees) SELECT * FROM h")
    assert "FROM hr_target.employees" in sql("SELECT 1 FROM legacy.t WHERE EXISTS (SELECT 1 FROM hr.employees)")
    assert sql("MERGE INTO hr.employees e USING legacy.t s ON (e.id = s.id) WHEN MATCHED THEN UPDATE SET "
               "e.x = s.x").startswith("MERGE INTO hr_target.employees AS e USING public.t AS s")


def test_r14_is_mapped_exactly_once_with_any_map():
    # R14 translates its START WITH condition again, on SQL the map was already applied to. A second pass
    # would see hr_target (not an Oracle schema in the map) and refuse it, or swap hr and finance back.
    got = translate_sql("SELECT emp_id, LEVEL AS lvl FROM hr.employees START WITH emp_id = 1 "
                        "CONNECT BY PRIOR emp_id = manager_id", schema_map=MAP)
    assert got.successful, got.unsupported_features
    assert got.target_sql.count("hr_target.employees") >= 2 and "hr_target.hr_target" not in got.target_sql
    swapped = {"legacy": "public", "hr": "finance", "finance": "hr"}         # targets that are also keys
    twice = translate_sql("SELECT emp_id, LEVEL AS lvl FROM hr.employees START WITH emp_id = 1 "
                          "CONNECT BY PRIOR emp_id = manager_id", schema_map=swapped)
    assert twice.successful and "finance.employees" in twice.target_sql and "hr.employees" not in twice.target_sql


# ------------------------------------------------------------------ the map in force: isolation

def test_each_thread_sees_only_its_own_map_and_nothing_survives_an_exception():
    import threading

    barrier, seen, errors = threading.Barrier(3), {}, []

    def worker(name, schema_map):
        try:
            with schema_map_in_use(schema_map):
                barrier.wait(timeout=5)                     # all three inside their blocks at once
                result = translate_sql("SELECT hr.s.NEXTVAL FROM dual")
                seen[name] = (active_schema_map(), result.target_sql if result.successful else None)
                barrier.wait(timeout=5)
                if name == "b":
                    raise RuntimeError("the run crashed")
        except RuntimeError:
            try:                                            # a fresh thread has no map once its block ends
                seen[name + "_after"] = active_schema_map()
            except NoSchemaMapInUse:
                seen[name + "_after"] = "no map"
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=("a", MAP)),
               threading.Thread(target=worker, args=("b", {"legacy": "public", "hr": "hr_b"})),
               threading.Thread(target=worker, args=("c", {"legacy": "public"}))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert errors == []
    assert seen["a"] == ({"hr": "hr_target", "legacy": "public"}, "SELECT NEXTVAL('hr_target.s')")
    assert seen["b"] == ({"hr": "hr_b", "legacy": "public"}, "SELECT NEXTVAL('hr_b.s')")
    assert seen["c"] == ({"legacy": "public"}, None)                       # hr is not in c's map
    assert seen["b_after"] == "no map"                                     # never a default (0007)
    assert active_schema_map() == {"legacy": "public"}


def test_nested_maps_restore_the_outer_one_and_the_active_map_cannot_be_changed_through_a_copy():
    with schema_map_in_use(MAP):
        with pytest.raises(KeyError):
            with schema_map_in_use({"legacy": "public", "finance": "fin"}):
                assert active_schema_map()["finance"] == "fin"
                raise KeyError("x")
        got = active_schema_map()
        got["finance"] = "fin"                                   # a copy: the map in force is unchanged
        assert active_schema_map() == {"hr": "hr_target", "legacy": "public"}
    assert active_schema_map() == {"legacy": "public"}


# ------------------------------------------------------------------ review routing

ROUTINE = "CREATE OR REPLACE FUNCTION f RETURN NUMBER AS BEGIN RETURN 1; END;"
LLM_ROUTINE = ("CREATE OR REPLACE FUNCTION f RETURN VARCHAR2 AS v VARCHAR2(100); BEGIN "
               "SELECT LISTAGG(x, ',') WITHIN GROUP (ORDER BY x) INTO v FROM t; RETURN v; END;")


def _schema_findings(source: str, references: list[str]) -> list[str]:
    with schema_map_in_use(MAP):
        report = detect_features(source, references=references)
    return [f.detail for f in report.findings if f.feature == OUTSIDE_SCHEMA_MAP and f.handling is Handling.REVIEW]


def test_objects_in_or_using_an_unmapped_schema_go_to_review():
    assert _schema_findings(ROUTINE, ["function:finance.f"]) == [
        "it is in Oracle schema finance, which is not in the project's schema map"]
    assert _schema_findings(ROUTINE, ["function:legacy.f", "table:finance.ledger"]) == [
        "it uses finance.ledger, which is in Oracle schema finance, which is not in the project's schema map"]


def test_routines_outside_the_upload_schema_go_to_review():
    assert _schema_findings(ROUTINE, ["function:hr.f"]) == [
        "it is a function in schema hr: only routines of the upload schema (legacy) are deployed"]
    assert _schema_findings(ROUTINE, ["function:legacy.f", "function:hr.calc(number)"]) == [
        "it uses hr.calc, which is a function in schema hr: only routines of the upload schema (legacy) are deployed"]


def test_mapped_tables_are_converted_by_the_rules_but_never_by_gemini():
    assert _schema_findings(ROUTINE, ["function:legacy.f", "table:hr.employees", "table:legacy.t"]) == []
    with schema_map_in_use(MAP):
        assert detect_features(LLM_ROUTINE, references=["function:legacy.f", "table:legacy.t"]).handling \
            is Handling.LLM
    assert _schema_findings(LLM_ROUTINE, ["function:legacy.f", "table:hr.employees"]) == [
        "it uses objects in schema hr, and the Gemini prompt does not apply the schema map: only the "
        "deterministic rules may convert it"]


def test_unresolved_references_are_left_to_readiness_and_old_callers_see_no_change():
    with schema_map_in_use(MAP):
        assert schema_map_findings(["function:legacy.f", "unresolved:finance.ledger"]) == []
    assert detect_features(ROUTINE).findings == detect_features(ROUTINE, references=["function:legacy.f"]).findings


# ------------------------------------------------------------------ the analysis and readiness

def _analyse(files: dict[str, str], schema_map):
    from app.contracts import SourceFile
    from app.orchestration.oracle_dialect import ORACLE
    from app.orchestration.pipeline import analyse

    with schema_map_in_use(schema_map):
        return analyse([SourceFile.of(n, t) for n, t in files.items()], ORACLE)


UPLOAD = {"legacy.sql": """CREATE TABLE legacy.depts (dept_id NUMBER PRIMARY KEY);
CREATE OR REPLACE FUNCTION legacy.hr_total RETURN NUMBER AS v NUMBER; BEGIN SELECT SUM(salary) INTO v FROM hr.employees; RETURN v; END;
/
CREATE OR REPLACE FUNCTION legacy.fin_total RETURN NUMBER AS v NUMBER; BEGIN SELECT SUM(amount) INTO v FROM finance.ledger; RETURN v; END;
/
CREATE OR REPLACE FUNCTION legacy.dept_count RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM legacy.depts; RETURN v; END;
/
"""}


def test_readiness_says_what_the_map_does_with_another_schema():
    report = _analyse(UPLOAD, MAP).readiness
    details = {f.object_id: f.detail for f in report.findings if f.code.value == "EXTERNAL_REFERENCE"}
    assert details == {
        "function:legacy.hr_total": "requires a decision: refers to hr.employees, in another schema (the schema "
                                    "map sends hr to hr_target, but no uploaded file defines this object)",
        "function:legacy.fin_total": "requires a decision: refers to finance.ledger, in another schema (schema "
                                     "finance is not in the project's schema map, so nothing says where it goes "
                                     "in PostgreSQL)",
    }
    stopped = {e.object_id for e in report.objects if e.blocked_by}
    assert stopped == {"function:legacy.hr_total", "function:legacy.fin_total"}       # still stopped


# ------------------------------------------------------------------ runs and fix checks use their snapshot

psycopg = pytest.importorskip("psycopg")

from app.database.models import MigrationRunRecord, Project  # noqa: E402
from app.orchestration import migration_runs  # noqa: E402
from tests.test_fix_api import fix_queue  # noqa: E402,F401 - fixture
from tests.test_migration_runs import api, app_db, fake_engine, new_project, run_queued  # noqa: E402,F401


def test_a_run_is_translated_with_its_own_snapshot(api, app_db):
    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    api.put(f"/api/v1/projects/{project}/schema-map", json={"schema_map": MAP, "version": 1})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    seen = []
    engine = fake_engine()

    def recording(sources, **kw):
        changed = api.put(f"/api/v1/projects/{project}/schema-map",       # changed while the run is running
                          json={"schema_map": {"legacy": "public", "hr": "hr_other"}, "version": 2})
        assert changed.status_code == 200
        seen.append((active_schema_map(), translate_sql("SELECT hr.s.NEXTVAL FROM dual").target_sql))
        return engine(sources, **kw)

    assert run_queued(api, run_id, recording) == "completed"
    assert seen == [({"hr": "hr_target", "legacy": "public"}, "SELECT NEXTVAL('hr_target.s')")]
    assert active_schema_map() == {"legacy": "public"}                    # nothing leaks out of the run


def test_a_run_whose_snapshot_no_longer_validates_fails_before_the_engine(api, app_db):
    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    session, _ = app_db
    with session() as db:                                                 # e.g. ORACLE_USER changed since
        db.get(MigrationRunRecord, uuid.UUID(run_id)).schema_map = {"hr": "hr_target"}
        db.commit()
    called = []
    assert run_queued(api, run_id, lambda *a, **k: called.append(1)) == "failed"
    assert called == []
    with session() as db:
        error = db.get(MigrationRunRecord, uuid.UUID(run_id)).error
    assert error.startswith("The run's schema map cannot be used: ") and "upload schema legacy" in error


def test_a_crashing_run_leaves_no_map_behind_and_the_next_run_uses_its_own(api, app_db):
    first = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    api.put(f"/api/v1/projects/{first}/schema-map", json={"schema_map": MAP, "version": 1})
    crashing = api.post(f"/api/v1/projects/{first}/runs").json()["run_id"]
    second = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    plain = api.post(f"/api/v1/projects/{second}/runs").json()["run_id"]

    def crash(sources, **kw):
        assert active_schema_map() == {"hr": "hr_target", "legacy": "public"}
        raise RuntimeError("boom")
    assert run_queued(api, crashing, crash) == "failed"
    assert active_schema_map() == {"legacy": "public"}
    seen, engine = [], fake_engine()
    assert run_queued(api, plain, lambda s, **kw: (seen.append(active_schema_map()), engine(s, **kw))[1]) == \
        "completed"
    assert seen == [{"legacy": "public"}]


def test_a_queued_run_without_a_snapshot_is_refused_never_given_the_default(api, app_db):
    """Migration 0007: it fails before the lease, instead of running with the upload schema -> public."""
    from app.schema.map_state import RUN_WITHOUT_MAP

    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    session, _ = app_db
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(run_id))
        run.schema_map, run.schema_map_established = None, None
        db.commit()
    called = []
    assert run_queued(api, run_id, lambda *a, **k: called.append(1)) == "failed"
    assert called == []
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(run_id))
        assert run.error == RUN_WITHOUT_MAP and run.lease is None and run.started_at is None


def test_run_schema_map_refuses_with_a_message_safe_to_show(api, app_db):
    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    session, _ = app_db
    with session() as db:
        run = db.get(MigrationRunRecord, uuid.UUID(run_id))
        assert migration_runs.run_schema_map(db, run) == ({"legacy": "public"}, None)
        run.schema_map = {"legacy": "public", "hr": "hr; DROP TABLE x"}
        got, refusal = migration_runs.run_schema_map(db, run)
        assert got == {} and refusal.startswith("The run's schema map cannot be used: ")


# ------------------------------------------------------------------ a mapped name on real PostgreSQL

ADMIN_URL = os.getenv("PV_TEST_ADMIN_URL", "postgresql://sandbox:sandbox@localhost:5433/postgres")


def test_a_mapped_sequence_literal_runs_on_postgresql():
    try:
        server = psycopg.connect(ADMIN_URL, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL not reachable ({type(exc).__name__})")
    schema = f"pv_hr_{uuid.uuid4().hex[:8]}"
    with server:
        try:
            server.execute(f'CREATE SCHEMA {schema}; CREATE SEQUENCE {schema}.emp_seq START WITH 41; '
                           f'CREATE SEQUENCE {schema}."EmpSeq" START WITH 7')
            schema_map = {"legacy": "public", "hr": schema}
            first = sql("SELECT hr.emp_seq.NEXTVAL FROM dual", schema_map)
            quoted = sql('SELECT hr."EmpSeq".NEXTVAL FROM dual', schema_map)
            assert server.execute(first).fetchone()[0] == 41
            assert server.execute(sql("SELECT hr.emp_seq.CURRVAL FROM dual", schema_map)).fetchone()[0] == 41
            assert server.execute(quoted).fetchone()[0] == 7
        finally:
            server.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def test_a_fix_check_uses_its_runs_snapshot(api, app_db, fix_queue):
    from types import SimpleNamespace

    from app.contracts import TicketStatus
    from app.database.models import FixVerificationRecord
    from app.orchestration import fix_runs
    from tests.test_c2_run_job_consistency import _fix
    from tests.test_fix_api import _repair

    fix_id, _job = _fix(api, app_db)
    session, _ = app_db
    with session() as db:
        run = db.get(MigrationRunRecord, db.get(FixVerificationRecord, uuid.UUID(fix_id)).run_id)
        run.schema_map = {"hr": "hr_target", "legacy": "public"}
        db.get(Project, run.project_id).schema_map = {"legacy": "public", "hr": "hr_target"}
        db.commit()
    seen = []

    def verify(sources, **kw):
        seen.append(active_schema_map())
        return SimpleNamespace(status=TicketStatus.VERIFIED, reason="ok", fix=_repair(failed=0), retested=[])

    assert fix_runs.execute_fix(fix_id, verify, admin_url="x", pv_env="development") == "done"
    assert seen == [{"hr": "hr_target", "legacy": "public"}]
