"""A quoted name no object id can hold ("My Table") stops the objects that use or reach it, not the upload."""

from __future__ import annotations

import contextlib
import logging
import re

import pytest

from app.contracts import MigrationInputError, MigrationOptions, SourceFile
from app.migration.converter import OracleToPostgresConverter
from app.migration.features import quoted_case_names, quoted_case_referrers
from app.migration.postgres_deployer import DeployResult
from app.orchestration.pipeline import PipelineEngine, analyse
from app.orchestration.stages import ObjectStages
from tests.contract_fakes import FakeSchemaMigrator
from tests.test_pipeline_engine import ENV, SAMPLE, FakeStages, one_test
from tests.unsupported_names_model import AROUND, DECOYS, OUT_OF_SIGHT, OWN_USE, STATED, upload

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
    assert names(code) == {"pk.m1", "pk.m2", "x", "y"}         # Oracle compiles a package body as one unit
    stops = {f.object_id: f.detail for f in analysed(code + OTHER).readiness.findings if "My Table" in f.detail}
    assert any("pk.m1" in i for i in stops) and not any("pk.m2" in i for i in stops)


@pytest.mark.parametrize("parts", [
    {"spec": 'r "My Table"%ROWTYPE;'}, {"spec": 'CURSOR c IS SELECT * FROM "My Table";'},
    {"body": 'r "My Table"%ROWTYPE;'}, {"body": 'CURSOR c RETURN emp%ROWTYPE IS SELECT * FROM "My Table";'},
    {"init": 'BEGIN\n  DELETE FROM "My Table";\n'}, {"init": "BEGIN\n  a(1);\n"},
    {"spec": 'PROCEDURE m3(x "My Table"%ROWTYPE);'},
])
def test_a_name_in_the_package_s_own_code_stops_every_member(parts):
    code = USER + package(**parts) + proc("x", "pk.m2;")
    assert names(code) == {"a", "pk.m1", "pk.m2", "x"}


def test_a_member_whose_end_is_not_certain_refuses_the_upload():
    # an END m1 closes a later local procedure: the parser itself refuses that (#68)
    code = package(end="END;\n  g \"My Table\"%ROWTYPE;\n  PROCEDURE m0 IS\n    PROCEDURE m1 IS BEGIN NULL; END m1;\n"
                       "  BEGIN\n    NULL;\n  END m0;").replace("PROCEDURE m1 IS BEGIN NULL; END m1;",
                                                               "PROCEDURE q IS BEGIN NULL;\n  END m1;")
    with pytest.raises(MigrationInputError, match="cannot tell where"):
        names(code)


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
    # a cascade that reaches a trigger
    ('CREATE TABLE ch (id NUMBER REFERENCES emp ON DELETE CASCADE);\n'
     'CREATE TRIGGER t AFTER DELETE ON ch BEGIN DELETE "My Table"; END;\n/\n' + READ + WRITE, {"t", "wr"}),
    ('CREATE TABLE ch (id NUMBER);\nALTER TABLE ch ADD FOREIGN KEY (id) REFERENCES emp ON DELETE SET NULL;\n'
     'CREATE TRIGGER t AFTER UPDATE ON ch BEGIN DELETE "My Table"; END;\n/\n' + READ + WRITE, {"t", "wr"}),
    ('CREATE TABLE ch (id NUMBER REFERENCES emp);\nCREATE TRIGGER t AFTER DELETE ON ch BEGIN DELETE "My Table"; END;\n/\n'
     + READ + WRITE, {"t"}),
    # synonyms of what is stopped
    ('CREATE VIEW v AS SELECT 1 x FROM "My Table";\nCREATE PUBLIC SYNONYM s2 FOR s;\nCREATE SYNONYM s FOR v;\n'
     + proc("a", "LOCK TABLE s2 IN SHARE MODE;") + WRITE, {"v", "a"}),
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
    (USER + 'CREATE FORCE VIEW fv AS SELECT * FROM "My Table";\n/\n' + proc("b", "SELECT id INTO n FROM fv;", "n NUMBER;"),
     {"a", "fv", "b"}),
    # a SQL*Plus line in front of a routine takes nothing of it away
    ('SET DEFINE OFF\nCREATE PROCEDURE a IS\n  r "My Table"%ROWTYPE;\nBEGIN\n  NULL;\nEND a;\n/\n', {"a"}),
    # rows, rights and indexes of a script that do not have the name say nothing about objects
    (DEFINED + "INSERT INTO emp VALUES (1, 'a');\nGRANT SELECT ON emp TO x;\nCREATE INDEX i ON emp(ename);\n"
     'SELECT COUNT(*) "Rows in emp" FROM emp;\n' + READ + WRITE, {"*"}),
])
def test_what_reaches_the_name_is_stopped_and_nothing_else(code, reached):
    assert names(code) == reached


@pytest.mark.parametrize("code, words", [
    ('CREATE PROCEDURE a IS BEGIN DELETE "My Table"; END a;\nCREATE PROCEDURE b IS BEGIN NULL; END b;\n/\n', '"/"'),
    ('CREATE VIEW v AS SELECT * FROM "My Table";\nCREATE MATERIALIZED VIEW mv AS SELECT * FROM v;\n', "does not read"),
    ('CREATE TRIGGER t AFTER LOGON ON DATABASE BEGIN DELETE "My Table"; END;\n/\n', "which table fires it"),
    (USER + 'ALTER TABLE "My Table" ADD FOREIGN KEY (x) REFERENCES emp ON DELETE CASCADE;\n', "defines no object"),
    ('CREATE VIEW v AS SELECT 1 x FROM "My Table";\nALTER VIEW v COMPILE;\nRENAME v TO w;\n', "does not read"),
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


def run_of(files: list[SourceFile], deployer: Deployer):
    """The whole pipeline with the real converter; every test of a converted object passes."""
    fake = FakeStages()

    @contextlib.contextmanager
    def stages(env, objects, options, llm):
        yield ObjectStages(converter=OracleToPostgresConverter(deployer, objects), validate=fake.validate,
                           oracle_answers="recorded", stand_in=True)

    return PipelineEngine(stages, oracle_answers="recorded", tests_for=one_test).run_migration(
        files, MigrationOptions(), ENV, schema=FakeSchemaMigrator(), run_id="t1")


def test_no_object_of_a_run_passes_when_something_it_depends_on_did_not():
    """Random uploads through the whole pipeline: a stopped object never leaves what uses it as passed."""
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    passed = dependants = 0
    for seed in range(60):
        drawn = upload(seed)
        if drawn.refused:
            continue
        files = [SourceFile.of(name, text) for name, text in drawn.files.items()]
        found, result = analyse(files), run_of(files, Deployer())
        good = {o.object_id for o in result.objects if o.status.value in ("passed", "passed_needs_review")}
        found_ids = {o.object_id for o in found.objects}
        assert {o.object_id for o in result.objects} == found_ids
        assert not good & drawn.reached, seed
        for obj in found.objects:
            bad = {d for d in obj.depends_on if d not in good and d != obj.object_id
                   and (d in found_ids or "unsupported_name_" in d) and not d.startswith("package:")}       # not DUAL
            assert not (bad and obj.object_id in good), f"seed {seed}: {obj.object_id} passed, but {sorted(bad)} did not"
            dependants += bool(bad)
        passed += len(good)
    assert passed > 200 and dependants > 200


def test_a_run_ends_these_objects_as_needs_human_and_passes_the_rest():
    deployer = Deployer()
    code = (DEFINED + 'CREATE TABLE ch (id NUMBER REFERENCES "My Table");\n' + USER + proc("b", "a(p_id);")
            + proc("c", "DELETE FROM ch;") + OTHER)
    result = run_of([SourceFile.of("01.sql", BASE), SourceFile.of("02.sql", code)], deployer)
    status = {o.object_id.split(".", 1)[1]: o for o in result.objects}
    needs = {n for n, o in status.items() if o.status.value == "needs_human"}
    assert {n for n in needs if not n.startswith("unsupported_name_")} == {"a", "b", "c", "ch"} and len(needs) == 5
    assert {n for n, o in status.items() if o.status.value == "passed"} == {"emp", "dept", "other"}
    assert all('"My Table"' in status[n].reason for n in needs)
    assert len(result.tickets) == 5 and len(deployer.code) == 1


@pytest.mark.parametrize("text", [
    'ALTER TABLE "My Table" MODIFY (x NUMBER);', 'PROMPT keys\nALTER TABLE emp ADD FOREIGN KEY (emp_id) REFERENCES "My Table";',
    'ALTER TABLE emp ADD CONSTRAINT f FOREIGN KEY (emp_id) REFERENCES "My Table";', 'ALTER TABLE emp RENAME TO "My Table";',
    'RENAME emp TO "My Table";', 'ALTER TABLE emp MODIFY (ename DEFAULT "My Func"(1));', 'CREATE SYNONYM s FOR "My Table";',
    'CREATE INDEX i ON emp ("My Func"(ename));', 'CREATE MATERIALIZED VIEW mv AS SELECT "My Func"(1) x FROM emp;',
    'GRANT SELECT ON "My Table" TO x;', 'INSERT INTO "My Table" VALUES (1);', 'DROP TABLE "My Table";',
    'BEGIN\n  "My Proc";\nEND;\n/', 'GRANT "My Role" TO x;',
])
def test_a_name_in_a_statement_that_is_no_object_refuses_the_upload(text):
    with pytest.raises(MigrationInputError, match="defines no object|holds another"):
        analysed(OTHER + text + "\n")


DELETES = 'CREATE OR REPLACE PROCEDURE names_it IS\nBEGIN\n  DELETE FROM "My Table";\nEND names_it;\n/\n'


def sample_stops(old: str, new: str) -> set[str]:
    """What the payroll sample stops with ``new`` for ``old`` in one place, and a procedure that names a table."""
    assert sum(text.count(old) for text in SAMPLE.values()) >= 1, old
    done, files = False, {}
    for name, text in SAMPLE.items():
        files[name] = text if done else text.replace(old, new, 1)
        done = done or old in text
    found = analyse([SourceFile.of(n, t) for n, t in {**files, "99.sql": DELETES}.items()])
    return stopped(found) - stopped(analyse([SourceFile.of(n, t) for n, t in SAMPLE.items()]))


def package_head() -> str:
    text = next(text for text in SAMPLE.values() if "PACKAGE BODY payroll_pkg" in text)
    return text[text.index("CREATE OR REPLACE PACKAGE BODY payroll_pkg"):].split("\n")[0]


def test_a_member_of_an_unsupported_package_stops_the_function_that_uses_it():
    text = next(text for text in SAMPLE.values() if re.search(r"FUNCTION\s+get_emp_grade", text))
    code = text[re.search(r"FUNCTION\s+get_emp_grade", text).start():]
    begin = code[:code.index("BEGIN") + 5]
    assert "get_emp_grade" in sample_stops(begin, begin + '\n  zz := "My Pkg".c;')


@pytest.mark.parametrize("code", ['g "My Tab"."ID"%TYPE;', 'g "My Type";', 'g NUMBER := "My Func"(1);', 'g NUMBER := "My Pkg".c;',
                                  'g "My Schema".employees.emp_id%TYPE;'])
def test_the_payroll_package_with_a_name_in_its_own_code_stops_every_member(code):
    members = {o.object_id.split(".", 1)[1] for o in analyse([SourceFile.of(n, t) for n, t in SAMPLE.items()]).objects
               if o.package == "payroll_pkg"}
    assert members and members <= sample_stops(package_head(), f"{package_head()}\n  {code}")


@pytest.mark.parametrize("init", ['"My Proc";', 'DELETE "My Schema"."EMPLOYEES";', 'UPDATE ("My Tab") SET id = 1;'])
def test_a_name_in_the_initialization_stops_every_member_and_who_calls_them(init):
    code = USER + package(init=f"BEGIN\n  {init}\n") + proc("x", "pk.m2;")
    assert names(code) == {"a", "pk.m1", "pk.m2", "x"}


def body(declared: str, statements: str) -> str:
    return f"(p NUMBER) IS\n v NUMBER; {declared}\nBEGIN\n {statements}\nEND x;"


@pytest.mark.parametrize("declared, statements, outside", [
    ('g "My Tab"."ID"%TYPE;', '', 'My Tab'),
    ('g "My Type";', '', 'My Type'),
    ('g NUMBER := "My Func"(1);', '', 'My Func'),
    ('g NUMBER := "My Pkg".c;', '', 'My Pkg'),
    ('g "My Schema".employees.emp_id%TYPE;', '', 'My Schema'),
    ('', '"My Proc";', 'My Proc'),
    ('', 'DELETE "My Schema"."EMPLOYEES";', 'My Schema'),
    ('', 'UPDATE ("My Tab") SET id=1;', 'My Tab'),
    ('', 'v := "My Pkg".c;', 'My Pkg'),
    ('', 'v := CAST(v AS "My T");', 'My T'),
    ('', 'SELECT CAST(p AS "My T") INTO v FROM dual;', 'My T'),
    ('', 'SELECT "My Func" INTO v FROM dual;', 'My Func'),
    ('', 'SELECT PRIOR "My F" INTO v FROM dual;', 'My F'),
    ('', 'SELECT 1 INTO v FROM emp a, "My T";', 'My T'),
    ('', 'SELECT 1 INTO v FROM emp a JOIN dept d ON 1=1, "My T";', 'My T'),
    ('', 'DECLARE "My F" NUMBER; BEGIN NULL; END; v := "My F";', 'My F'),
    ('', 'FOR "My F" IN 1..2 LOOP NULL; END LOOP; v := "My F";', 'My F'),
    ('"My T" NUMBER;', 'DELETE FROM "My T";', 'My T'),
    ('"My T" NUMBER;', 'SELECT 1 INTO v FROM "My T";', 'My T'),
    ('"My T" NUMBER;', 'LOCK TABLE emp, "My T" IN SHARE MODE;', 'My T'),
    ('"My T" NUMBER;', 'v := "My T".NEXTVAL;', 'My T'),
    ('', 'v := emp@"My Link".x;', 'My Link'),
    ('', 'SELECT 1 INTO v FROM emp "E x", (SELECT "E x".c FROM dual);', 'E x'),
    ('PROCEDURE q("A b" NUMBER) IS BEGIN NULL; END;', 'v := "A b";', 'A b'),
    ('PROCEDURE q("A b" NUMBER);', 'v := "A b";', 'A b'),
    ('CURSOR c("A b" NUMBER) IS SELECT 1 x FROM dual;', 'v := "A b";', 'A b'),
    ('', 'UPDATE emp SET x = "My F";', 'My F'),
    ('', 'UPDATE emp SET x = "My F"(1), y = 2;', 'My F'),
    ('', 'INSERT INTO emp (id) VALUES ("My F");', 'My F'),
    ('', 'v := pk."My F";', 'My F'),
    ('', 'SELECT e."My F"(1) INTO v FROM emp e;', 'My F'),
    ('', 'RAISE "My E";', 'My E'),
    ('g "My T" NOT NULL := 1;', '', 'My T'),
    ('TYPE t IS TABLE OF "My T";', '', 'My T'),
    ('', 'IF v = 1 THEN "My P"; END IF;', 'My P'),
    ('', 'CASE v WHEN 1 THEN "My P"; END CASE;', 'My P'),
    ('', '<<"L x">> "My P"("L x");', 'My P|L x'),
    ('', 'MERGE INTO emp USING "My T" ON (1=1) WHEN MATCHED THEN UPDATE SET a=1;', 'My T'),
])
def test_a_name_from_outside_is_found_in_every_position(declared, statements, outside):
    from app.parsers.quoted_uses import outside_names

    assert outside_names(body(declared, statements), "procedure") == set(outside.split("|"))


@pytest.mark.parametrize("declared, statements", [
    ('"A b" NUMBER; "A c" "A b"%TYPE;', '"A b" := "A c" + 1;'),
    ('CURSOR "C x" IS SELECT 1 "T x" FROM dual; r "C x"%ROWTYPE;', 'OPEN "C x"; v := r."T x";'),
    ('TYPE "T x" IS RECORD ("F x" NUMBER, b DATE); r "T x";', 'r."F x" := 1;'),
    ('"E x" EXCEPTION;', 'RAISE "E x"; EXCEPTION WHEN "E x" THEN NULL;'),
    ('PROCEDURE "Q x" IS BEGIN NULL; END;', '"Q x";'),
    ('PROCEDURE q("A b" NUMBER) IS BEGIN v := "A b"; END q;', 'q("A b" => 1);'),
    ('"V x" NUMBER;', 'UPDATE emp SET x = 1 RETURNING x INTO "V x";'),
    ('"V x" NUMBER;', 'SELECT x INTO "V x" FROM emp;'),
    ('', 'FOR "R x" IN (SELECT a "C x" FROM emp) LOOP v := "R x"."C x"; END LOOP;'),
    ('', '<<"L x">> LOOP EXIT "L x"; END LOOP "L x";'),
    ('', 'SELECT "E x"."C x" INTO v FROM emp "E x" WHERE "E x".id = 1;'),
    ('', 'UPDATE emp e SET e."C x" = 1, "D x" = 2 WHERE e."C x" = 2;'),
    ('', 'INSERT INTO emp ("C x", b) VALUES (1, 2);'),
    ('', 'SELECT COUNT(*) INTO v FROM (SELECT CASE WHEN a = 1 THEN 1 END "C x", 2 AS "D x" FROM emp ORDER BY "C x");'),
    ('', 'DECLARE "I x" NUMBER; BEGIN "I x" := 1; END;'),
    ('', 'UPDATE emp SET ("C x", b) = (SELECT 1, 2 FROM dual);'),
    ('', 'MERGE INTO emp "T x" USING dual d ON ("T x".id = 1) WHEN NOT MATCHED THEN INSERT ("C x") VALUES (1);'),
])
def test_what_the_code_declares_itself_is_not_from_outside(declared, statements):
    from app.parsers.quoted_uses import outside_names

    assert outside_names(body(declared, statements), "procedure") == set()


OWN_NAME = (                                   # a declaration in which {n} is taken from outside, not from itself
    "{n} {n}%ROWTYPE;", "{n} {n}.x%TYPE;", "{n} {n};", "{n} NUMBER := {n};", "{n} NUMBER := {n}(1);", "{n} CONSTANT NUMBER := {n}.c;",
    "{n} NUMBER DEFAULT NVL({n}(1), 0);", "TYPE {n} IS TABLE OF {n}%ROWTYPE;", "TYPE {n} IS RECORD (a {n}.x%TYPE);",
    "TYPE {n} IS VARRAY(3) OF {n};", "SUBTYPE {n} IS {n}%ROWTYPE;", "CURSOR {n} RETURN {n}%ROWTYPE IS SELECT id FROM emp;",
    "CURSOR {n}(a {n}.x%TYPE) IS SELECT 1 c FROM emp;", "CURSOR {n} IS SELECT {n}(id) c FROM emp;",
    "CURSOR c({n} {n}.x%TYPE) IS SELECT 1 c FROM emp;", "CURSOR c({n} NUMBER, b {n}.x%TYPE) IS SELECT 1 c FROM emp;",
    "CURSOR c({n} NUMBER) RETURN {n}%ROWTYPE IS SELECT id FROM emp;", "TYPE q IS RECORD ({n} {n}%ROWTYPE);",
    "PROCEDURE {n}(a {n}%ROWTYPE) IS BEGIN NULL; END;", "PROCEDURE {n}(a {n}%ROWTYPE);",
    "PROCEDURE {n}(a NUMBER := {n}(1)) IS BEGIN NULL; END;",
    "FUNCTION {n} RETURN {n}%ROWTYPE IS BEGIN RETURN NULL; END;", "FUNCTION {n}(a NUMBER) RETURN {n}.x%TYPE IS BEGIN RETURN NULL; END;",
    "PROCEDURE q({n} {n}%ROWTYPE) IS BEGIN NULL; END;", "PROCEDURE q({n} NUMBER, b {n}.x%TYPE) IS BEGIN NULL; END;")


@pytest.mark.parametrize("form", OWN_NAME)
def test_a_declaration_does_not_see_its_own_name(form):
    from app.parsers.quoted_uses import outside_names

    declared = form.format(n='"My T"')
    assert outside_names(body(declared, ""), "procedure") == {"My T"}
    assert outside_names(body("", f"DECLARE {declared} BEGIN NULL; END;"), "procedure") == {"My T"}
    assert outside_names(f" AS {declared} END k;", "package") == {"My T"}


def test_an_object_stops_when_a_declaration_uses_its_own_name_and_no_other_line_does():
    code = proc("a", "NULL;", '"My Table" "My Table"%ROWTYPE;') + proc("b", "a;") + proc("c", "NULL;")
    assert names(code) == {"a", "b"}


@pytest.mark.parametrize("bounds", ['1.."I x"', '1.."I x".COUNT', '"I x".FIRST..3', 'INDICES OF "I x"', 'VALUES OF "I x"',
                                    '1.."I x".COUNT SAVE EXCEPTIONS'])
def test_the_bounds_of_a_forall_do_not_see_its_index(bounds):
    from app.parsers.quoted_uses import outside_names

    for change in ("DELETE FROM emp;", "UPDATE emp SET x = 1;", 'INSERT INTO emp (id) VALUES ("I x");', "EXECUTE IMMEDIATE v;",
                   "MERGE INTO emp a USING dual b ON (1 = 1) WHEN MATCHED THEN UPDATE SET x = 1;"):
        assert outside_names(body("", f'FORALL "I x" IN {bounds} {change}'), "procedure") == {"I x"}, change


@pytest.mark.parametrize("declared, statements", [
    ("", 'FORALL "I x" IN 1..3 DELETE FROM emp WHERE id = t("I x");'),
    ("", 'FORALL "I x" IN INDICES OF t SAVE EXCEPTIONS UPDATE emp SET id = t("I x");'),
    ("", 'FORALL "I x" IN 1..t.COUNT EXECUTE IMMEDIATE v USING t("I x");'),
    ("", 'FORALL "I x" IN 1..t.COUNT INSERT INTO emp (id) VALUES (t("I x"));'),
    ("", 'FORALL "I x" IN 1..t.COUNT MERGE INTO emp a USING dual b ON (a.id = t("I x")) WHEN MATCHED THEN UPDATE SET x = 1;'),
    ('CURSOR "C x"("P x" NUMBER) IS SELECT 1 c FROM emp WHERE id = "P x"; r "C x"%ROWTYPE;', ""),
    ('CURSOR c("P x" NUMBER) RETURN emp%ROWTYPE IS SELECT * FROM emp WHERE id = "P x";', ""),
    ('FUNCTION "F x"("P x" NUMBER := 1) RETURN NUMBER IS BEGIN RETURN "F x"("P x"); END; w NUMBER := "F x"(1);', ""),
    ('PROCEDURE "Q x"; PROCEDURE z IS BEGIN "Q x"; END; PROCEDURE "Q x" IS BEGIN z; END;', ""),
    ('"A b" NUMBER := NVL(1, 2); "A c" CONSTANT NUMBER := "A b"; TYPE "T x" IS TABLE OF NUMBER; t "T x" := "T x"();', ""),
    ('"A b" NUMBER;', 'DECLARE "A b" "A b"%TYPE; BEGIN "A b" := 1; END;'),
])
def test_what_a_finished_declaration_declares_is_seen(declared, statements):
    from app.parsers.quoted_uses import outside_names

    assert outside_names(body(declared, statements), "procedure") == set()


@pytest.mark.parametrize("default", ['"A x"', '("A x")', 'NVL("A x", 1)', "NVL(1, \"A x\")", '1 + "A x"', 'ON NULL ("A x")',
                                     'CASE WHEN "A x" = 1 THEN 1 END'])
def test_a_default_has_no_column_so_a_name_in_it_is_from_outside(default):
    from app.parsers.quoted_uses import outside_names

    assert outside_names(f'("A x" NUMBER, b NUMBER DEFAULT {default}, c NUMBER)', "table") == {"A x"}
    assert outside_names(f'("A x" NUMBER DEFAULT {default} NOT NULL)', "table") == {"A x"}
    columns = {"E": {"A x", "D"}}
    for change in (f"MODIFY (d DEFAULT {default})", f"MODIFY d DEFAULT {default}", f"ADD (z NUMBER DEFAULT {default}, y NUMBER)"):
        assert outside_names(f"ALTER TABLE e {change}", "", columns) == {"A x"}, change


@pytest.mark.parametrize("code", [
    '("A x" NUMBER DEFAULT 1 CHECK ("A x" > 0), b NUMBER DEFAULT NVL(1, 2), CHECK ("A x" > b))',
    '("A x" NUMBER DEFAULT 1 CONSTRAINT "K x" CHECK ("A x" > 0), b NUMBER DEFAULT 0 NOT NULL, c NUMBER AS ("A x" + 1))',
    '(b NUMBER DEFAULT 1 REFERENCES emp ("P x"), "A x" NUMBER, PRIMARY KEY ("A x"))',
])
def test_what_follows_a_default_still_sees_the_columns(code):
    from app.parsers.quoted_uses import outside_names

    assert outside_names(code, "table") == set()


@pytest.mark.parametrize("kind, code, outside", [
    ('procedure', '("A b" IN NUMBER, c "My T") IS BEGIN c := "A b"; END;', 'My T'),
    ('function', '("A b" NUMBER) RETURN NUMBER IS BEGIN RETURN "A b"; END;', ''),
    ('function', ' RETURN "My T" IS BEGIN RETURN 1; END;', 'My T'),
    ('view', ' AS SELECT a "T x", SUM(b) OVER (PARTITION BY c) "U x", \'k\' "V x" FROM emp e WHERE a = 1 GROUP BY a ORDER BY "T x"', ''),
    ('view', '("A x", b) AS SELECT "My F", 2 FROM emp', 'My F'),
    ('table', '("A x" NUMBER, b "My T", c NUMBER DEFAULT "My S".NEXTVAL, CONSTRAINT "K x" PRIMARY KEY ("A x"), CHECK '
     '("A x" > 1), FOREIGN KEY (b) REFERENCES emp ("P x"))', 'My T|My S'),
    ('table', '(a NUMBER REFERENCES "My P", b NUMBER AS ("My F"(a)), c NUMBER AS ("My G"))', 'My P|My F|My G'),
    ('trigger', 'BEFORE INSERT ON emp FOR EACH ROW BEGIN :NEW."C x" := 1; "My P"; END;', 'My P'),
    ('trigger', 'BEFORE INSERT ON "My T" BEGIN NULL; END;', 'My T'),
    ('package', ' AS "V x" NUMBER; PROCEDURE a("P x" NUMBER); END k;\n\n AS g NUMBER := "V x"; PROCEDURE a("P x" '
     'NUMBER) IS BEGIN g := "P x" + "V x"; END a; BEGIN "My P"; END k;', 'My P'),
    ('', 'ALTER TABLE e MODIFY (d DEFAULT "My F"(1))', 'My F'),
    ('', 'CREATE INDEX i ON e("My F"(x))', 'My F'),
    ('', 'RENAME e TO "My T"', 'My T'),
    ('', 'ALTER TABLE e RENAME TO "My T"', 'My T'),
    ('', 'GRANT SELECT ON "My T" TO x', 'My T'),
    ('', 'SELECT COUNT(*) "Rows n" FROM emp;', ''),
    ('', 'INSERT INTO "My T" VALUES (1);', 'My T'),
    ('', 'COMMENT ON COLUMN emp."C x" IS \'x\'', ''),
    ('', 'ALTER TABLE e ADD CONSTRAINT "K x" UNIQUE (a)', ''),
    ('', '"A x" NUMBER;', 'A x'),
])
def test_headers_views_tables_triggers_packages_and_other_statements(kind, code, outside):
    from app.parsers.quoted_uses import outside_names

    assert outside_names(code, kind) == set(filter(None, outside.split("|")))


def test_an_alias_or_declaration_never_covers_a_use_outside_its_statement_or_block():
    from app.parsers.quoted_uses import outside_names

    name = '"My F"'
    around = [form.format(n=name, q=own.format(n=name), e=use.format(n=name)) for form in AROUND for own in DECOYS for use in OWN_USE]
    for statement in [*around, *(form.format(n=name) for form in (*OUT_OF_SIGHT, *STATED))]:
        assert outside_names(f"IS v NUMBER;\nBEGIN\n  {statement}\nEND x;", "procedure") == {"My F"}, statement
    for own in DECOYS:
        assert outside_names(f"IS v NUMBER;\nBEGIN\n  {own.format(n=name)}\nEND x;", "procedure") == set(), own


NAMES = 'CREATE TABLE people (id NUMBER, "Emp Name" VARCHAR2(40), "Dept No" NUMBER);\n'


@pytest.mark.parametrize("code", [
    'CREATE INDEX i ON people ("Emp Name", UPPER("Emp Name") DESC);\n', 'CREATE UNIQUE INDEX "My Ix" ON people (id);\n',
    'ALTER TABLE people ADD CONSTRAINT "My Key" UNIQUE ("Emp Name", id);\n', 'ALTER TABLE people ADD PRIMARY KEY ("Dept No");\n',
    'ALTER TABLE people MODIFY ("Emp Name" VARCHAR2(80));\n', 'ALTER TABLE people MODIFY "Emp Name" NOT NULL;\n',
    'UPDATE people SET "Emp Name" = UPPER("Emp Name") WHERE "Dept No" = 1;\n', 'GRANT SELECT, UPDATE ON people TO "My User", y;\n',
    'INSERT INTO people (id, "Emp Name") VALUES (1, \'x\');\n', 'COMMENT ON COLUMN people."Emp Name" IS \'x\';\n',
    proc("a", 'SELECT "Emp Name" INTO v FROM people WHERE "Dept No" = 1;', 'v people."Emp Name"%TYPE;'),
    'CREATE VIEW v AS SELECT id FROM people p WHERE EXISTS (SELECT 1 FROM dept WHERE dept_id = "Dept No") ORDER BY "Emp Name";\n',
])
def test_a_declared_column_of_the_table_the_statement_names_stops_nothing(code):
    assert names(NAMES + code) == set()


#: A join condition that uses "Emp Name" of table people where Oracle does not see that table.
FORWARD_JOINS = (
    'emp a JOIN emp b ON "Emp Name" = 1 JOIN people p ON 1 = 1', 'emp a JOIN emp b ON a.id = b.id AND ("Emp Name" = 1) CROSS JOIN people',
    'emp a JOIN emp b ON NVL("Emp Name", 1) = 1 LEFT OUTER JOIN people p ON p.id = a.id', 'emp a JOIN emp b ON "Emp Name" = 1, people',
    'people p, emp a JOIN emp b ON "Emp Name" = 1', 'people p JOIN (emp a JOIN emp b ON "Emp Name" = 1) ON p.id = a.id',
    '(emp a JOIN emp b ON "Emp Name" = 1) JOIN people p ON p.id = a.id',
    'emp a JOIN emp b ON EXISTS (SELECT 1 FROM emp c WHERE c.id = "Emp Name") JOIN people p ON 1 = 1',
    'emp a JOIN emp b ON a.id IN (SELECT MAX("Emp Name") FROM emp) JOIN people p ON 1 = 1',
    'emp a JOIN emp b ON CASE WHEN "Emp Name" = 1 THEN 1 END = 1 JOIN people p ON 1 = 1',
    'people "P x", emp a JOIN emp b ON "P x".id = 1', 'emp a JOIN emp b ON "P x".id = 1 JOIN people "P x" ON 1 = 1')
JOINS = (
    'emp a JOIN people p ON "Emp Name" = 1', 'people p JOIN emp a ON p.id = a.id AND NVL("Emp Name", 1) = 1 JOIN emp b ON "Emp Name" = 2',
    'emp z, people p JOIN emp a ON ("Emp Name" = 1)', 'emp a JOIN (emp b JOIN people p ON "Emp Name" = 1) ON "Emp Name" = 2',
    'emp a JOIN emp b ON a.id IN (SELECT MAX("Emp Name") FROM people)',
    'people p JOIN emp b ON EXISTS (SELECT 1 FROM emp c WHERE c.id = "Emp Name")',
    'emp a JOIN emp b ON a.id = b.id JOIN people p ON p.id = a.id WHERE "Emp Name" = 1',
    'emp z, people "P x" JOIN emp a ON "P x".id = a.id', 'emp a JOIN emp b ON a.id IN (SELECT "P x".id FROM people "P x")')


@pytest.mark.parametrize("joined", FORWARD_JOINS)
def test_a_join_condition_sees_no_table_outside_its_join_or_after_it(joined):
    """PostgreSQL refuses such SQL only when it runs, so the object must not pass."""
    query = f"SELECT 1 INTO v FROM {joined};"
    code = proc("a", query, "v NUMBER;") + proc("b", "a;") + proc("c", "NULL;")
    assert names(NAMES + code) == {"a", "b"}
    assert names(NAMES + f"CREATE VIEW w AS SELECT 1 x FROM {joined};\n") == {"w"}
    assert names(NAMES + proc("a", f"UPDATE emp SET x = (SELECT 1 FROM {joined});")) == {"a"}


@pytest.mark.parametrize("joined", JOINS)
def test_a_join_condition_sees_the_tables_of_its_join(joined):
    assert names(NAMES + proc("a", f"SELECT 1 INTO v FROM {joined};", "v NUMBER;")) == set()


@pytest.mark.parametrize("code, reached", [
    (proc("a", 'v := "Emp Name";', "v NUMBER;"), {"a"}),                                     # no SQL, so no column
    (proc("a", 'SELECT "Emp Name"(1) INTO v FROM people;', "v NUMBER;"), {"a"}),
    (proc("a", 'SELECT "Emp Name" INTO v FROM emp;', "v NUMBER;"), {"a"}),
    (proc("a", 'SELECT "Emp Name" INTO v FROM hr.people;', "v NUMBER;"), {"a"}),
    (proc("a", 'INSERT INTO people (id) VALUES ("Dept No");'), {"a"}),
    (proc("a", 'SELECT CAST(id AS "Emp Name") INTO v FROM people;', "v NUMBER;"), {"a"}),
    (proc("a", 'WITH people AS (SELECT 1 x FROM dual) SELECT "Emp Name" INTO v FROM people;', "v NUMBER;"), {"a"}),
    (proc("a", 'IF "Dept No" = 1 THEN SELECT id INTO v FROM people; END IF;', "v NUMBER;"), {"a"}),
    (proc("a", "NULL;", 'v people."Other Name"%TYPE;'), {"a"}),
])
def test_the_same_name_elsewhere_is_from_outside(code, reached):
    assert names(NAMES + code) >= reached


@pytest.mark.parametrize("code", [
    'CREATE INDEX i ON people ("My Func"("Emp Name"));\n', 'ALTER TABLE people ADD ("New One" NUMBER);\n',
    'ALTER TABLE people MODIFY ("Emp Name" "My Type");\n', 'ALTER TABLE people MODIFY (id DEFAULT "Dept No");\n',
    'CREATE INDEX i ON emp ("Emp Name");\n', 'GRANT SELECT ON "My Table" TO "My User";\n',
    'ALTER TABLE people RENAME COLUMN "Emp Name" TO nm;\nCREATE INDEX i ON people ("Emp Name");\n',
    'UPDATE people SET id = "My Func"("Dept No");\n',
])
def test_a_statement_with_any_other_use_still_refuses_the_upload(code):
    with pytest.raises(MigrationInputError, match="defines no object"):
        analysed(NAMES + code)


def test_random_uploads_never_pass_an_object_that_names_or_reaches_one():
    """unsupported_names_model draws the relations, writes them as source, and follows them itself."""
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    reached = free = passed = refused = 0
    for seed in range(400):
        drawn = upload(seed)
        files = [SourceFile.of(name, text) for name, text in drawn.files.items()]
        if drawn.refused:                                      # a statement that is no object has such a name
            with pytest.raises(MigrationInputError):
                analyse(files)
            refused += 1
            continue
        found = analyse(files)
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
    assert refused > 20 and reached > 1500 and passed / free > 0.9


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
