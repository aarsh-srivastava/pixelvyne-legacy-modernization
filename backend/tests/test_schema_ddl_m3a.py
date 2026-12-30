"""M3a part 1 (approved 11 Dec): the target schema planned from the uploaded Oracle DDL.

Acceptance criteria tested here (M3 plan): the generated schema for the sample equals
samples/postgres/01_schema.sql, compared through PostgreSQL's catalogue (columns, types, nullability,
defaults, keys, foreign keys, sequences), not as text; it passes the same check a hand-prepared target
passes (PreparedTargetSchema); unsupported DDL is reported per object, nothing silently dropped; the
plan runs in one transaction, so a late failure leaves nothing behind. Plus the decisions: D3 (byte
lengths listed), D6 (reserved names refused), NOVALIDATE (foreign keys stay NOT VALID).
"""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path

import psycopg
import pytest

from app.contracts import SchemaObjectStatus, SourceFile, TargetEnvironment
from app.schema.ddl import UnsafeTargetSchema, check_target_schema, plan_schema
from tests.target_pg import ADMIN_URL

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [p.read_text(encoding="utf-8") for p in sorted((ROOT / "samples" / "oracle").glob("*.sql"))]
TABLES = ["table:legacy.departments", "table:legacy.employees", "table:legacy.payroll_runs",
          "table:legacy.salary_audit"]
SEQUENCES = ["sequence:legacy.payroll_run_seq", "sequence:legacy.salary_audit_seq"]
PLAN = plan_schema(SOURCES, expected_tables=TABLES, expected_sequences=SEQUENCES)


def _plan(ddl: str, tables: list[str], sequences: list[str] = ()):
    return plan_schema([ddl], expected_tables=tables, expected_sequences=list(sequences))


# ---------------------------------------------------------------- the sample's plan

def test_every_expected_object_is_planned_or_refused_never_left_out():
    assert not PLAN.refused
    assert [t.object_id for t in PLAN.tables] == TABLES
    assert [s.object_id for s in PLAN.sequences] == SEQUENCES


def test_the_sample_tables_get_the_hand_written_targets_types():
    employees = next(t for t in PLAN.tables if t.target_name == "employees")
    types = {c.name: (c.pg_type, c.nullable, c.default) for c in employees.columns}
    assert types["emp_id"] == ("numeric(6)", False, None)
    assert types["hire_date"] == ("timestamp(0)", False, None)
    assert types["base_salary"] == ("numeric(10, 2)", False, None)
    assert types["status"] == ("varchar(10)", False, "'ACTIVE'")
    assert employees.primary_key == ["emp_id"]
    assert {(tuple(f.columns), f.ref_table) for f in employees.foreign_keys} == {
        (("dept_id",), "table:legacy.departments"), (("manager_id",), "table:legacy.employees")}
    runs = next(t for t in PLAN.tables if t.target_name == "payroll_runs")
    assert next(c for c in runs.columns if c.name == "run_id").pg_type == "numeric"      # D4


def test_sequences_keep_their_oracle_options():
    assert {s.target_name: (s.start_with, s.increment_by, s.cycle) for s in PLAN.sequences} == {
        "payroll_run_seq": (1000, 1, False), "salary_audit_seq": (1, 1, False)}


def test_statements_create_sequences_then_tables_then_keys_validated():
    kinds = [s.split()[0] + " " + s.split()[1] for s in PLAN.statements]
    assert kinds[:2] == ["CREATE SEQUENCE"] * 2 and kinds[2:6] == ["CREATE TABLE"] * 4
    assert all(k == "ALTER TABLE" for k in kinds[6:])
    fks = [s for s in PLAN.statements if "FOREIGN KEY" in s]
    assert len(fks) == 3 and all(s.endswith("NOT VALID") for s in fks)
    assert len([s for s in PLAN.statements if "VALIDATE CONSTRAINT" in s]) == 3


def test_byte_length_columns_are_listed_d3():
    notes = PLAN.notes["table:legacy.employees"]
    assert any(n.startswith("full_name VARCHAR2(100): Oracle counts bytes") for n in notes)
    assert len(notes) == 4      # full_name, email, perf_rating, status
    plan = _plan("CREATE TABLE t (a VARCHAR2(10 CHAR), b NVARCHAR2(5), c VARCHAR2(10 BYTE));", ["table:legacy.t"])
    assert [n.split(" ")[0] for n in plan.notes["table:legacy.t"]] == ["c"]


# ---------------------------------------------------------------- refusals: reported, never dropped

def test_a_type_without_a_rule_refuses_the_table_with_the_reason():
    plan = _plan("CREATE TABLE docs (id NUMBER PRIMARY KEY, body XMLTYPE);", ["table:legacy.docs"])
    assert not plan.tables and "body: Oracle type XMLTYPE has no type rule" in plan.refused["table:legacy.docs"]
    assert not plan.statements


@pytest.mark.parametrize("ddl, words", [
    ("CREATE TABLE orders (id NUMBER, \"order\" NUMBER);", "column order: the name is reserved"),
    ("CREATE TABLE \"USER\" (id NUMBER);", "table user: the name is reserved"),
    ("CREATE TABLE t (cost$ NUMBER);", "column cost$: not a plain lower-case name"),
])
def test_reserved_or_unusual_names_are_refused_d6(ddl, words):
    table = "table:legacy." + ("user" if '"USER"' in ddl else ("orders" if "orders" in ddl else "t"))
    plan = _plan(ddl, [table])
    assert words in plan.refused[table]


def test_a_quoted_lower_case_name_is_refused_as_case_sensitive_before_the_reserved_word_check():
    # "user" (quoted, lower case) is not USER in Oracle: it is refused as a quoted name (17 Dec review)
    plan = _plan('CREATE TABLE "user" (id NUMBER);', ["table:legacy.user"])
    assert 'declared as "user", a quoted, case-sensitive name' in plan.refused["table:legacy.user"]


def test_a_default_without_a_rule_refuses_and_known_ones_translate():
    plan = _plan("CREATE TABLE t (a VARCHAR2(30) DEFAULT USER, b DATE DEFAULT SYSDATE);", ["table:legacy.t"])
    assert "column a: the default USER has no rule yet" in plan.refused["table:legacy.t"]
    ok = _plan("CREATE TABLE t (b DATE DEFAULT SYSDATE, c NUMBER DEFAULT 0);", ["table:legacy.t"])
    cols = {c.name: c.default for c in ok.tables[0].columns}
    assert cols == {"b": "CAST(DATE_TRUNC('second', STATEMENT_TIMESTAMP()) AS TIMESTAMP(0))", "c": "0"}


def test_a_missing_create_is_reported():
    plan = _plan("CREATE TABLE a (id NUMBER);", ["table:legacy.a", "table:legacy.b"], ["sequence:legacy.s"])
    assert plan.refused == {"table:legacy.b": "no CREATE TABLE for it in the sources",
                            "sequence:legacy.s": "no CREATE SEQUENCE for it in the sources"}


def test_a_reference_to_a_refused_table_refuses_the_chain():
    ddl = ("CREATE TABLE a (id NUMBER PRIMARY KEY, x XMLTYPE);"
           "CREATE TABLE b (id NUMBER PRIMARY KEY, a_id NUMBER REFERENCES a (id));"
           "CREATE TABLE c (id NUMBER PRIMARY KEY, b_id NUMBER REFERENCES b (id));")
    plan = _plan(ddl, ["table:legacy.a", "table:legacy.b", "table:legacy.c"])
    assert set(plan.refused) == {"table:legacy.a", "table:legacy.b", "table:legacy.c"} and not plan.statements


def test_a_reference_to_an_unmapped_oracle_schema_is_refused():
    # The default map has the upload schema only (schema map, part C2: a mapped one is planned).
    plan = _plan("CREATE TABLE t (id NUMBER, h_id NUMBER REFERENCES hr.people (id));", ["table:legacy.t"])
    assert ("references hr.people, in Oracle schema hr, which is not in the project's schema map"
            in plan.refused["table:legacy.t"])


def test_a_reference_without_columns_uses_the_primary_key_as_oracle_does():
    plan = _plan("CREATE TABLE p (pid NUMBER PRIMARY KEY); CREATE TABLE c (id NUMBER, p_id NUMBER REFERENCES p);",
                 ["table:legacy.p", "table:legacy.c"])
    assert plan.tables[1].foreign_keys[0].ref_columns == ["pid"]


def test_novalidate_foreign_keys_stay_not_valid_and_are_noted():
    ddl = ("CREATE TABLE p (id NUMBER PRIMARY KEY);"
           "CREATE TABLE c (id NUMBER, p_id NUMBER, CONSTRAINT c_fk FOREIGN KEY (p_id) REFERENCES p (id) "
           "ENABLE NOVALIDATE);")
    plan = _plan(ddl, ["table:legacy.p", "table:legacy.c"])
    if "table:legacy.c" in plan.refused:      # the reader cannot parse this form: it must say so, never drop it
        pytest.fail(plan.refused["table:legacy.c"])
    assert any("NOT VALID" in s for s in plan.statements)
    assert not any("VALIDATE CONSTRAINT" in s for s in plan.statements)
    assert any("NOVALIDATE" in n for n in plan.notes["table:legacy.c"])


def test_a_check_constraint_is_created_and_one_without_a_rule_refuses_the_table():
    plan = _plan("CREATE TABLE t (id NUMBER, qty NUMBER CHECK (qty > 0));", ["table:legacy.t"])
    assert "CHECK (qty > 0)" in plan.statements[0] and not plan.notes
    plan = _plan("CREATE TABLE t (id NUMBER, qty NUMBER CHECK (MOD(qty, 2) = 0));", ["table:legacy.t"])
    assert "CHECK (MOD(qty, 2) = 0) has no rule" in plan.refused["table:legacy.t"] and not plan.tables


# ---------------------------------------------------------------- against PostgreSQL

@contextlib.contextmanager
def _database():
    from app.orchestration.demo_engine import with_database

    try:
        server = psycopg.connect(with_database(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL not reachable ({type(exc).__name__})")
    name = f"pv_m3a_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name, with_database(ADMIN_URL, name)
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


def _catalogue(url: str) -> dict:
    with psycopg.connect(url) as conn:
        columns = conn.execute(
            "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, "
            "       pg_get_expr(d.adbin, d.adrelid) "
            "  FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "  LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
            " WHERE n.nspname = 'public' AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped "
            " ORDER BY 1, a.attnum").fetchall()
        constraints = conn.execute(
            "SELECT conrelid::regclass::text, contype, pg_get_constraintdef(oid), convalidated FROM pg_constraint "
            " WHERE connamespace = 'public'::regnamespace AND contype <> 'n' ORDER BY 1, 3").fetchall()
        sequences = conn.execute(
            "SELECT sequencename, start_value, increment_by, min_value, max_value, cycle FROM pg_sequences "
            " WHERE schemaname = 'public' ORDER BY 1").fetchall()
    return {"columns": columns, "constraints": constraints, "sequences": sequences}


def _create(url: str, statements: list[str]) -> None:
    with psycopg.connect(url) as conn:      # one transaction: committed only if every statement succeeds
        for statement in statements:
            conn.execute(statement)


def test_db_the_generated_schema_equals_the_hand_written_target_in_the_catalogue():
    with _database() as (_, generated), _database() as (_, written):
        _create(generated, PLAN.statements)
        with psycopg.connect(written, autocommit=True) as conn:
            conn.execute((ROOT / "samples" / "postgres" / "01_schema.sql").read_text(encoding="utf-8"))
        assert _catalogue(generated) == _catalogue(written)


def test_db_the_generated_schema_passes_the_prepared_target_check():
    from app.migration.prepared_target import PreparedTargetSchema
    from app.migration.target_roles import ensure_roles
    from app.orchestration.demo_engine import ROLE_PASSWORDS, with_database

    with _database() as (name, url):
        _create(url, PLAN.statements)
        with psycopg.connect(url) as admin:
            ensure_roles(admin, deployer_password=ROLE_PASSWORDS["pv_deployer"],
                         runner_password=ROLE_PASSWORDS["pv_runner"])
        env = TargetEnvironment(
            oracle_dsn="unused", oracle_user="legacy", oracle_password="unused", database_name=name,
            deployer_url=with_database(ADMIN_URL, name, user="pv_deployer", password=ROLE_PASSWORDS["pv_deployer"]),
            runner_url=with_database(ADMIN_URL, name, user="pv_runner", password=ROLE_PASSWORDS["pv_runner"]))
        sources = [SourceFile.of(p.name, p.read_text(encoding="utf-8"))
                   for p in sorted((ROOT / "samples" / "oracle").glob("*.sql"))]
        result = PreparedTargetSchema().migrate(sources, env, expected_tables=TABLES, expected_sequences=SEQUENCES)
        assert {o.object_id: o.status for o in result.objects} == {
            i: SchemaObjectStatus.PRESENT for i in TABLES + SEQUENCES}, [o.reason for o in result.objects]


def test_db_a_late_failure_leaves_nothing_behind():
    with _database() as (_, url):
        with pytest.raises(psycopg.Error):
            _create(url, [*PLAN.statements, "ALTER TABLE public.employees ADD CHECK (base_salary < 0)",
                          "INSERT INTO public.no_such_table VALUES (1)"])
        with psycopg.connect(url) as conn:
            assert conn.execute("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace"
                                ).fetchone()[0] == 0


def test_a_disabled_constraint_refuses_the_table_with_the_reason():
    plan = _plan("CREATE TABLE t (id NUMBER, CONSTRAINT t_pk PRIMARY KEY (id) DISABLE);", ["table:legacy.t"])
    assert "DISABLE" in plan.refused["table:legacy.t"]


def test_constraint_states_in_strings_or_comments_are_left_alone():
    plan = _plan("CREATE TABLE t (id NUMBER PRIMARY KEY, s VARCHAR2(20) DEFAULT 'ENABLE NOVALIDATE'); "
                 "-- DISABLE in a comment", ["table:legacy.t"])
    assert not plan.refused and plan.tables[0].columns[1].default == "'ENABLE NOVALIDATE'"


# ---------------------------------------------------------------- the target schema name (Validator, 11 Dec)

@pytest.mark.parametrize("name", [
    "public; DROP TABLE x", 'public"', "x.y", "Public", "PUBLIC", "my schema", "", " public", "public\n",
    "1abc", "a" * 64, "t\u00e9st", "select", "user", "pg_catalog", "pg_temp", "pg_toast", "information_schema",
    42, ["public"],          # None now means "the schema map's target" (part C2)
])
def test_an_unsafe_target_schema_is_refused_before_any_statement(name):
    with pytest.raises(UnsafeTargetSchema):
        check_target_schema(name)
    with pytest.raises(UnsafeTargetSchema):
        plan_schema(SOURCES, expected_tables=TABLES, expected_sequences=SEQUENCES, target_schema=name)


def test_the_refusal_is_a_value_error_with_the_reason():
    with pytest.raises(ValueError, match="not a plain lower-case identifier"):
        check_target_schema("public; DROP TABLE x")
    with pytest.raises(ValueError, match="reserved"):
        check_target_schema("select")
    with pytest.raises(ValueError, match="system schema"):
        check_target_schema("pg_catalog")


@pytest.mark.parametrize("name", ["public", "pv_target", "_x", "t1", "a" * 63])
def test_a_safe_target_schema_is_used_in_every_statement(name):
    assert check_target_schema(name) == name
    plan = plan_schema(SOURCES, expected_tables=TABLES, expected_sequences=SEQUENCES, target_schema=name)
    assert not plan.refused
    assert all(f" {name}." in s for s in plan.statements)
    assert {t.target_schema for t in plan.tables} | {s.target_schema for s in plan.sequences} == {name}


def test_db_the_plan_creates_into_a_named_target_schema():
    plan = plan_schema(SOURCES, expected_tables=TABLES, expected_sequences=SEQUENCES, target_schema="pv_target")
    with _database() as (_, url):
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("CREATE SCHEMA pv_target")
        _create(url, plan.statements)
        with psycopg.connect(url) as conn:
            made = conn.execute(
                "SELECT c.relkind, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                " WHERE n.nspname = 'pv_target' AND c.relkind IN ('r', 'S') ORDER BY 1, 2").fetchall()
            public = conn.execute(
                "SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace").fetchone()[0]
    assert made == [("S", "payroll_run_seq"), ("S", "salary_audit_seq"), ("r", "departments"),
                    ("r", "employees"), ("r", "payroll_runs"), ("r", "salary_audit")]
    assert public == 0
