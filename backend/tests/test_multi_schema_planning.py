"""Schema map, part C2: planning, unbracketed calls, the test harness and ordering across schemas.

The whole pipeline over the LEGACY / HR / FINANCE scenario is test_multi_schema_pipeline.py; these
tests pin each piece it relies on.
"""

from __future__ import annotations

import pytest

from app.parsers.oracle_parser import parse_sources_detailed
from app.schema.active import schema_map_in_use
from app.schema.ddl import UnsafeTargetSchema, plan_schema

MAP = {"legacy": "public", "hr": "hr_target"}

DDL = """
CREATE TABLE hr.departments (dept_id NUMBER(4) PRIMARY KEY, dept_name VARCHAR2(40) NOT NULL);
CREATE TABLE hr.employees (emp_id NUMBER(6) PRIMARY KEY, dept_id NUMBER(4) REFERENCES hr.departments,
                           salary NUMBER(10,2));
CREATE SEQUENCE hr.emp_seq START WITH 1000;
CREATE TABLE finance.ledger (entry_id NUMBER(8) PRIMARY KEY, amount NUMBER(12,2));
CREATE TABLE employees (emp_id NUMBER(6) PRIMARY KEY, hr_emp_id NUMBER(6) REFERENCES hr.employees (emp_id));
CREATE TABLE costs (id NUMBER PRIMARY KEY, entry_id NUMBER(8) REFERENCES finance.ledger);
CREATE SEQUENCE payroll_seq;
"""
TABLES = ["table:hr.departments", "table:hr.employees", "table:finance.ledger", "table:legacy.employees",
          "table:legacy.costs"]
SEQUENCES = ["sequence:hr.emp_seq", "sequence:legacy.payroll_seq"]


def plan(**kwargs):
    return plan_schema([DDL], expected_tables=TABLES, expected_sequences=SEQUENCES, **kwargs)


# ------------------------------------------------------------------ M3a planning

def test_every_object_is_planned_in_its_mapped_schema():
    got = plan(schema_map=MAP)
    assert {t.object_id: (t.target_schema, t.target_name) for t in got.tables} == {
        "table:hr.departments": ("hr_target", "departments"), "table:hr.employees": ("hr_target", "employees"),
        "table:legacy.employees": ("public", "employees")}
    assert {s.object_id: s.target_schema for s in got.sequences} == {"sequence:hr.emp_seq": "hr_target",
                                                                     "sequence:legacy.payroll_seq": "public"}
    assert "CREATE TABLE hr_target.employees (" in "\n".join(got.statements)
    assert "CREATE SEQUENCE hr_target.emp_seq START WITH 1000" in "\n".join(got.statements)
    assert got.target_schemas == ["hr_target", "public"]


def test_foreign_keys_cross_schemas_when_both_sides_are_planned():
    got = plan(schema_map=MAP)
    assert ("table:legacy.employees", "table:hr.employees") in got.references
    assert ("table:hr.employees", "table:hr.departments") in got.references
    statements = "\n".join(got.statements)
    assert ("ALTER TABLE public.employees ADD CONSTRAINT employees_hr_emp_id_fkey FOREIGN KEY (hr_emp_id) "
            "REFERENCES hr_target.employees (emp_id) NOT VALID") in statements
    assert "REFERENCES hr_target.departments (dept_id)" in statements          # no columns: the primary key


def test_an_unmapped_schema_is_refused_with_whatever_refers_to_it():
    got = plan(schema_map=MAP)
    assert got.refused["table:finance.ledger"].startswith("Oracle schema finance is not in the project's schema map")
    assert "finance.ledger, in Oracle schema finance" in got.refused["table:legacy.costs"]
    assert not any("finance" in s for s in got.statements)


def test_a_refused_referenced_table_takes_its_referrers_along_across_schemas():
    got = plan(schema_map={"legacy": "public", "hr": "hr_target"}, target_schema=None)
    assert "table:legacy.employees" in {t.object_id for t in got.tables}
    without_hr = plan(schema_map={"legacy": "public"})
    assert "table:legacy.employees" in without_hr.refused and "table:hr.employees" in without_hr.refused


def test_the_map_in_force_is_the_default_and_target_schema_moves_only_the_upload_schema():
    with schema_map_in_use(MAP):
        assert {t.target_schema for t in plan().tables} == {"hr_target", "public"}
    moved = plan(schema_map=MAP, target_schema="pv_target")
    assert {t.object_id: t.target_schema for t in moved.tables}["table:legacy.employees"] == "pv_target"
    assert {t.object_id: t.target_schema for t in moved.tables}["table:hr.employees"] == "hr_target"


def test_two_oracle_schemas_never_share_a_target():
    with pytest.raises(UnsafeTargetSchema, match="two Oracle schemas would share it"):
        plan(schema_map=MAP, target_schema="hr_target")


def test_the_plan_is_deterministic():
    assert plan(schema_map=MAP) == plan(schema_map=MAP)


# ------------------------------------------------------------------ calls without brackets

CODE = {"t.sql": "CREATE TABLE t (id NUMBER PRIMARY KEY, bonus NUMBER);\n", "a.sql": """
CREATE OR REPLACE FUNCTION fin_total RETURN NUMBER AS BEGIN RETURN 1; END;
/
CREATE OR REPLACE FUNCTION hr_total RETURN NUMBER AS BEGIN RETURN 2; END;
/
CREATE OR REPLACE FUNCTION bonus RETURN NUMBER AS BEGIN RETURN 3; END;
/
CREATE OR REPLACE FUNCTION with_arg(p NUMBER) RETURN NUMBER AS BEGIN RETURN p; END;
/
CREATE OR REPLACE FUNCTION both_totals RETURN NUMBER AS v NUMBER; BEGIN v := hr_total * 2; RETURN fin_total + hr_total; END;
/
CREATE OR REPLACE FUNCTION shadowed RETURN NUMBER AS fin_total NUMBER := 5; BEGIN RETURN fin_total + 1; END;
/
CREATE OR REPLACE FUNCTION loop_index RETURN NUMBER AS s NUMBER := 0; BEGIN
  FOR hr_total IN 1..3 LOOP s := s + hr_total; END LOOP; RETURN s; END;
/
CREATE OR REPLACE FUNCTION uses_column RETURN NUMBER AS v NUMBER; BEGIN SELECT SUM(bonus) INTO v FROM t; RETURN v; END;
/
CREATE OR REPLACE FUNCTION in_sql RETURN NUMBER AS v NUMBER; BEGIN
  SELECT COUNT(*) + fin_total INTO v FROM t WHERE id > hr_total; RETURN v; END;
/
CREATE OR REPLACE FUNCTION aliased RETURN NUMBER AS v NUMBER; BEGIN
  SELECT x INTO v FROM (SELECT COUNT(*) AS fin_total, 1 AS x FROM t) ORDER BY fin_total; RETURN v; END;
/
"""}


@pytest.fixture(scope="module")
def code():
    from app.migration.plsql_translator import build_contexts

    parsed = parse_sources_detailed(CODE)
    return {o.name: o for o in parsed.objects}, build_contexts(parsed.objects)


def _translated(code, name: str) -> str:
    from app.migration.plsql_translator import translate_plsql

    objects, contexts = code
    obj = objects[name]
    result = translate_plsql(obj.source_code, kind="function", name=name, context=contexts[obj.object_id])
    assert result.unsupported == [], result.unsupported
    return result.code


def test_unbracketed_calls_are_dependencies(code):
    objects, _ = code
    assert objects["both_totals"].depends_on == ["function:legacy.fin_total", "function:legacy.hr_total"]
    assert objects["in_sql"].depends_on == ["function:legacy.fin_total", "function:legacy.hr_total", "table:legacy.t"]


def test_names_that_hide_a_function_are_not_dependencies(code):
    objects, _ = code
    assert objects["shadowed"].depends_on == []                 # a variable of the same name
    assert objects["loop_index"].depends_on == []               # a loop index of the same name
    assert objects["uses_column"].depends_on == ["table:legacy.t"]     # bonus is a column (it wins in SQL)


def test_unbracketed_calls_are_written_as_calls(code):
    assert "v := HR_TOTAL() * 2;" in _translated(code, "both_totals")
    assert "RETURN FIN_TOTAL() + HR_TOTAL();" in _translated(code, "both_totals")
    assert "COUNT(*) + FIN_TOTAL()" in _translated(code, "in_sql") and "id > HR_TOTAL()" in _translated(code, "in_sql")


def test_shadowing_names_columns_and_aliases_are_left_as_written(code):
    assert "RETURN fin_total + 1;" in _translated(code, "shadowed")
    assert "s := s + hr_total;" in _translated(code, "loop_index")
    assert "SUM(bonus)" in _translated(code, "uses_column")
    assert "ORDER BY fin_total" in _translated(code, "aliased") and "FIN_TOTAL()" not in _translated(code, "aliased")


def test_functions_with_parameters_are_never_called_bare(code):
    _, contexts = code
    assert "with_arg" not in next(iter(contexts.values())).bare_functions


# ------------------------------------------------------------------ the test harness: tables by key

def test_table_keys_and_their_names_on_each_engine():
    from app.validation.table_names import (
        key_of_object, key_of_reference, oracle_table, postgres_place, postgres_text,
    )

    assert key_of_object("table:legacy.employees") == "employees"
    assert key_of_object("table:hr.employees") == "hr.employees"
    assert key_of_reference("legacy.employees") == "employees" and key_of_reference("HR.EMPLOYEES") == "hr.employees"
    assert oracle_table("hr.employees") == "HR.EMPLOYEES" and oracle_table("employees") == "EMPLOYEES"
    with schema_map_in_use(MAP):
        assert postgres_place("hr.employees") == ("hr_target", "employees")
        assert postgres_text("employees") == "employees"
        with pytest.raises(LookupError, match="finance is not in the project's schema map"):
            postgres_place("finance.ledger")
    with pytest.raises(ValueError, match="Unsafe table name"):
        oracle_table("hr.employees; DROP TABLE x")


def test_generation_and_fixtures_keep_same_named_tables_apart():
    from app.validation.fixtures import allowed_columns
    from app.validation.generic import columns_of

    objects = parse_sources_detailed({"d.sql": DDL}).objects
    columns = columns_of(objects)
    assert set(columns["hr.employees"]) == {"emp_id", "dept_id", "salary"}
    assert set(columns["employees"]) == {"emp_id", "hr_emp_id"}
    allowed = allowed_columns(objects)
    assert "hr.employees" in allowed and allowed["employees"] == {"emp_id", "hr_emp_id"}


def test_the_watched_tables_are_by_key_and_only_where_the_map_puts_them():
    from app.orchestration.stages import _tables

    objects = parse_sources_detailed({"d.sql": DDL}).objects
    with schema_map_in_use(MAP):
        # costs references finance.ledger, which the map leaves out: the plan refuses it, so it is not watched
        assert _tables(objects) == ["employees", "hr.departments", "hr.employees"]


def test_key_columns_follow_the_schema_a_routine_reads():
    from app.validation.generic import columns_of, key_columns

    parsed = parse_sources_detailed({"d.sql": DDL, "f.sql": (
        "CREATE OR REPLACE FUNCTION pay(p_emp IN NUMBER) RETURN NUMBER AS v NUMBER; BEGIN\n"
        "  SELECT salary INTO v FROM hr.employees WHERE emp_id = p_emp; RETURN v; END;\n/\n")})
    fn = next(o for o in parsed.objects if o.name == "pay")
    assert key_columns(fn, columns_of(parsed.objects)) == {"p_emp": ("hr.employees", "emp_id")}


# ------------------------------------------------------------------ ordering and links

def test_a_trigger_is_ordered_after_its_own_schemas_writer_only():
    from app.contracts import TestCase
    from app.orchestration.run_order import in_test_order

    parsed = parse_sources_detailed({"d.sql": DDL, "c.sql": """
CREATE OR REPLACE TRIGGER emp_trg AFTER UPDATE ON employees FOR EACH ROW BEGIN NULL; END;
/
CREATE OR REPLACE PROCEDURE touch_hr AS BEGIN UPDATE hr.employees SET salary = salary; END;
/
CREATE OR REPLACE PROCEDURE touch_local AS BEGIN UPDATE legacy.employees SET hr_emp_id = hr_emp_id; END;
/
"""})
    with_tests = {"trigger:legacy.emp_trg", "procedure:legacy.touch_hr", "procedure:legacy.touch_local"}
    order = [o.object_id for o in in_test_order(parsed.objects, lambda i: [TestCase(
        test_id=i, object_id=i, description="x")] if i in with_tests else [])]
    assert order.index("trigger:legacy.emp_trg") < order.index("procedure:legacy.touch_local")


def test_read_and_write_links_are_labelled_by_schema_and_name():
    from app.parsers.dependency_analyzer import analyze_dependencies

    parsed = parse_sources_detailed({"d.sql": DDL, "c.sql": (
        "CREATE OR REPLACE PROCEDURE copy_up AS BEGIN\n"
        "  INSERT INTO hr.employees (emp_id) SELECT emp_id FROM employees; END;\n/\n")})
    links = {(link.target, link.kind) for link in analyze_dependencies(parsed.objects).links
             if link.source == "procedure:legacy.copy_up"}
    assert links == {("table:hr.employees", "writes"), ("table:legacy.employees", "reads")}
