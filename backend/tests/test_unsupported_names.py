"""A quoted name no object id can hold ("My Table") stops the objects that use or reach it, not the upload."""

from __future__ import annotations

import contextlib
import logging

import pytest

from app.contracts import MigrationInputError, MigrationOptions, SourceFile
from app.migration.converter import OracleToPostgresConverter
from app.migration.features import quoted_case_names, quoted_case_referrers
from app.migration.postgres_deployer import DeployResult
from app.orchestration.pipeline import PipelineEngine, analyse
from app.orchestration.stages import ObjectStages
from tests.contract_fakes import FakeSchemaMigrator
from tests.test_pipeline_engine import ENV, FakeStages, one_test
from tests.unsupported_names_model import upload

BASE = """CREATE TABLE emp (emp_id NUMBER(6) PRIMARY KEY, ename VARCHAR2(40));
CREATE TABLE dept (dept_id NUMBER(6) PRIMARY KEY);
"""


def proc(name: str, body: str, decls: str = "") -> str:
    return f"CREATE OR REPLACE PROCEDURE {name}(p_id IN NUMBER) IS\n  {decls}\nBEGIN\n  {body}\nEND {name};\n/\n"


OTHER = proc("other", "DELETE FROM dept WHERE dept_id = p_id;")
USER = proc("a", 'DELETE FROM "My Table" WHERE x = p_id;')


def analysed(code: str):
    return analyse([SourceFile.of("01.sql", BASE), SourceFile.of("02.sql", code)])


def stopped(found) -> set[str]:
    """The names of the objects that can never pass: review, or a table the target check does not accept."""
    quoted = quoted_case_names(found.objects)
    tables = {*quoted, *quoted_case_referrers(found.objects, quoted)}
    return {o.object_id.split(".", 1)[1] for o in found.objects if o.type.value != "package" and (
        o.object_id in tables if o.type.value in ("table", "sequence") else
        found.routes[o.object_id].value == "review" or not found.readiness.entry(o.object_id).can_proceed)}


def names(code: str) -> set[str]:
    """What an upload with ``code`` stops; a stand-in counts as "*"."""
    return {"*" if n.startswith("unsupported_name_") else n for n in stopped(analysed(code + OTHER))}


@pytest.mark.parametrize("statement, decls", [
    ('DELETE FROM "My Table";', ""), ('DELETE "My Table";', ""), ('UPDATE legacy."My Table" SET x = 1;', ""),
    ('INSERT ALL INTO "My Table" (x) VALUES (1) SELECT 1 FROM dual;', ""), ('LOCK TABLE "My Table" IN SHARE MODE;', ""),
    ('SELECT 1 INTO v FROM emp, "My Table";', "v NUMBER;"), ('SELECT 1 INTO v FROM/*c*/"My Table";', "v NUMBER;"),
    ("NULL;", 'r "My Table"%ROWTYPE;'), ("NULL;", 'r "My Table".x%TYPE;'), ('v := "My Seq".NEXTVAL;', "v NUMBER;"),
    ("NULL;", 'CURSOR c IS SELECT * FROM "MY TABLE";'), ('DELETE FROM hr . "My Table";', ""),
    ('DELETE FROM sys."My Table";', ""), ('DELETE FROM "My Schema".emp;', ""), ('DELETE FROM "a-b";', ""),
])
def test_only_the_object_that_names_it_and_its_callers_stop(statement, decls):
    code = proc("a", statement, decls) + proc("b", "a(p_id);") + proc("c", "b(p_id);")
    assert names(code) == {"a", "b", "c"}


def test_an_alias_or_a_column_is_not_a_table():
    assert names('CREATE VIEW v AS SELECT emp_id "Total pay" FROM emp;\n') == set()
    assert names('CREATE TABLE t ("My Col" NUMBER);\n' + USER + proc("b", 'UPDATE t SET "My Col" = 1;')) == {"a"}


def test_the_reason_names_the_object_file_line_and_name():
    found = analysed(USER + proc("b", "a(p_id);"))
    direct, indirect = ([f for f in found.readiness.findings_for(f"procedure:legacy.{n}") if f.detail.startswith("QUOTED_NAME")]
                        for n in "ab")
    assert (direct[0].source_file, direct[0].line) == ("02.sql", 4)
    for finding in (*direct, *indirect):
        assert '"My Table"' in finding.detail and "procedure:legacy.a (02.sql, line 4 of its text)" in finding.detail
        assert "unsupported_name_" not in finding.detail
    long_name = '"' + "x y" * 100 + '"'
    assert all(len(f.detail) < 700 for f in analysed(proc("a", f"DELETE FROM {long_name};")).readiness.findings)


PACKAGE = """CREATE OR REPLACE PACKAGE pk AS
  {spec}
  PROCEDURE m1;
  PROCEDURE m2;
END pk;
/
CREATE OR REPLACE PACKAGE BODY pk AS
  {body}
  PROCEDURE m1 IS
  BEGIN
    {m1}
  {end}
  PROCEDURE m2 IS
  BEGIN
    DELETE FROM dept;
  END m2;
{init}END pk;
/
"""


def package(**parts: str) -> str:
    return PACKAGE.format(**{**dict(spec="", body="", m1="NULL;", end="END m1;", init=""), **parts})


def test_a_name_inside_a_member_stops_that_member():
    code = package(m1='DELETE FROM "My Table";') + proc("x", "pk.m1;") + proc("y", "pk.m2;")
    assert names(code) == {"pk.m1", "x"}


@pytest.mark.parametrize("parts", [
    {"spec": 'r "My Table"%ROWTYPE;'}, {"spec": 'CURSOR c IS SELECT * FROM "My Table";'},
    {"body": 'r "My Table"%ROWTYPE;'}, {"body": 'CURSOR c RETURN emp%ROWTYPE IS SELECT * FROM "My Table";'},
    {"init": 'BEGIN\n  DELETE FROM "My Table";\n'}, {"init": "BEGIN\n  a(1);\n"},
    {"spec": 'PROCEDURE m3(x "My Table"%ROWTYPE);'},
])
def test_a_name_in_the_package_s_own_code_stops_every_member(parts):
    code = USER + package(**parts) + proc("x", "pk.m2;")
    assert names(code) == {"a", "pk.m1", "pk.m2", "x"}


def test_a_member_whose_end_is_not_certain_stops_the_package():
    # the parser reads m1 up to the END m1 of a later local procedure
    code = package(end="END;\n  g \"My Table\"%ROWTYPE;\n  PROCEDURE m0 IS\n    PROCEDURE m1 IS BEGIN NULL; END m1;\n"
                       "  BEGIN\n    NULL;\n  END m0;").replace("PROCEDURE m1 IS BEGIN NULL; END m1;",
                                                               "PROCEDURE q IS BEGIN NULL;\n  END m1;")
    assert {"pk.m1", "pk.m2"} <= names(code)


DEFINED = 'CREATE TABLE "My Table" (id NUMBER);\n'
READ = proc("rd", "SELECT 1 INTO v FROM emp;", "v NUMBER;")
WRITE = proc("wr", "DELETE emp;")


@pytest.mark.parametrize("code, reached", [
    (DEFINED + 'CREATE VIEW v AS SELECT id FROM "My Table";\n' + proc("a", "SELECT id INTO n FROM v;", "n NUMBER;"),
     {"*", "v", "a"}),
    ('CREATE VIEW "My View" AS SELECT emp_id FROM emp;\nCREATE VIEW vv AS SELECT * FROM "My View";\n' + READ + WRITE,
     {"*", "vv"}),
    # a trigger on it; a trigger that uses it stops who changes its table, also through views
    (DEFINED + 'CREATE TRIGGER t AFTER INSERT ON "My Table" BEGIN NULL; END;\n/\n' + WRITE, {"*", "t"}),
    ('CREATE TRIGGER t AFTER DELETE ON emp BEGIN DELETE "My Table"; END;\n/\n' + READ + WRITE, {"t", "wr"}),
    ('CREATE TRIGGER t AFTER DELETE ON emp BEGIN DELETE "My Table"; END;\n/\nCREATE VIEW v AS SELECT * FROM emp;\n'
     "CREATE VIEW w AS SELECT * FROM v;\n" + READ + proc("wv", "UPDATE w SET ename = 'x';"), {"t", "wv"}),
    # compound: the parser does not know its table
    ('CREATE TRIGGER t FOR DELETE ON emp COMPOUND TRIGGER\n  BEFORE STATEMENT IS BEGIN DELETE "My Table"; END BEFORE STATEMENT;\n'
     "END t;\n/\n" + READ + WRITE, {"t", "wr"}),
    # foreign keys: the child is stopped; so is who changes the parent of a stopped table
    ('CREATE TABLE ch (id NUMBER REFERENCES "My Table");\n' + proc("a", "DELETE ch;") + WRITE, {"ch", "a"}),
    ('CREATE TABLE ch (id NUMBER, FOREIGN KEY (id) REFERENCES"My Table" ON DELETE CASCADE);\n' + WRITE, {"ch"}),
    ('CREATE TABLE "My Table" (id NUMBER REFERENCES emp ON DELETE CASCADE);\n' + READ + WRITE, {"*", "wr"}),
    ('ALTER TABLE emp ADD CONSTRAINT f FOREIGN KEY (emp_id) REFERENCES "My Table";\n' + READ, {"emp", "rd"}),
    # a cascade that reaches a trigger
    ('CREATE TABLE ch (id NUMBER REFERENCES emp ON DELETE CASCADE);\n'
     'CREATE TRIGGER t AFTER DELETE ON ch BEGIN DELETE "My Table"; END;\n/\n' + READ + WRITE, {"t", "wr"}),
    ('CREATE TABLE ch (id NUMBER);\nALTER TABLE ch ADD FOREIGN KEY (id) REFERENCES emp ON DELETE SET NULL;\n'
     'CREATE TRIGGER t AFTER UPDATE ON ch BEGIN DELETE "My Table"; END;\n/\n' + READ + WRITE, {"t", "wr"}),
    ('CREATE TABLE ch (id NUMBER REFERENCES emp);\nCREATE TRIGGER t AFTER DELETE ON ch BEGIN DELETE "My Table"; END;\n/\n'
     + READ + WRITE, {"t"}),
    # synonyms
    ('CREATE SYNONYM s FOR "My Table";\n' + proc("a", "LOCK TABLE s IN SHARE MODE;") + WRITE, {"a"}),
    ('CREATE PUBLIC SYNONYM s2 FOR s;\nCREATE SYNONYM s FOR "My Table";\n' + proc("a", "NULL;", "r s2%ROWTYPE;"), {"a"}),
    ('CREATE TRIGGER t AFTER DELETE ON emp BEGIN DELETE "My Table"; END;\n/\nCREATE SYNONYM s FOR emp;\n'
     + proc("a", "DELETE s;"), {"t", "a"}),
    # SQL given as text, and a caller that passes it
    (USER + proc("ex", "EXECUTE IMMEDIATE v;", "v VARCHAR2(9);") + proc("b", "ex(1);"), {"a", "ex", "b"}),
    (USER + proc("b", "ext.run('DELETE FROM \"My Table\"');"), {"a", "b"}),
    # %TYPE of something stopped, a sequence, a function in a column
    ('CREATE VIEW v AS SELECT 1 x FROM "My Table";\n' + proc("a", "NULL;", "n v.x%TYPE;"), {"v", "a"}),
    ('CREATE SEQUENCE "My Seq";\n' + proc("a", 'SELECT "My Seq".CURRVAL INTO v FROM dual;', "v NUMBER;"), {"*", "a"}),
    ('CREATE FUNCTION f RETURN NUMBER IS BEGIN DELETE "My Table"; RETURN 1; END f;\n/\n'
     "CREATE TABLE q (a NUMBER, b NUMBER AS (f()));\n" + proc("a", "DELETE q;"), {"f", "q", "a"}),
    # rows, rights and indexes of a script say nothing about objects
    (DEFINED + 'INSERT INTO "My Table" VALUES (1);\nGRANT SELECT ON "My Table" TO x;\nCREATE INDEX i ON "My Table"(id);\n'
     + READ + WRITE, {"*"}),
])
def test_what_reaches_the_name_is_stopped_and_nothing_else(code, reached):
    assert names(code) == reached


@pytest.mark.parametrize("code, words", [
    ('CREATE PROCEDURE a IS BEGIN DELETE "My Table"; END a;\nCREATE PROCEDURE b IS BEGIN NULL; END b;\n/\n', '"/"'),
    (USER + 'CREATE FORCE VIEW fv AS SELECT * FROM "My Table";\n', "does not read"),
    ('CREATE VIEW v AS SELECT * FROM "My Table";\nCREATE MATERIALIZED VIEW mv AS SELECT * FROM v;\n', "does not read"),
    ('CREATE TRIGGER t AFTER LOGON ON DATABASE BEGIN DELETE "My Table"; END;\n/\n', "which table fires it"),
    (USER + 'ALTER TABLE "My Table" ADD FOREIGN KEY (x) REFERENCES emp ON DELETE CASCADE;\n', "does not read"),
    ('SET DEFINE OFF\nCREATE PROCEDURE a IS\n  r "My Table"%ROWTYPE;\nBEGIN\n  NULL;\nEND a;\n/\n', "may be missing"),
    ("CREATE TABLE unsupported_name_0123456789ab (x NUMBER);\n", "PixelVyne's own"),
])
def test_an_upload_that_does_not_say_who_reaches_it_is_refused_as_a_whole(code, words):
    with pytest.raises(MigrationInputError, match=words):
        analysed(code)


@pytest.mark.parametrize("code", ['CREATE PROCEDURE "My Proc" IS BEGIN NULL; END;\n/\n',
                                  'CREATE TRIGGER t BEFORE UPDATE OF "My Col" ON emp BEGIN NULL; END;\n/\n'])
def test_a_routine_or_trigger_column_with_such_a_name_is_still_refused(code):
    with pytest.raises(ValueError, match="Not a supported identifier"):
        analysed(code)


class Deployer:
    """Accepts everything, so only the analysis keeps an object from passing."""

    def __init__(self):
        self.code: list[str] = []

    def deploy(self, code, target):
        self.code.append(code)
        return DeployResult(True)


def test_a_run_ends_these_objects_as_needs_human_and_passes_the_rest():
    deployer, fake = Deployer(), FakeStages()

    @contextlib.contextmanager
    def stages(env, objects, options, llm):
        yield ObjectStages(converter=OracleToPostgresConverter(deployer, objects), validate=fake.validate,
                           oracle_answers="recorded", stand_in=True)

    code = (DEFINED + 'CREATE TABLE ch (id NUMBER REFERENCES "My Table");\n' + USER + proc("b", "a(p_id);")
            + proc("c", "DELETE FROM ch;") + OTHER)
    result = PipelineEngine(stages, oracle_answers="recorded", tests_for=one_test).run_migration(
        [SourceFile.of("01.sql", BASE), SourceFile.of("02.sql", code)], MigrationOptions(), ENV,
        schema=FakeSchemaMigrator(), run_id="t1")
    status = {o.object_id.split(".", 1)[1]: o for o in result.objects}
    needs = {n for n, o in status.items() if o.status.value == "needs_human"}
    assert {n for n in needs if not n.startswith("unsupported_name_")} == {"a", "b", "c", "ch"} and len(needs) == 5
    assert {n for n, o in status.items() if o.status.value == "passed"} == {"emp", "dept", "other"}
    assert all('"My Table"' in status[n].reason for n in needs)
    assert len(result.tickets) == 5 and len(deployer.code) == 1


def test_random_uploads_never_pass_an_object_that_names_or_reaches_one():
    """unsupported_names_model draws the relations, writes them as source, and follows them itself."""
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    reached = free = passed = 0
    for seed in range(400):
        drawn = upload(seed)
        found = analyse([SourceFile.of(name, text) for name, text in drawn.files.items()])
        ends = {f"{o.type.value}:legacy.{n}" for o in found.objects if (n := o.object_id.split(".", 1)[1]) in stopped(found)}
        there = {o.object_id for o in found.objects if o.type.value != "package"}
        missed = (drawn.reached & there) - ends
        assert not missed, f"seed {seed}: {sorted(missed)} would pass"
        marked = {o.object_id for o in found.objects if any("unsupported_name_" in d for d in o.depends_on)}
        assert drawn.reached & there <= marked, seed           # stopped for this reason, not by luck
        reached += len(drawn.reached & there)
        others = {i for i in there - drawn.reached if "unsupported_name_" not in i}
        free += len(others)
        passed += len(others - marked)
    assert reached > 1500 and passed / free > 0.9


CHILD = 'CREATE TABLE ch (id NUMBER PRIMARY KEY REFERENCES "My Table");\n'


def test_the_schema_plan_refuses_the_table_and_its_child_only():
    from app.schema.ddl import plan_schema

    files = [BASE, DEFINED + CHILD]
    tables = sorted(o.object_id for o in analysed(DEFINED + CHILD).objects)
    plan = plan_schema(files, expected_tables=tables, expected_sequences=[], schema_map={"legacy": "public"})
    assert [t.object_id for t in plan.tables] == ["table:legacy.dept", "table:legacy.emp"]
    assert '"My Table"' in " ".join(plan.refused.values()) and len(plan.refused) == 2
    assert not any("my table" in s.lower() or "unsupported_name" in s for s in plan.statements)


@pytest.mark.parametrize("name", ["a", "b"])
def test_a_human_fix_for_such_an_object_is_refused(name):
    from types import SimpleNamespace

    from app.orchestration.human_fix import FixRefused, verify_fix
    from app.orchestration.oracle_dialect import ORACLE

    sources = [SourceFile.of("01.sql", BASE), SourceFile.of("02.sql", USER + proc("b", "a(p_id);"))]
    run = SimpleNamespace(run_id="r", options=MigrationOptions(), sources=sources, objects=[],
                          tickets=[SimpleNamespace(ticket_id="t1", object_id=f"procedure:legacy.{name}")])
    with pytest.raises(FixRefused, match='uses or reaches "My Table"'):
        verify_fix(run, "t1", "CREATE PROCEDURE x() ...", sources=sources, env=None,
                   engine=SimpleNamespace(dialect=ORACLE))


def test_a_long_chain_in_the_worst_order_ends_quickly():
    import time

    from app.parsers.unsupported_names import Unit, find_blocked
    from app.parsers.oracle_parser import CREATE_PATTERN

    def unit(i):
        text = proc(f"p{i}", f"p{i + 1}(1);" if i < 3000 else 'DELETE "My Table";')[:-3]
        return Unit(f"procedure:legacy.p{i}", "procedure", f"P{i}", text, (text,))

    units = [unit(i) for i in range(3001)]
    started = time.perf_counter()
    assert len(find_blocked(units, [], {"My Table"}, create=CREATE_PATTERN)) == 3001
    assert time.perf_counter() - started < 20


def test_db_the_target_check_marks_the_table_and_its_child_missing_and_checks_the_rest():
    import uuid

    import psycopg

    from app.migration.prepared_target import PreparedTargetSchema
    from app.migration.target_roles import ensure_roles
    from app.schema.active import schema_map_in_use
    from tests.target_pg import DEPLOYER_PASSWORD, RUNNER_PASSWORD, _admin_connect
    from tests.test_prepared_target import environment

    try:
        server = _admin_connect()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    name = f"pv_u_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with _admin_connect(name) as admin:
            admin.execute("CREATE TABLE public.emp (emp_id numeric(6) PRIMARY KEY, ename varchar(40)); "
                          "CREATE TABLE public.dept (dept_id numeric(6) PRIMARY KEY); "
                          "CREATE TABLE public.ch (id numeric PRIMARY KEY); "
                          'CREATE TABLE public."My Table" (id numeric)')
            admin.autocommit = False
            ensure_roles(admin, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
            admin.commit()
        sources = [SourceFile.of("01.sql", BASE), SourceFile.of("02.sql", DEFINED + CHILD)]
        with schema_map_in_use({"legacy": "public"}):
            result = PreparedTargetSchema().migrate(
                sources, environment(name), expected_sequences=[],
                expected_tables=sorted(o.object_id for o in analysed(DEFINED + CHILD).objects))
        assert result.problems == []
        got = {o.object_id.split(".")[1]: o for o in result.objects}
        assert [got[n].status.value for n in ("emp", "dept", "ch")] == ["present", "present", "missing"]
        rest = [o for n, o in got.items() if n.startswith("unsupported_name_")]
        assert [o.status.value for o in rest] == ["missing"]
        assert all('"My Table"' in o.reason for o in (*rest, got["ch"]))
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()
