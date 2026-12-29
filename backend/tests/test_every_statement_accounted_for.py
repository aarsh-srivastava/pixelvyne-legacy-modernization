"""Defect 6 of the 29 Dec report: a statement the parser does not know was skipped without a word.

Every statement of an upload now either becomes an object, is a SQL*Plus display command or the end of a
transaction, or gives a finding with its file and line. Offline: Oracle's answers are stood in.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.contracts import MigrationInputError, SourceFile
from app.contracts.readiness import FindingCode
from app.orchestration.pipeline import analyse
from app.parsers.oracle_parser import parse_sources_detailed
from app.parsers.statements import scan, source_statements
from tests.test_foreign_key_isolation import FakeStages, files, passed, routine, run

EMP = "CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, n NUMBER(4));\n"
F = "CREATE OR REPLACE FUNCTION f RETURN NUMBER IS\n  x NUMBER := 1;\nBEGIN\n  x := 2;\n  RETURN x;\nEND;\n/\n"


def findings(*files: str):
    """[(object, file, line, detail)] of the statements nobody read."""
    sources = [SourceFile.of(f"{i}.sql", text) for i, text in enumerate(files, 1)]
    return [f for f in analyse(sources).readiness.findings if f.detail.startswith("STATEMENT_NOT_READ")]


def refused(text: str) -> str:
    """Why the upload is refused; every place in it is a file and a line."""
    with pytest.raises(MigrationInputError, match=r"^1\.sql line \d+: .*Nothing was migrated\.$") as error:
        parse_sources_detailed({"1.sql": text})
    return str(error.value)


def unread(text: str) -> list[tuple[str, int]]:
    return [(u.what, u.lines[0]) for u in parse_sources_detailed({"1.sql": text}).unread]


# ================================================================== 1. what the parser does not read

@pytest.mark.parametrize("statement, what", [
    ("CREATE TYPE t AS OBJECT (a NUMBER, b DATE);\n/", "CREATE TYPE"),
    ("CREATE OR REPLACE TYPE BODY t AS\n MEMBER FUNCTION g RETURN NUMBER IS BEGIN RETURN 1; END;\nEND;\n/", "CREATE TYPE BODY"),
    ("CREATE MATERIALIZED VIEW mv AS SELECT id FROM emp;", "CREATE MATERIALIZED VIEW"),
    ("CREATE MATERIALIZED VIEW LOG ON emp;", "CREATE MATERIALIZED VIEW LOG"),
    ("CREATE GLOBAL TEMPORARY TABLE tt (a NUMBER) ON COMMIT DELETE ROWS;", "CREATE GLOBAL TEMPORARY TABLE"),
    ("CREATE PRIVATE TEMPORARY TABLE ora$ptt_x (a NUMBER);", "CREATE PRIVATE TEMPORARY TABLE"),
    ("CREATE INDEX i ON emp (n);", "CREATE INDEX"),
    ("CREATE UNIQUE INDEX i ON emp (n);", "CREATE UNIQUE INDEX"),
    ("CREATE OR REPLACE PUBLIC SYNONYM s FOR emp;", "CREATE PUBLIC SYNONYM"),
    ("CREATE EDITIONING VIEW ev AS SELECT id FROM emp;", "CREATE EDITIONING VIEW"),
    ("CREATE SOMETHING NEW emp;", "CREATE SOMETHING"),
    ("GRANT SELECT ON emp TO bob;", "GRANT"),
    ("REVOKE SELECT ON emp FROM bob;", "REVOKE"),
    ("ALTER TABLE emp ADD CONSTRAINT c CHECK (n > 0);", "ALTER TABLE"),
    ("ALTER TRIGGER trg DISABLE;", "ALTER TRIGGER"),
    ("ALTER SESSION SET CURRENT_SCHEMA = other;", "ALTER SESSION"),
    ("COMMENT ON TABLE emp IS 'it''s; a test';", "COMMENT ON TABLE"),
    ("DROP TABLE emp CASCADE CONSTRAINTS;", "DROP TABLE"),
    ("TRUNCATE TABLE emp;", "TRUNCATE TABLE"),
    ("INSERT INTO emp VALUES (1, 2);", "INSERT"),
    ("UPDATE emp SET n = 1;", "UPDATE"),
    ("DELETE FROM emp;", "DELETE"),
    ("MERGE INTO emp USING dual ON (1 = 1) WHEN MATCHED THEN UPDATE SET n = 1;", "MERGE"),
    ("SELECT * FROM emp;", "SELECT"),
    ("BEGIN\n  EXECUTE IMMEDIATE 'CREATE TABLE zz (a NUMBER)';\n  NULL;\nEND;\n/", "anonymous block"),
    ("DECLARE\n  a NUMBER;\nBEGIN\n  NULL;\nEND;\n/", "anonymous block"),
    ("<<top>>\nBEGIN\n  NULL;\nEND;\n/", "anonymous block"),
    ("CALL f();", "CALL"),
    ("EXEC f", "EXEC"),
    ("@other.sql", "@"),
    ("@@ other.sql", "@@"),
    ("START other.sql", "START"),
    ("DEFINE x = 1", "DEFINE"),
    ("CONNECT hr/hrpass@db", "CONNECT"),
    ("SET ROLE admin;", "SET ROLE"),
    ("FROBNICATE emp;", "FROBNICATE"),
    ("(SELECT 1 FROM dual);", "("),
])
def test_a_statement_the_parser_does_not_read_is_listed_with_its_line(statement, what):
    text = EMP + "\n" + statement + "\n" + F
    parsed = parse_sources_detailed({"1.sql": text})
    assert (what, 3) in [(u.what, u.lines[0]) for u in parsed.unread]
    assert len(parsed.unread) == 1
    assert {"table:legacy.emp", "function:legacy.f"} <= {o.object_id for o in parsed.objects}


@pytest.mark.parametrize("command", [
    "SET DEFINE OFF", "SET SERVEROUTPUT ON;", "PROMPT Don't panic; it's fine", "REM isn't it", "REMARK x", "SHOW ERRORS",
    "SHOW ERRORS FUNCTION f;", "SPOOL out.log", "SPOOL OFF", "WHENEVER SQLERROR EXIT FAILURE", "COLUMN n FORMAT 999 -\n  HEADING 'N'",
    "EXIT", "QUIT;", "CLEAR SCREEN", "COMMIT;", "COMMIT WORK;", "ROLLBACK;", "-- it's a comment", "/* it's\none */", ";", "/", "PAUSE",
])
def test_a_display_command_or_the_end_of_a_transaction_is_no_finding_and_hides_nothing(command):
    parsed = parse_sources_detailed({"1.sql": EMP + command + "\n" + F + command + "\n" + EMP.replace("emp", "dept")})
    assert parsed.unread == ()
    assert {o.object_id for o in parsed.objects} == {"table:legacy.emp", "table:legacy.dept", "function:legacy.f"}


def test_a_command_before_a_routine_does_not_cut_it_short():
    """The line made the routine look like plain SQL, so it was cut at its first semicolon."""
    parsed = parse_sources_detailed({"1.sql": "SET DEFINE OFF\nPROMPT f\n" + F})
    [f] = parsed.objects
    assert f.source_code.startswith("CREATE OR REPLACE FUNCTION f") and f.source_code.endswith("END;")
    assert parsed.locations[f.object_id].line == 3


# ================================================================== 2. FORCE VIEW is a view

@pytest.mark.parametrize("head", ["CREATE FORCE VIEW", "CREATE OR REPLACE FORCE VIEW", "CREATE OR REPLACE NO FORCE VIEW",
                                  "CREATE OR REPLACE NOFORCE VIEW", "CREATE OR REPLACE FORCE EDITIONABLE VIEW",
                                  "CREATE OR REPLACE\nFORCE NONEDITIONABLE VIEW"])
def test_a_force_view_is_read_as_the_view_it_is(head):
    parsed = parse_sources_detailed({"1.sql": EMP + head + " v (a) AS SELECT id FROM emp;\n"})
    view = next(o for o in parsed.objects if o.type.value == "view")
    assert (view.object_id, view.depends_on, parsed.unread) == ("view:legacy.v", ["table:legacy.emp"], ())
    assert "FORCE" not in view.source_code


def test_force_belongs_to_views_only():
    assert unread(EMP + "CREATE FORCE TABLE x (a NUMBER);") == [("CREATE FORCE", 2)]


# ================================================================== 3. a statement hidden by another one

@pytest.mark.parametrize("text, said", [
    ("CREATE TABLE a (x NUMBER); CREATE TABLE b (x NUMBER);", "line 1: PixelVyne cannot read table b as a statement of its own"),
    ("CREATE TABLE a (x NUMBER); CREATE TABLE a (x NUMBER, y NUMBER);", "line 1: PixelVyne cannot read table a as a statement of its own"),
    ("CREATE TABLE a (x NUMBER)\n\nCREATE TABLE b (x NUMBER);", 'line 3: another CREATE follows table a without a ";"'),
    ("CREATE VIEW v AS SELECT 1 x FROM dual\n" + F, 'line 2: another CREATE follows view v without a ";"'),
    ("CREATE SEQUENCE s\nCREATE TABLE b (x NUMBER);", 'line 2: another CREATE follows sequence s without a ";"'),
    ("CREATE TABLE a (x NUMBER)\nALTER TABLE a ADD CONSTRAINT c CHECK (x > 0);", 'line 2: ALTER TABLE follows table a without a ";"'),
    ("CREATE TABLE a (x NUMBER)\nINSERT INTO a VALUES (1);", 'line 2: INSERT follows table a without a ";"'),
    ("CREATE TABLE a (x NUMBER)\n@x.sql\nCOMMIT;", 'line 2: @ follows table a without a ";"'),
    ("CREATE TABLE a (x NUMBER)\nBEGIN\n  NULL;\nEND;\n/", 'line 2: anonymous block follows table a without a ";"'),
    ("CREATE TABLE a (x NUMBER);\nGRANT SELECT ON a TO bob\nALTER TABLE a ADD (y NUMBER);",
     'line 3: ALTER TABLE follows GRANT without a ";"'),
    ("CREATE TABLE a (x NUMBER)\nCOMMENT ON TABLE a IS 'x';", 'line 2: COMMENT ON TABLE follows table a without a ";"'),
    (F.replace("/\n", "") + "CREATE TABLE b (x NUMBER);", 'line 7: another CREATE follows function f without a "/"'),
    (F.replace("/\n", "") + "GRANT EXECUTE ON f TO bob;", 'line 7: GRANT follows function f without a "/"'),
    ("CREATE TYPE t AS OBJECT (a NUMBER);\n" + F, 'line 2: another CREATE follows CREATE TYPE without a "/"'),
])
def test_a_statement_read_as_part_of_another_refuses_the_upload(text, said):
    """To Oracle's tools both are one statement. Which part belongs to which is a guess, and the object in front
    could pass, so a warning is not enough (#68 refuses the same for routines and packages)."""
    assert said in refused(EMP + text) or said in refused(text)


def test_a_statement_of_its_own_on_a_shared_line_is_only_listed():
    assert unread(EMP + "INSERT INTO emp VALUES (1, 1); CREATE TABLE b (x NUMBER);") == [("INSERT", 2)]


@pytest.mark.parametrize("text", [
    "CREATE TABLE b (\nbegin DATE,\nexec NUMBER\n);", "ALTER TABLE emp\n  DROP COLUMN n;",
    "ALTER USER u\n  GRANT CONNECT THROUGH v;", "GRANT\n  ALTER USER, CREATE TABLE TO x;",
    "MERGE INTO emp USING dual ON (1 = 1) WHEN MATCHED THEN\nUPDATE SET n = 1\nDELETE WHERE n = 2;",
    "EXPLAIN PLAN FOR\nINSERT INTO emp VALUES (1, 1);", "ALTER TABLE emp DROP PRIMARY KEY CASCADE\nDROP INDEX;",
    "CREATE TRIGGER t AFTER\nCREATE ON SCHEMA\nBEGIN\n  NULL;\nEND;\n/",
    "CREATE TRIGGER t BEFORE\nCREATE OR ALTER ON SCHEMA\nBEGIN\n  NULL;\nEND;\n/",
    "CREATE TRIGGER t BEFORE INSERT ON emp\nBEGIN\nINSERT INTO emp VALUES (1, 1);\nDELETE FROM emp;\nEND;\n/",
    "CREATE FUNCTION g RETURN NUMBER IS\nBEGIN\n  EXECUTE IMMEDIATE '\nCREATE TABLE zz (a NUMBER)';"
    " /*\nCREATE TABLE y (a NUMBER); */\n  RETURN 1;\nEND;\n/",
])
def test_words_that_start_a_statement_may_stand_inside_one(text):
    assert len(list(source_statements(text))) == 1
    parse_sources_detailed({"1.sql": EMP + text + "\n"})


TRIGGER = "CREATE TRIGGER trg BEFORE INSERT ON emp FOR EACH ROW\nBEGIN\n  IF 1 = 1 THEN\n    NULL;\n  END IF;\nEND;\n"
NESTED = ("CREATE FUNCTION f RETURN NUMBER IS\n  FUNCTION g RETURN NUMBER;\n  FUNCTION g RETURN NUMBER IS\n  BEGIN\n    RETURN 1;\n"
          "  END;\nBEGIN\n  DELETE FROM emp;\n  UPDATE emp SET n = CASE WHEN n = 1 THEN 2 END;\n  RETURN g;\nEND f;\n")
PACKAGE = ("CREATE PACKAGE BODY p IS\n  PROCEDURE a IS\n  BEGIN\n    NULL;\n  END;\n  PROCEDURE b IS\n  BEGIN\n"
           "    CASE 1 WHEN 1 THEN NULL;\n    END CASE;\n    INSERT INTO emp VALUES (1, 1);\n  END;\nBEGIN\n  a;\nEND;\n")


@pytest.mark.parametrize("unit", [TRIGGER, NESTED, PACKAGE, "BEGIN\n  NULL;\nEND;\n"], ids=["trigger", "nested", "package", "block"])
@pytest.mark.parametrize("after, what", [
    ("INSERT INTO emp VALUES (1, 1);", "INSERT"), ("UPDATE emp SET n = 1;", "UPDATE"), ("SELECT 1 FROM dual;", "SELECT"),
    ("DECLARE\n  x NUMBER;\nBEGIN\n  NULL;\nEND;\n/", "anonymous block"), ("ALTER TABLE emp ADD (z NUMBER);", "ALTER TABLE"),
    ("COMMENT ON TABLE emp IS 'x';", "COMMENT ON TABLE"), ("CREATE TABLE b (x NUMBER);", "CREATE TABLE"), ("@x.sql", "@")])
def test_code_after_a_unit_without_its_slash_refuses_the_upload(unit, after, what):
    line = (EMP + unit).count("\n") + 1
    assert f"line {line}: {'another CREATE' if what == 'CREATE TABLE' else what} follows" in refused(EMP + unit + after + "\n")


SPEC = "CREATE PACKAGE p IS\n  PROCEDURE a;\n  PROCEDURE b;\nEND;\n"


def test_the_two_halves_of_a_package_need_no_slash_between_them():
    for text in (SPEC + PACKAGE, PACKAGE + SPEC, SPEC + "/\n" + PACKAGE):
        parsed = parse_sources_detailed({"1.sql": EMP + text})
        assert parsed.unread == () and "package:legacy.p" in {o.object_id for o in parsed.objects}
    assert "line 20: another CREATE" in refused(SPEC + PACKAGE + "/\n" + PACKAGE)
    assert "line 5: another CREATE follows package p" in refused(SPEC + PACKAGE.replace("BODY p", "BODY q"))
    assert "line 19: another CREATE follows package" in refused(SPEC + PACKAGE + SPEC)


@pytest.mark.parametrize("after", ["GRANT EXECUTE ON p TO bob;", "COMMIT;", "SHOW ERRORS"])
def test_what_changes_no_object_may_follow_a_package(after):
    text = EMP + PACKAGE + after + "\n"
    assert unread(text) == [(after.split()[0].strip(";"), 16)]
    assert "line 17: another CREATE follows package body p" in refused(text + F)
    assert "line 17: ALTER TABLE follows package body p" in refused(text + "ALTER TABLE emp ADD (z NUMBER);\n")


@pytest.mark.parametrize("unit", [TRIGGER, NESTED])
@pytest.mark.parametrize("after, what", [
    ("BEGIN\n  NULL;\nEND;\n/", "anonymous block"), ("EXEC f", "EXEC"), ("FROBNICATE x;", "FROBNICATE")])
def test_anything_after_a_finished_routine_without_its_slash_refuses_the_upload(unit, after, what):
    assert f"line {(EMP + unit).count(chr(10)) + 1}: {what} follows" in refused(EMP + unit + after + "\n")


def test_a_unit_with_its_slash_is_one_statement():
    compound = ("CREATE TRIGGER c FOR INSERT ON emp COMPOUND TRIGGER\n  BEFORE STATEMENT IS\n  BEGIN\n    NULL;\n  END BEFORE STATEMENT;\n"
                "  AFTER STATEMENT IS\n  BEGIN\n    DELETE FROM emp;\n  END AFTER STATEMENT;\nEND;\n")
    query = "CREATE VIEW w AS WITH FUNCTION g RETURN NUMBER IS\nBEGIN\n  RETURN 1;\nEND;\nSELECT g x FROM dual;\n"
    for unit in (TRIGGER, NESTED, PACKAGE, compound, query):
        assert len(list(source_statements(unit + "/\n"))) == 1, unit


def test_an_object_cut_short_is_listed():
    """The parser ends a view at a line that ends in a semicolon, also inside a string."""
    text = EMP + "CREATE VIEW v AS SELECT 'a;\nb' x FROM emp;\n"
    parsed = parse_sources_detailed({"1.sql": text})
    [found] = parsed.unread
    assert (found.what, found.lines, found.partly) == ("CREATE VIEW", (2,), True)
    [finding] = findings(text)
    assert "only in part" in finding.detail


def test_a_string_that_never_ends_refuses_the_upload():
    text = EMP + "COMMENT ON TABLE emp IS 'oops;\nCREATE TABLE b (x NUMBER);\n"
    assert "line 2: COMMENT ON TABLE: a string, quoted name or comment in it is never closed" in refused(text)


def test_a_comment_that_never_ends_refuses_the_upload():
    text = EMP + "/* CREATE TABLE b (x NUMBER);\n"
    assert "line 2: unclosed comment" in refused(text)


def test_a_text_that_never_ends_inside_a_read_object_refuses_the_upload_too():
    text = EMP + "CREATE VIEW v AS SELECT 'oops x FROM emp;\nGRANT SELECT ON v TO bob;\n"
    assert "line 2: CREATE VIEW: " in refused(text)


# ================================================================== 4. the findings

def test_each_finding_stands_on_the_statement_and_on_the_object_it_names():
    found = findings(EMP + F, "\nCREATE INDEX i ON legacy.emp (n);\nALTER TABLE \"EMP\" ADD CONSTRAINT c UNIQUE (n);\n"
                              "GRANT EXECUTE ON f TO bob;\nCOMMENT ON COLUMN emp.n IS 'x';\nCREATE TYPE t AS OBJECT (a NUMBER);\n/\n")
    assert [(f.object_id, f.source_file, f.line, f.text) for f in found] == [
        ("table:legacy.emp", "2.sql", 2, "CREATE INDEX i ON legacy.emp (n);"),
        ("table:legacy.emp", "2.sql", 3, 'ALTER TABLE "EMP" ADD CONSTRAINT c UNIQUE (n);'),
        ("function:legacy.f", "2.sql", 4, "GRANT EXECUTE ON f TO bob;"),
        ("table:legacy.emp", "2.sql", 5, "COMMENT ON COLUMN emp.n IS '...';"),
        ("table:legacy.emp", "2.sql", 6, "CREATE TYPE t AS OBJECT (a NUMBER);"),
    ]
    assert all(f.code is FindingCode.ANALYSIS_INCOMPLETE for f in found)
    assert "names no object" in found[-1].detail and "names no object" not in found[0].detail


def test_a_finding_without_an_object_of_its_own_stands_on_one_of_the_same_file():
    [found] = findings(F, EMP + "CREATE TYPE t AS OBJECT (a NUMBER);\n/\n")
    assert found.object_id == "table:legacy.emp"


def test_seed_data_and_grants_are_counted_once_for_each_table():
    rows = "".join(f"INSERT INTO emp VALUES ({i}, 0);\n" for i in range(500))
    [found] = findings(EMP + rows + "COMMIT;\n")
    assert found.line == 2 and "500 statements" in found.detail and len(found.detail) < 400


def test_no_finding_shows_a_password_or_a_row():
    found = findings(EMP + "CREATE USER u IDENTIFIED BY hunter2;\nCONNECT hr/hunter2@db\nDEFINE pw = hunter2\n"
                     "ALTER USER u IDENTIFIED BY \"hunter2\";\nINSERT INTO emp VALUES (77, 'hunter2');\n"
                     "CREATE DATABASE LINK l CONNECT TO u IDENTIFIED BY hunter2 USING 'x';\nEXEC p('hunter2')\n"
                     "@hr/hunter2@db\nHOST sqlplus hr/hunter2\nSET ROLE r IDENTIFIED BY hunter2;\n")
    assert len(found) == 10
    assert not any("hunter2" in f"{f.text}{f.detail}" or "77" in f.text for f in found)


def test_an_upload_of_statements_the_parser_does_not_read_is_refused_and_says_which():
    """There is no object to put a finding on, and a run of nothing would look like a success."""
    with pytest.raises(MigrationInputError, match=r"1\.sql line 2: CREATE TYPE.*1\.sql line 4: GRANT"):
        analyse([SourceFile.of("1.sql", "\nCREATE TYPE t AS OBJECT (a NUMBER);\n/\nGRANT x TO y;\n")])
    assert analyse([SourceFile.of("1.sql", "-- nothing here\n")]).parsed.objects == []


def test_the_findings_stop_nothing_and_a_ticket_still_points_at_its_own_object():
    """A ticket takes its line from the object's first finding; one about another statement is not it."""
    ddl = EMP + "\n\n\n\n\n\nGRANT EXECUTE ON bad TO bob;\n"
    result = run(files(ddl, routine("bad", "NULL;")), stages=FakeStages(fail={"function:legacy.bad"}))
    assert all(o.can_proceed for o in result.readiness.objects)
    [ticket] = [t for t in result.tickets if t.object_id == "function:legacy.bad"]
    entry = result.readiness.entry("function:legacy.bad")
    assert entry.line <= ticket.location.file_line <= entry.line + 3
    assert 8 not in ticket.route_reason.finding_lines
    passed(result, "table:legacy.emp")


# ================================================================== 5. the scanner

def test_statements_of_every_shape_are_told_apart():
    text = ("CREATE TABLE a (x VARCHAR2(9) DEFAULT ';'); -- one; two\n" + F +
            "CREATE VIEW w AS WITH FUNCTION g RETURN NUMBER IS BEGIN RETURN 1; END; SELECT g FROM dual;\n/\n"
            "INSERT INTO a VALUES (q'[it's; fine]');\n/\n"
            "SELECT 1\n/\nCREATE TRIGGER t BEFORE INSERT ON a BEGIN\n  comment := 1;\n  NULL;\nEND;\n/\nGRANT\nCREATE TABLE TO x;\n")
    assert [(s.line, s.end) for s in source_statements(text)] == [
        (1, 1), (2, 7), (9, 9), (11, 11), (13, 13), (15, 18), (20, 21)]


def test_windows_line_ends_change_nothing():
    text = EMP + F + "GRANT EXECUTE ON f TO bob;\n/\n/\n" + EMP.replace("emp", "dept")
    parsed = parse_sources_detailed({"1.sql": text.replace("\n", "\r\n")})
    assert [(u.what, u.lines) for u in parsed.unread] == [("GRANT", (9,))] and len(parsed.objects) == 3


# ================================================================== 6. the review of 5355325

CASES = {
    "initial value": "  a NUMBER := CASE WHEN p = 1 THEN 1 ELSE 2 END;\n",
    "nested": "  a NUMBER := CASE WHEN p = 1 THEN CASE p WHEN 1 THEN 3 END ELSE 2 END;\n",
    "cursor": "  CURSOR c IS SELECT CASE WHEN n = 1 THEN 2 END x FROM emp;\n",
    "local function": "  FUNCTION g(q NUMBER := CASE WHEN 1 = 1 THEN 1 END) RETURN NUMBER IS\n  BEGIN\n    RETURN q;\n  END;\n",
}


@pytest.mark.parametrize("word", ["col", "def", "run", "var", "start", "copy", "x"])
@pytest.mark.parametrize("declared", CASES.values(), ids=CASES)
@pytest.mark.parametrize("head", ["CREATE FUNCTION f(p NUMBER) RETURN NUMBER IS\n",
                                  "CREATE FUNCTION f(p NUMBER := CASE WHEN 1 = 1 THEN 1 END) RETURN NUMBER IS\n",
                                  "CREATE TRIGGER f BEFORE INSERT ON emp FOR EACH ROW DECLARE\n",
                                  "CREATE PACKAGE BODY f IS\n"], ids=["function", "default", "trigger", "package"])
def test_a_case_in_the_declarations_does_not_end_the_unit(head, declared, word):
    """The END of the CASE was taken for the end of the routine, and the next line for a SQL*Plus command, which
    is deleted: a declaration was lost."""
    unit = head + declared + f"  {word} NUMBER(1) := 1;\nBEGIN\n  NULL;\nEND;\n"
    parsed = parse_sources_detailed({"1.sql": EMP + unit + "/\n"})
    assert parsed.unread == ()
    assert next(o for o in parsed.objects if o.name == "f").source_code == unit.strip()


@pytest.mark.parametrize("line", ["col NUMBER;", "SHOW ERRORS", "SET DEFINE OFF", "COMMIT;", "run"])
def test_no_line_is_taken_out_after_a_unit_without_its_slash(line):
    """Where only the scanner's own reading says that the unit is over, the upload is refused."""
    text = F.replace("/\n", "") + line + "\n"
    assert "line 7: " in refused(text)
    assert line in scan(text)[1]


@pytest.mark.parametrize("command", ["REM -------", "PROMPT ---- tables -", "SET UNDERLINE -", "REM a -\nREM b -"])
def test_a_statement_after_a_command_that_ends_in_a_dash_is_read_and_the_command_is_listed(command):
    """To SQL*Plus the dash makes the next line part of the command. That is seldom meant."""
    line = 2 + command.count("\n")
    for after, objects in (("CREATE TABLE b (x NUMBER);", 2), ("ALTER TABLE emp ADD CONSTRAINT c CHECK (n > 0);", 1)):
        text = EMP + command + "\n" + after + "\n"
        parsed = parse_sources_detailed({"1.sql": text})
        assert len(parsed.objects) == objects
        assert (command.split()[0], line) in unread(text)
        assert any(f.line == line and "ends in a dash" in f.detail for f in findings(text))
    assert unread(EMP + command + "\nREM\n" + F) == []


@pytest.mark.parametrize("command", ["REM ----", "PROMPT -", "SET UNDERLINE -"])
@pytest.mark.parametrize("after, names, listed", [
    ("/* staff */ CREATE TABLE b (x NUMBER);\n", ["emp", "b"], True),
    ("  /* a */ /* b */ CREATE TABLE b (x NUMBER);\n", ["emp", "b"], True),
    ("/* it's old:\nCREATE TABLE old (x NUMBER);\n*/\nCREATE TABLE b (x NUMBER);\n", ["emp", "b"], True),
    ("/* staff */\nCREATE TABLE b (x NUMBER);\n", ["emp", "b"], False),
    ("-- staff\nCREATE TABLE b (x NUMBER);\n", ["emp", "b"], False),
    ("\nCREATE TABLE b (x NUMBER);\n", ["emp", "b"], False),
    (" \t\r\nCREATE TABLE b (x NUMBER);\n", ["emp", "b"], False),
    ("/\nCREATE TABLE b (x NUMBER);\n", ["emp", "b"], False),
])
def test_a_comment_or_blank_line_after_a_dash_is_not_taken_out(command, after, names, listed):
    """A comment is never cut in two, and a line that holds nothing gives no warning."""
    text = EMP + command + "\n" + after
    assert sorted(o.name for o in parse_sources_detailed({"1.sql": text}).objects) == sorted(names)
    assert unread(text) == ([(command.split()[0], 2)] if listed else [])


@pytest.mark.parametrize("command", ["REM ----", "PROMPT -", "SET UNDERLINE -"])
@pytest.mark.parametrize("after", ["EXPLAIN PLAN FOR SELECT 1 FROM dual;", "FLASHBACK TABLE emp TO BEFORE DROP;",
                                   "NOAUDIT SELECT ON emp;", "ADMINISTER KEY MANAGEMENT SET KEY;", "some_new_word emp;"])
def test_no_text_after_a_dash_is_lost_without_a_word(command, after):
    """Also a word this module does not know: it is not read, and the command says so."""
    text = EMP + command + "\n" + after + "\n"
    assert (command.split()[0], 2) in unread(text)
    assert any(f.line == 2 and "ends in a dash" in f.detail for f in findings(text))


@pytest.mark.parametrize("text", [
    "COLUMN n -\n  FORMAT 999 -\n  HEADING 'N'\n", "TTITLE LEFT 'a' -\n  'b' -\n  SKIP 2\n", "PROMPT ---\n=====\n",
    "SET PAGESIZE 0 -\nLINESIZE 200\n"])
def test_the_known_rest_of_a_command_gives_no_warning(text):
    assert unread(EMP + text) == []


@pytest.mark.parametrize("text, lost", [
    (EMP + "SET ECHO OFF; ALTER TABLE emp ADD (z NUMBER);\n", [("ALTER TABLE", 2)]),
    (EMP + "SET SQLPROMPT 'a;b'\n", []),
    (EMP + "COMMIT\nALTER TABLE emp ADD (z NUMBER);\n", [("ALTER TABLE", 3)]),
    (EMP + "COMMIT nonsense;\n", [("COMMIT", 2)]),
    (EMP + "ROLLBACK TO SAVEPOINT a;\nSAVEPOINT b;\nSET TRANSACTION READ ONLY;\nCOMMIT COMMENT 'x';\n", []),
    ("\ufeff" + EMP, []),
])
def test_what_shares_a_line_is_listed(text, lost):
    assert unread(text) == lost


@pytest.mark.parametrize("text, said", [
    (F.replace("END;\n/", "END; INSERT INTO emp VALUES (1, 1);\n/"), "line 6: INSERT follows function f"),
    ("CREATE FUNCTION g RETURN NUMBER IS BEGIN RETURN 1; END; CREATE TABLE q (x NUMBER);\n", "line 1: another CREATE follows function g"),
    (PACKAGE + "EXEC a\n", "line 15: EXEC follows package body p"),
    (PACKAGE + "BEGIN\n  p.a;\nEND;\n/\n", "line 15: anonymous block follows package body p"),
    ("CREATE PACKAGE p IS\n  PROCEDURE a;\nEND;\nEXEC p.a\n", "line 4: EXEC follows package p"),
    ("CREATE TRIGGER c FOR INSERT ON emp COMPOUND TRIGGER\n  AFTER STATEMENT IS\n  BEGIN\n    NULL;\n  END AFTER STATEMENT;\n"
     "END;\nBEGIN\n  NULL;\nEND;\n/\n", "line 7: anonymous block follows trigger c"),
])
def test_what_follows_a_unit_on_its_line_or_without_a_slash_refuses_the_upload(text, said):
    assert said in refused(text)


def test_a_file_with_old_mac_line_ends_is_read():
    """Without a line feed the first REM took the whole file, and it came out empty without a word."""
    parsed = parse_sources_detailed({"1.sql": ("REM all\n" + EMP + F + "GRANT SELECT ON emp TO x;\n").replace("\n", "\r")})
    assert len(parsed.objects) == 2 and [(u.what, u.lines) for u in parsed.unread] == [("GRANT", (10,))]


def test_a_create_after_a_command_on_the_same_line_is_read():
    parsed = parse_sources_detailed({"1.sql": "SET ECHO OFF; CREATE TABLE b (x NUMBER);\n"})
    assert [o.object_id for o in parsed.objects] == ["table:legacy.b"] and parsed.unread == ()


def test_a_large_upload_is_scanned_in_time():
    import time

    text = "".join(f"CREATE TABLE t{i} (a NUMBER, b VARCHAR2(10) DEFAULT 'x;y');\n" for i in range(20000)) + F * 2000
    start = time.perf_counter()
    assert len(list(source_statements(text))) == 22000
    assert time.perf_counter() - start < 5


def test_the_sample_reports_its_seed_data_and_nothing_else():
    files = sorted((Path(__file__).parents[2] / "samples" / "oracle").glob("*.sql"))
    unread_ = parse_sources_detailed({p.name: p.read_text() for p in files}).unread
    assert {u.what for u in unread_} == {"INSERT"}


# ================================================================== SQL without its semicolon, and any statement after it

NEXT = "CREATE TABLE z (b NUMBER);\n"


@pytest.mark.parametrize("before", [
    "CREATE TABLE t (a NUMBER)", "CREATE VIEW v AS SELECT 1 a FROM dual", "CREATE SEQUENCE s\nSTART WITH 1",
    "CREATE VIEW v AS WITH q AS (SELECT 1 a FROM dual) SELECT a FROM q", "CREATE INDEX i ON t (a)", "ALTER TABLE x ADD a NUMBER",
    "INSERT INTO t VALUES (1)", "UPDATE t SET a = 1", "GRANT SELECT ON a TO b", "COMMENT ON TABLE t IS 'x'", "ALTER USER u LOCK",
    "EXPLAIN PLAN FOR SELECT 1 FROM dual", "AUDIT SELECT ON t", "CREATE VIEW v AS SELECT 1 a FROM t WITH CHECK OPTION",
    "CREATE TYPE ty AS OBJECT (a NUMBER)",
])
@pytest.mark.parametrize("after", [
    "UPDATE t SET a = 1;", "SELECT 1 FROM dual;", "WITH q AS (SELECT 1 a FROM dual) SELECT a FROM q;", "RENAME t TO u;", "CALL p();",
    "LOCK TABLE t IN SHARE MODE;", "PURGE RECYCLEBIN;", "ANALYZE TABLE t COMPUTE STATISTICS;", "DELETE t;", "DELETE t WHERE a = 1;",
    "INSERT ALL INTO t VALUES (1) SELECT 1 FROM dual;", "SHOW ERRORS", "SET DEFINE OFF", "PROMPT it's", "REM don't", "SPOOL x.log",
    "WHENEVER SQLERROR EXIT 1", "SAVEPOINT a;", "SET ROLE x;", "SET CONSTRAINTS ALL DEFERRED;", "NOAUDIT SELECT ON t;",
    "EXPLAIN PLAN FOR SELECT 1 FROM dual;", "FLASHBACK TABLE t TO BEFORE DROP;", "COMMIT", "DROP MATERIALIZED VIEW m;",
    "ALTER SYSTEM SET a = 1;", "DEFINE x = 1", "COLUMN a FORMAT a10", "EXEC p", "@x.sql", "START x.sql", "HOST ls", "!ls",
])
def test_any_statement_after_sql_without_its_semicolon_refuses_the_upload(before, after):
    assert f"line {before.count(chr(10)) + 2}: " in refused(f"{before}\n{after}\n{NEXT}")


@pytest.mark.parametrize("lines", [
    "PROMPT it's ready\nCREATE SEQUENCE s;\nPROMPT that's all\n", "REM don't\nCREATE TABLE z (a NUMBER);\nREM can't\n",
    "REM don't\nCREATE TABLE z (a VARCHAR2(9) DEFAULT 'x');\nREM can't\n", "PROMPT a /* b\nCREATE TABLE z (a NUMBER);\n/* note */\n",
])
def test_a_command_with_an_open_quote_hides_no_object_behind_sql_without_its_semicolon(lines):
    assert "line 2: " in refused("CREATE TABLE t (a NUMBER)\n" + lines)


@pytest.mark.parametrize("statement", [
    "CREATE VIEW v AS\nSELECT a,\n  show,\n  prompt,\n  comment\nFROM t\nORDER BY a\nDESC;",
    "CREATE VIEW v AS\nSELECT a\n show FROM t\nrem\nWHERE rem.a = 1;", "CREATE VIEW v AS SELECT * FROM t\nWITH READ ONLY;",
    "CREATE VIEW v (a)\nAS\n/* x */\nSELECT 1 FROM dual\nUNION ALL -- y\nSELECT 2 FROM dual\nMINUS\nSELECT 3 FROM dual;",
    "CREATE VIEW v AS SELECT * FROM t\nWITH CHECK OPTION;", "CREATE TABLE t AS\nWITH q AS (SELECT 1 a FROM dual),\nr (b) AS (\n"
    "SELECT 2 FROM dual)\nSEARCH DEPTH FIRST BY b SET o\nSELECT * FROM q;", "SELECT * FROM t FOR\nUPDATE OF a\nNOWAIT;",
    "ALTER TABLE t\nDROP PARTITION p\nUPDATE GLOBAL INDEXES;", "ALTER TABLE t\nTRUNCATE PARTITION p\nUPDATE INDEXES;",
    "AUDIT SELECT ON t\nWHENEVER SUCCESSFUL;", "AUDIT SELECT ON t\nWHENEVER NOT SUCCESSFUL;", "SELECT a FROM t\ncompute\nWHERE a = 1;",
    "SELECT * FROM t\nFOR\nUPDATE;", "MERGE INTO t USING u ON (t.a = u.a)\nWHEN MATCHED THEN\nUPDATE\nSET b = 1\nDELETE\nWHERE b = 2\n"
    "WHEN NOT MATCHED THEN\nINSERT (a)\nVALUES (1);", "CREATE TABLE t (a NUMBER)\nPARTITION BY HASH (a)\nPARTITIONS 4\nSTORE IN (x, y)\n"
    "COLUMN STORE COMPRESS;", "CREATE INDEX i ON t (a)\nCOMPUTE STATISTICS;", "ANALYZE TABLE t\nCOMPUTE STATISTICS;",
    "ANALYZE TABLE t\nDELETE STATISTICS;", "ALTER TABLE t\nRENAME TO u;", "ALTER TABLE t ADD\nshow NUMBER;",
    "ALTER TABLE t\nSET UNUSED\nCOLUMN a;", "UPDATE t\nSET echo = 1,\ntiming = 2\nWHERE a = 1;",
    "CREATE GLOBAL TEMPORARY TABLE g (a NUMBER)\nON COMMIT\nDELETE ROWS;",
    "ALTER TABLE t ADD FOREIGN KEY (a) REFERENCES u ON DELETE\nCASCADE;",
    "ALTER TABLE t ADD FOREIGN KEY (a) REFERENCES u ON DELETE\nSET NULL;", "CREATE MATERIALIZED VIEW m\nREFRESH COMPLETE\n"
    "START WITH SYSDATE\nNEXT SYSDATE + 1\nWITH PRIMARY KEY\nAS\nSELECT 1 FROM dual;", "INSERT INTO t\nSELECT 1 FROM dual;",
    "CREATE MATERIALIZED VIEW LOG ON t\nWITH ROWID\nPURGE IMMEDIATE;", "INSERT ALL\nINTO t VALUES (1)\nSELECT 1 FROM dual;",
    "INSERT INTO t (a)\nWITH q AS (SELECT 1 a FROM dual)\nSELECT a FROM q;", "DROP TABLE t\nPURGE;", "TRUNCATE TABLE t\nDROP STORAGE;",
    "ALTER DATABASE\nRENAME GLOBAL_NAME TO a.b;", "ALTER SYSTEM\nSET open_cursors = 9;", "ALTER SESSION\nSET nls_date_format = 'x';",
    "SELECT level FROM t\nSTART WITH a = 1\nCONNECT BY PRIOR a = b;", "SELECT a FROM t\nSTART\nWITH a = 1\nCONNECT\nBY PRIOR a = b;",
    "ALTER USER u\nGRANT CONNECT THROUGH x;", "AUDIT SELECT,\nINSERT,\nUPDATE\nON t\nBY ACCESS;",
    "GRANT SELECT,\nUPDATE,\nDELETE\nON t\nTO u;",
    "REVOKE\nUPDATE\nON t FROM u;", "EXPLAIN PLAN FOR\nUPDATE t SET a = 1;", "CREATE TYPE ty AS OBJECT (a NUMBER)\nNOT FINAL;\n/",
    "EXPLAIN PLAN\nSET STATEMENT_ID = 'x'\nFOR\nINSERT INTO t\nSELECT 1 FROM dual;",
    "CREATE DATABASE LINK l\nCONNECT TO u IDENTIFIED BY p;",
    "SELECT a FROM t\nWHERE a IN\n(\nSELECT 1 FROM dual)\nINTERSECT\nSELECT 2 FROM dual;", "DELETE t\nWHERE a = 1;", "DELETE\nFROM t;",
    "SELECT x FROM t\nPIVOT (SUM(a) FOR b IN (1))\nORDER BY 1\nFETCH FIRST 5 ROWS\nWITH TIES;", "LOCK TABLE t IN\nSHARE MODE;",
    "WITH FUNCTION f RETURN NUMBER IS\nBEGIN\n RETURN 1;\nEND;\nSELECT f FROM dual\n/", "COMMENT ON TABLE t IS\n'x';",
    "CALL f(1)\nINTO :x;",
    "CREATE TABLE t AS SELECT 1 a FROM dual\nUNION ALL\n(SELECT 2 FROM dual)\nUNION\nSELECT 3 FROM dual;",
])
def test_these_words_at_the_start_of_a_line_belong_to_their_statement(statement):
    statements = [s for s in source_statements(statement + "\n" + NEXT)]
    assert [s.line for s in statements] == [1, statement.count("\n") + 2] and not any(s.behind for s in statements)


def test_a_block_after_a_type_specification_without_its_slash_is_listed():
    assert "anonymous block follows" in refused("CREATE TYPE ty AS OBJECT (a NUMBER);\nBEGIN\n  NULL;\nEND;\n/\n" + NEXT)
