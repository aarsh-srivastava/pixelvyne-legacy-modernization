"""The structure check that does not rely on the DDL reader: Oracle's dictionary against PostgreSQL's.

fixtures/oracle_dictionary_sample.json is what a real Oracle answered for the sample schema, so the reader
is tested on real rows without an Oracle. The PostgreSQL side is a real database, built from the plan of
schema/ddl.py. Each other test changes one thing on one side and must see that difference.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from pathlib import Path

import pytest

from app.contracts import SourceFile
from app.orchestration.pipeline import analyse
from app.schema.active import schema_map_in_use
from app.schema.ddl import plan_schema
from app.schema.oracle_catalog import CatalogColumn, CatalogConstraint, CatalogTable, read_oracle_catalog
from app.schema.structure_check import (
    byte_lengths, expected_type, inventory_differences, sequence_differences, table_differences, unsupported,
)
from tests.target_pg import _admin_connect

ROOT = Path(__file__).resolve().parents[2]
RECORDED = json.loads((Path(__file__).parent / "fixtures" / "oracle_dictionary_sample.json").read_text())["rows"]
SOURCES = [SourceFile.of(p.name, p.read_text(encoding="utf-8"))
           for p in sorted((ROOT / "samples" / "oracle").glob("*.sql"))]
#: A word that only that query holds -> the recorded rows of it.
QUERIES = {"nls_database_parameters": "owner", "user_tab_cols": "columns", "all_cons_columns": "key_columns",
           "search_condition_vc": "constraints", "user_indexes": "unique_indexes", "user_tables": "tables",
           "user_sequences": "sequences", "user_objects": "objects", "user_triggers": "triggers",
           "user_policies": "policies"}


class RecordedCursor:
    def __init__(self, **changed):
        self.rows = {**RECORDED, **changed}

    def execute(self, query):
        assert query.strip().startswith("SELECT")
        [name] = [name for word, name in QUERIES.items() if word in query]
        self.found = [tuple(row) for row in self.rows[name]]

    def fetchall(self):
        return self.found


CATALOG = read_oracle_catalog(RecordedCursor())
PLACES = {name: ("public", name.lower()) for name in CATALOG.tables}


@pytest.fixture(scope="module")
def sample_db():
    try:
        server = _admin_connect()
    except Exception as exc:  # noqa: BLE001 - as target_pg.scratch_db
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    with schema_map_in_use({"legacy": "public"}):
        found = [o.object_id for o in analyse(SOURCES).objects]
        plan = plan_schema([s.text for s in SOURCES],
                           expected_tables=[i for i in found if i.startswith("table:")],
                           expected_sequences=[i for i in found if i.startswith("sequence:")])
    name = f"pv_structure_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with _admin_connect(name) as conn:
            for statement in plan.statements:
                conn.execute(statement)
        yield name
    finally:
        server.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        server.close()


@pytest.fixture
def pg(sample_db):
    """The sample's tables; whatever a test changes is rolled back."""
    with _admin_connect(sample_db) as conn:
        conn.autocommit = False
        yield conn
        conn.rollback()


def _differences(pg, table="EMPLOYEES", **changed):
    return table_differences(pg, dataclasses.replace(CATALOG.tables[table], **changed), CATALOG.owner, PLACES)


def _with(table, constraint):
    return {"constraints": (*CATALOG.tables[table].constraints, constraint)}


# ------------------------------------------------------------------ the sample itself

def test_db_the_planned_sample_has_the_structure_oracle_has(pg):
    assert set(CATALOG.tables) == {"DEPARTMENTS", "EMPLOYEES", "PAYROLL_RUNS", "SALARY_AUDIT"}   # no marker table
    assert {name: _differences(pg, name) for name in CATALOG.tables} == dict.fromkeys(CATALOG.tables, [])
    assert set(CATALOG.sequences) == {"PAYROLL_RUN_SEQ", "SALARY_AUDIT_SEQ"}
    for name in CATALOG.sequences:
        assert sequence_differences(pg, CATALOG, name, ("public", name.lower())) == []


def test_the_upload_and_oracle_hold_the_same_objects():
    with schema_map_in_use({"legacy": "public"}):
        found = [o.object_id for o in analyse(SOURCES).objects]
    assert inventory_differences(CATALOG, found) == [] and CATALOG.invalid == ()
    assert inventory_differences(CATALOG, [i for i in found if i != "view:legacy.org_chart"]) == [
        "Oracle has view ORG_CHART, which is not in the upload"]
    assert inventory_differences(CATALOG, [*found, "table:legacy.bonus"]) == [
        "the upload has table bonus, which Oracle does not have"]


def test_an_unknown_kind_and_an_invalid_object_are_named():
    catalog = read_oracle_catalog(RecordedCursor(objects=[["TYPE", "MONEY_T", "VALID"], ["FUNCTION", "F", "INVALID"]]))
    assert inventory_differences(catalog, ["function:legacy.f"]) == [
        "Oracle has type MONEY_T, which is not in the upload", "FUNCTION F is not valid in Oracle"]


@pytest.mark.parametrize("changed, expected", [
    ({"objects": [r for r in RECORDED["objects"] if r[0] != "PACKAGE BODY"]},
     "package payroll_pkg has no body in Oracle, but the upload has one"),
    ({"objects": [*RECORDED["objects"], ["TABLE", "OBJ", "VALID"]]}, "table obj is of a kind that Oracle's list of tables leaves out"),
    ({"triggers": [["EMP_SALARY_AUDIT_TRG", "DISABLED"]]}, "trigger emp_salary_audit_trg is disabled in Oracle"),
    ({"policies": [["HIDE", "EMPLOYEES"]]}, "row policy HIDE on EMPLOYEES: it can hide rows"),
])
def test_what_hides_behind_an_equal_list_of_names_is_named(changed, expected):
    with schema_map_in_use({"legacy": "public"}):
        found = [o.object_id for o in analyse(SOURCES).objects]
    differences = inventory_differences(read_oracle_catalog(RecordedCursor(**changed)), found)
    assert any(expected in line for line in differences), differences


@pytest.mark.parametrize("oracle_default, data_type, target_default, same", [
    ("-5", "NUMBER", "-5", True), ("-5.5", "NUMBER", "-5.5", True), ("1.55", "NUMBER", "1.55", True),
    ("1.55", "NUMBER", "1.55::numeric(3,1)", False), ("-5", "NUMBER", "5", False), ("'abc'", "VARCHAR2", "'abc'", True),
    ("'abc'", "VARCHAR2", "'abc'::varchar(2)", False), ("5.0", "VARCHAR2", "5.0", False), ("'5'", "NUMBER", "5", False),
    ("NULL", "VARCHAR2", "NULL", True), ("'01-JAN-26'", "DATE", "'2026-01-01'", False),
])
def test_db_a_default_is_the_same_only_when_it_gives_the_same_value(pg, oracle_default, data_type, target_default, same):
    column = {"NUMBER": CatalogColumn("C", "NUMBER", 5, 2), "DATE": CatalogColumn("C", "DATE"),
              "VARCHAR2": CatalogColumn("C", "VARCHAR2", char_length=20, char_used="C")}[data_type]
    table = CatalogTable("T", columns=(dataclasses.replace(column, default=oracle_default),))
    pg.execute(f"CREATE TABLE t (c {expected_type(column)} DEFAULT {target_default})")
    assert (table_differences(pg, table, "LEGACY", {"T": ("public", "t")}) == []) is same


def test_db_set_null_on_some_columns_only_is_a_difference(pg):
    key = CatalogConstraint("K", "R", ("A", "B"), ref_owner="LEGACY", ref_table="P", ref_columns=("A", "B"), delete_rule="SET NULL")
    table = CatalogTable("T", (CatalogColumn("A", "NUMBER"), CatalogColumn("B", "NUMBER")), (key,))
    places = {"T": ("public", "t"), "P": ("public", "p")}
    pg.execute("CREATE TABLE p (a numeric, b numeric, PRIMARY KEY (a, b)); CREATE TABLE t (a numeric, b numeric, "
               "CONSTRAINT k FOREIGN KEY (a, b) REFERENCES p ON DELETE SET NULL)")
    assert table_differences(pg, table, "LEGACY", places) == []
    pg.execute("ALTER TABLE t DROP CONSTRAINT k; ALTER TABLE t ADD CONSTRAINT k FOREIGN KEY (a, b) REFERENCES p "
               "ON DELETE SET NULL (b)")
    assert "constraint k is not validated" in table_differences(pg, table, "LEGACY", places)[0]


def test_lengths_in_bytes_are_named():
    assert byte_lengths(CATALOG.tables["EMPLOYEES"]) == ["full_name", "email", "perf_rating", "status"]


# ------------------------------------------------------------------ PostgreSQL differs

@pytest.mark.parametrize("change, expected", [
    ("ALTER TABLE employees DROP CONSTRAINT employees_pkey CASCADE", "Oracle's primary key (emp_id) is missing"),
    ("ALTER TABLE employees DROP CONSTRAINT employees_dept_id_fkey",
     "Oracle's foreign key (dept_id) to public.departments (dept_id) on delete NO ACTION is missing"),
    ("ALTER TABLE employees DROP COLUMN email", "the columns are ("),
    ("ALTER TABLE employees ADD COLUMN extra int", "the columns are ("),
    ("ALTER TABLE employees ALTER COLUMN hire_date DROP NOT NULL", "hire_date allows NULL, but Oracle refuses it"),
    ("ALTER TABLE employees ALTER COLUMN email SET NOT NULL", "email refuses NULL, but Oracle allows it"),
    ("ALTER TABLE employees ALTER COLUMN base_salary TYPE numeric",
     "base_salary is numeric, but Oracle's NUMBER(10,2) needs numeric(10,2)"),
    ("ALTER TABLE employees ALTER COLUMN hire_date TYPE date", "hire_date is date"),
    ("ALTER TABLE employees ALTER COLUMN status DROP DEFAULT", "status has default none"),
    ("ALTER TABLE employees ALTER COLUMN email SET DEFAULT ''", "email has default ''"),
    ('ALTER TABLE employees ALTER COLUMN email TYPE varchar(100) COLLATE "C"', "email has its own collation"),
    ("ALTER TABLE employees ADD UNIQUE (email)", "PostgreSQL has a unique key (email)"),
    ("CREATE UNIQUE INDEX u ON employees (email)", "PostgreSQL has a unique index u"),
    ("ALTER TABLE employees ADD CONSTRAINT c CHECK (base_salary > 0)", "PostgreSQL has a constraint c"),
    ("ALTER TABLE employees ALTER CONSTRAINT employees_dept_id_fkey DEFERRABLE",
     "constraint employees_dept_id_fkey is not validated, is deferrable"),
    ("ALTER TABLE employees DROP CONSTRAINT employees_dept_id_fkey; ALTER TABLE employees ADD FOREIGN KEY (dept_id) "
     "REFERENCES departments ON DELETE CASCADE", "Oracle's foreign key (dept_id)"),
    ("ALTER TABLE employees DROP CONSTRAINT employees_dept_id_fkey; ALTER TABLE employees ADD CONSTRAINT v "
     "FOREIGN KEY (dept_id) REFERENCES departments NOT VALID", "constraint v is not validated"),
    ("ALTER TABLE employees ENABLE ROW LEVEL SECURITY", "is not an ordinary table"),
    ("CREATE TABLE child () INHERITS (employees)", "is not an ordinary table"),
    ("ALTER TABLE employees ALTER COLUMN status SET DEFAULT 'ACTIVE'::varchar(2)", "status has default 'ACTIVE'::character varying(2)"),
    ("ALTER TABLE employees DISABLE TRIGGER ALL", "constraint employees_dept_id_fkey is not validated"),
    ("ALTER TABLE departments DISABLE TRIGGER ALL", "constraint employees_dept_id_fkey is not validated"),
    ("UPDATE pg_index SET indisvalid = false WHERE indexrelid = 'employees_pkey'::regclass",
     "constraint employees_pkey is not validated"),
    ("CREATE RULE r AS ON DELETE TO employees DO INSTEAD NOTHING", "is not an ordinary table"),
    ("ALTER TABLE employees RENAME TO staff", "public.employees does not exist in PostgreSQL"),
])
def test_db_a_change_in_postgresql_is_a_difference(pg, change, expected):
    pg.execute(change)
    found = _differences(pg)
    assert any(line.startswith(expected) or expected in line for line in found), found


@pytest.mark.parametrize("change, expected", [
    ("SELECT nextval('salary_audit_seq')", "the next number is 2, but Oracle's is 1"),
    ("ALTER SEQUENCE salary_audit_seq INCREMENT BY 2", "INCREMENT BY is 2, but Oracle's is 1"),
    ("ALTER SEQUENCE salary_audit_seq CYCLE", "CYCLE is True, but Oracle's is False"),
    ("ALTER SEQUENCE salary_audit_seq AS integer", "it is not a bigint sequence"),
    ("DROP SEQUENCE salary_audit_seq", "public.salary_audit_seq does not exist in PostgreSQL"),
])
def test_db_a_changed_sequence_is_a_difference(pg, change, expected):
    pg.execute(change)
    assert expected in sequence_differences(pg, CATALOG, "SALARY_AUDIT_SEQ", ("public", "salary_audit_seq"))


# ------------------------------------------------------------------ Oracle has more than the DDL showed

@pytest.mark.parametrize("constraint, expected", [
    (CatalogConstraint("K", "U", ("EMAIL",)), "Oracle's unique key (email) is missing"),
    (CatalogConstraint("K", "U", ("EMAIL", "EMP_ID")), "unique key (email, emp_id) has a column that allows NULL"),
    (CatalogConstraint("K", "C", ("BASE_SALARY",), condition="base_salary > 0"), "no rule for the CHECK constraint K"),
    (CatalogConstraint("K", "C", ("EMAIL",), condition='"EMAIL" IS NOT NULL', unusual=("not validated",)),
     "constraint K is not validated in Oracle"),
    (CatalogConstraint("K", "U", ("EMP_ID",), unusual=("disabled",)), "constraint K is disabled in Oracle"),
    (CatalogConstraint("K", "F", ("EMP_ID",)), "no rule for constraint K of kind F"),
    (CatalogConstraint("K", "R", ("EMP_ID",), ref_owner="LEGACY", ref_table="DEPARTMENTS", delete_rule="NO ACTION"),
     "Oracle does not show the columns of constraint K"),
    (CatalogConstraint("K", "R", ("EMP_ID",), ref_owner="HR", ref_table="DEPARTMENTS", ref_columns=("DEPT_ID",),
                       delete_rule="NO ACTION"), "references HR.DEPARTMENTS, which is not migrated"),
])
def test_db_a_key_that_the_ddl_reader_lost_is_a_difference(pg, constraint, expected):
    found = _differences(pg, **_with("EMPLOYEES", constraint))
    assert any(expected in line for line in found), found


@pytest.mark.parametrize("changed, expected", [
    ({"unique_indexes": ("U1",)}, "no rule for the unique index U1"),
    ({"unusual": ("temporary",)}, "it is a table of kind: temporary"),
    ({"name": "Employees"}, '"Employees" is a quoted, case-sensitive name'),
    ({"columns": ()}, "Oracle lists no columns for it"),
    ({"columns": (CatalogColumn("Id", "DATE"),)}, 'column "Id" has a quoted, case-sensitive name'),
    ({"columns": (CatalogColumn("ID", "DATE", unusual=("virtual",)),)}, "column id is unusual in Oracle: virtual"),
    ({"columns": (CatalogColumn("ID", "DATE", default="SYSDATE"),)}, "column id: no rule for the default SYSDATE"),
])
def test_what_has_no_rule_is_named(changed, expected):
    assert expected in unsupported(dataclasses.replace(CATALOG.tables["EMPLOYEES"], **changed))


@pytest.mark.parametrize("column, expected", [
    (CatalogColumn("C", "NUMBER"), "numeric"), (CatalogColumn("C", "NUMBER", 6, 0), "numeric(6,0)"),
    (CatalogColumn("C", "NUMBER", 10, 2), "numeric(10,2)"), (CatalogColumn("C", "DATE"), "timestamp(0) without time zone"),
    (CatalogColumn("C", "VARCHAR2", char_length=60, char_used="C"), "character varying(60)"),
    # refused for now: INTEGER, NUMBER(5,-2), NUMBER(2,5), and every other type
    (CatalogColumn("C", "NUMBER", None, 0), None), (CatalogColumn("C", "NUMBER", 5, -2), None),
    (CatalogColumn("C", "NUMBER", 2, 5), None), (CatalogColumn("C", "CHAR", char_length=3, char_used="B"), None),
    (CatalogColumn("C", "TIMESTAMP(6)", scale=6), None), (CatalogColumn("C", "FLOAT", 126), None),
    (CatalogColumn("C", "NVARCHAR2", char_length=3, char_used="C"), None), (CatalogColumn("C", "CLOB"), None),
])
def test_only_types_with_an_exact_rule_have_one(column, expected):
    assert expected_type(column) == expected
