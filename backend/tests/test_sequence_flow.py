"""Code that keeps a sequence number and passes it on, and SQL that is only known when it runs, stop for a person.

Oracle and PostgreSQL can differ on such a number only when a row of another table already has it, which no test of
the object, of the sequence or of one table shows. So the object must never end passed, on any path.
"""

from __future__ import annotations

import pytest

from app.contracts import SourceFile
from app.orchestration.pipeline import analyse
from app.schema.active import schema_map_in_use

TABLES = """CREATE TABLE a (id NUMBER, n NUMBER);
CREATE TABLE b (id NUMBER, a_id NUMBER);
CREATE TABLE c (id NUMBER GENERATED ALWAYS AS IDENTITY, n NUMBER);
CREATE TABLE d (id NUMBER DEFAULT s.NEXTVAL, n NUMBER);
CREATE TABLE e (id NUMBER DEFAULT s.NEXTVAL, n NUMBER DEFAULT s.NEXTVAL, m NUMBER);
CREATE SEQUENCE s;
CREATE SEQUENCE s2;
"""
F = "CREATE FUNCTION f(x NUMBER) RETURN NUMBER IS BEGIN INSERT INTO b (id) VALUES (x); RETURN x; END;\n/\n"
CASE = "CASE WHEN v = 1 THEN 1 ELSE 2 END"
PROC = "CREATE OR REPLACE PROCEDURE p(o OUT NUMBER) IS\n v NUMBER; r SYS_REFCURSOR;\nBEGIN\n%s\nEND;\n/\n"
TRIGGER = "CREATE OR REPLACE TRIGGER g BEFORE INSERT ON a FOR EACH ROW\nBEGIN\n%s\nEND;\n/\n"
ROW = "INSERT INTO a (id, n) VALUES (s.NEXTVAL, 1)"


def _found(*code: str) -> dict[str, str]:
    """{object: the finding that stops it} for these two features."""
    with schema_map_in_use({"legacy": "public"}):
        analysis = analyse([SourceFile.of("a.sql", TABLES + "".join(code))])
    found = {f.object_id.split(".")[-1]: f.detail for f in analysis.readiness.findings
             if f.detail.startswith(("SEQUENCE_PASSED_ON", "DYNAMIC_SQL", "SYSTEM_PACKAGE"))}
    assert all(analysis.routes[o].value == "review" for o in analysis.routes if o.split(".")[-1] in found)
    return found


@pytest.mark.parametrize("body", [
    "v := s.NEXTVAL; INSERT INTO b (id) VALUES (v);", "SELECT s.NEXTVAL INTO v FROM dual;",
    'SELECT "S"."NEXTVAL" INTO v FROM dual;', "SELECT s . nextval INTO v FROM dual;",
    "IF v = 1 THEN v := legacy.s.NEXTVAL; END IF;", "o := s.NEXTVAL * 10;", "q(s.NEXTVAL);",
    f"{ROW}; INSERT INTO b (a_id) VALUES (s.CURRVAL);",
    f"{ROW} RETURNING id INTO v;", f"{ROW} RETURNING n, id INTO v, o;",
    "IF v = 1 THEN\n INSERT INTO a (id) VALUES (s.NEXTVAL) RETURN id INTO v; END IF;",
    "INSERT INTO c (n) VALUES (1) RETURNING id INTO o;", "INSERT INTO d (n) VALUES (1) RETURNING id INTO o;",
    "UPDATE a SET id = s.NEXTVAL RETURNING id INTO v;",
    "INSERT ALL INTO a (id) VALUES (s.NEXTVAL) INTO b (a_id) VALUES (s2.NEXTVAL) SELECT 1 FROM dual;",
    f"INSERT INTO a (id, n) VALUES (s.NEXTVAL, {CASE}) RETURNING id INTO v;",
    f"UPDATE a SET id = s.NEXTVAL, n = {CASE} RETURNING id INTO v;",
    "UPDATE a SET id = NVL(id, s.NEXTVAL) RETURNING id INTO v;", "UPDATE a SET (id) = (SELECT s.NEXTVAL FROM dual) RETURNING id INTO v;",
    "INSERT INTO a (id) VALUES (s.NEXTVAL) RETURNING(id) INTO v;", f"{ROW} RETURNING n INTO v;",
    f"INSERT INTO c (n) VALUES ({CASE}) RETURNING(id) INTO o;",
    "INSERT INTO a (id) VALUES (f(s.NEXTVAL));", "INSERT INTO a (id) VALUES (NVL(pk.f(1, s.NEXTVAL), 1));",
    "INSERT INTO a (id) VALUES (\"nvl\"(s.NEXTVAL, 1));",
    "INSERT INTO a (id) VALUES (f(x => (s.NEXTVAL)));",
])
def test_a_routine_that_keeps_a_sequence_number_stops(body):
    assert "a sequence number is kept or passed on" in _found(PROC % body)["p"]


@pytest.mark.parametrize("body", [
    f"{ROW};", f"IF v = 1 THEN {ROW}; END IF;", "INSERT INTO a (id, n) SELECT s.NEXTVAL, id FROM b;", "UPDATE a SET id = s.NEXTVAL;",
    "INSERT INTO a (id) VALUES (NVL(UPPER(s.NEXTVAL), 0));", "INSERT INTO a (id, n) VALUES (s.NEXTVAL, s2.NEXTVAL);",
    f"{ROW}; {ROW};", "INSERT INTO e (id, m) VALUES (1, 2);", "INSERT INTO e VALUES (1, 2, 3);",
    "INSERT INTO e (id, n) VALUES (s.NEXTVAL, 1);",
    "INSERT INTO a (id, n) VALUES (s.NEXTVAL, f(1));", "UPDATE a SET n = 2 RETURNING id INTO v;", "v := 1; -- s.NEXTVAL",
    "DBMS_OUTPUT.PUT_LINE('s.NEXTVAL');",
    "MERGE INTO a USING b ON (a.id = b.id) WHEN NOT MATCHED THEN INSERT (id, n) VALUES (s.NEXTVAL, 1);",
    "OPEN r FOR SELECT id FROM a;",
])
def test_a_number_that_goes_straight_into_its_column_does_not_stop(body):
    assert _found(PROC % body) == {}


@pytest.mark.parametrize("body", [
    "INSERT INTO a (id, n) VALUES (s.NEXTVAL, s.NEXTVAL);", 'INSERT INTO a (id, n) VALUES (legacy.s.NEXTVAL, "S".NEXTVAL);',
    "INSERT INTO a (id, n) SELECT s.NEXTVAL, s.NEXTVAL FROM b;", "UPDATE a SET id = s.NEXTVAL, n = s.NEXTVAL;",
    "MERGE INTO a USING b ON (a.id = b.id) WHEN NOT MATCHED THEN INSERT (id, n) VALUES (s.NEXTVAL, s.NEXTVAL);",
    "INSERT INTO e (m) VALUES (1);", "INSERT INTO e (id, m) VALUES (s.NEXTVAL, 1);", "INSERT INTO e VALUES (DEFAULT, DEFAULT, 1);",
    "INSERT INTO d (n) VALUES (s.NEXTVAL);",
])
def test_one_sequence_twice_in_a_statement_stops(body):
    """Oracle gives the row one number, PostgreSQL two, and the comparison leaves both columns out."""
    assert "s.NEXTVAL is used more than once in one statement" in _found(PROC % body)["p"]


@pytest.mark.parametrize("body, stops", [
    ("IF :NEW.id IS NULL THEN :NEW.id := s.NEXTVAL; END IF;", False), ("SELECT s.NEXTVAL INTO :NEW.id FROM dual;", False),
    (":NEW.id := NVL(:NEW.id, s.NEXTVAL);", False), (":NEW.id := s.NEXTVAL; :NEW.n := :NEW.n + 1;", False),
    (":NEW.id := s.NEXTVAL; :NEW.n := s.NEXTVAL;", False), ("SELECT s.NEXTVAL, s.NEXTVAL INTO :NEW.id, :NEW.n FROM dual;", True),
    (":NEW.id := f(s.NEXTVAL);", True), (":NEW.id := s.NEXTVAL; :NEW.id := :NEW.id - 900;", True),
    (":NEW.id := s.NEXTVAL; INSERT INTO b (a_id) VALUES (:NEW.id);", True),
])
def test_a_trigger_that_passes_its_number_on_stops(body, stops):
    assert ("g" in _found(TRIGGER % body)) is stops


@pytest.mark.parametrize("filled_by", [PROC % f"{ROW};", PROC % "v := s.NEXTVAL; INSERT INTO a (id) VALUES (v);"])
@pytest.mark.parametrize("header, name", [("", "NEW"), ("REFERENCING NEW AS x ", "x"), ("REFERENCING OLD AS o NEW x ", "x")])
def test_another_trigger_that_reads_the_number_stops(filled_by, header, name):
    other = (f"CREATE TRIGGER g2 AFTER INSERT ON a {header}FOR EACH ROW BEGIN INSERT INTO b (a_id) VALUES (:{name}.id); END;\n/\n")
    assert ":NEW.id" in _found(filled_by, other)["g2"]
    assert "g2" not in _found(filled_by, other.replace(f"{name}.id", f"{name}.n"))


@pytest.mark.parametrize("condition, stops", [("NEW.id > 5", True), ("NEW.id IS NULL", False), ("NEW.n > 5", False)])
def test_a_trigger_that_runs_only_for_some_numbers_stops(condition, stops):
    other = f"CREATE TRIGGER g2 BEFORE INSERT ON a FOR EACH ROW WHEN ({condition}) BEGIN :NEW.n := 1; END;\n/\n"
    assert ("g2" in _found(PROC % f"{ROW};", other)) is stops


def test_returning_a_column_that_a_trigger_fills_stops():
    assert "RETURNING id" in _found(TRIGGER % ":NEW.id := s.NEXTVAL;", PROC % "INSERT INTO a (n) VALUES (1) RETURNING id INTO v;")["p"]


VERSION = "CREATE TRIGGER g BEFORE %s ON a FOR EACH ROW %s END;\n/\n"


@pytest.mark.parametrize("trigger", ["BEGIN :NEW.n := s.NEXTVAL;", "DECLARE w NUMBER; BEGIN w := s.NEXTVAL; :NEW.n := w;"])
@pytest.mark.parametrize("event, stops", [("UPDATE", True), ("INSERT OR UPDATE OF id", True), ("INSERT", False)])
def test_an_update_that_returns_what_its_trigger_fills_stops(trigger, event, stops):
    """Another column, or one that only an INSERT fills, still holds what it held before."""
    update = PROC % "UPDATE a SET id = 1 RETURNING n INTO v; INSERT INTO b (id) VALUES (v);"
    assert ("p" in _found(VERSION % (event, trigger), update)) is stops
    assert "p" not in _found(VERSION % (event, trigger), update.replace("RETURNING n", "RETURNING id"))


@pytest.mark.parametrize("body, stops", [
    ("UPDATE d SET id = DEFAULT RETURNING id INTO v;", True), ("UPDATE legacy.d t SET t.id = DEFAULT RETURNING(t.id) INTO v;", True),
    ("UPDATE d SET id = DEFAULT, n = s.NEXTVAL;", True), ("UPDATE e SET id = DEFAULT, n = DEFAULT;", True),
    ("UPDATE d SET id = DEFAULT;", False), ("UPDATE d SET n = DEFAULT RETURNING id INTO v;", False),
    ("UPDATE d SET id = DEFAULT, n = s2.NEXTVAL;", False), ("UPDATE e SET id = DEFAULT, n = 1;", False),
])
def test_an_update_to_a_default_that_draws_a_number(body, stops):
    assert ("p" in _found(PROC % body)) is stops


@pytest.mark.parametrize("body", [
    "OPEN r FOR 'SELECT id FROM a';", "OPEN r FOR v;", "OPEN r FOR 'SELECT ' || v USING v;", "EXECUTE IMMEDIATE v;",
    "DBMS_UTILITY.EXEC_DDL_STATEMENT('DROP TABLE a');", "SYS.\"DBMS_UTILITY\".\"EXEC_DDL_STATEMENT\"(v);",
])
def test_sql_that_is_only_known_when_it_runs_stops(body):
    assert "p" in _found(PROC % body)


@pytest.mark.parametrize("body", ["RETURN s.NEXTVAL;", "OPEN r FOR v; RETURN 1;"])
def test_what_uses_the_stopped_object_never_passes(body):
    """The whole engine with stages that pass everything they are given."""
    from tests.test_pipeline_engine import FakeStages, run, statuses

    files = {"a.sql": TABLES + f"CREATE FUNCTION f RETURN NUMBER IS v NUMBER; r SYS_REFCURSOR; BEGIN {body} END;\n/\n"
             "CREATE PROCEDURE p IS BEGIN INSERT INTO b (id) VALUES (f); END;\n/\n"
             "CREATE PROCEDURE alone IS BEGIN DELETE FROM b; END;\n/\n"}
    from app.contracts import ConversionResult, ConversionTool
    from app.migration.features import Handling, detect_features

    class Routing(FakeStages):
        def convert(self, obj, feedback=None, *, context=None, run_id=None):
            report = detect_features(obj.source_code)
            if report.handling is not Handling.REVIEW:
                return super().convert(obj, feedback, context=context, run_id=run_id)
            return ConversionResult(object_id=obj.object_id, version=1, tool=ConversionTool.SQLGLOT, target_code="",
                                    compiled_ok=False, compile_error=report.review_reason(), needs_review=True,
                                    failure_code="review_required")

    with schema_map_in_use({"legacy": "public"}):
        got = statuses(run(files, stages=Routing()))
    assert got["function:legacy.f"] == "needs_human" and got["procedure:legacy.p"] == "not_converted"
    assert got["procedure:legacy.alone"] == "passed"


@pytest.mark.parametrize("change, body, stops", [
    ("MODIFY id DEFAULT s.NEXTVAL", "INSERT INTO a (n) VALUES (1) RETURNING id INTO v;", True),
    ("ADD (z NUMBER DEFAULT s.NEXTVAL)", "INSERT INTO a (id) VALUES (s.NEXTVAL);", True),
    ("ADD (z NUMBER DEFAULT 1)", "INSERT INTO a (id) VALUES (s.NEXTVAL);", False),
])
def test_a_default_that_alter_table_gives_counts_too(change, body, stops):
    assert ("p" in _found(f"ALTER TABLE a {change};\n", PROC % body)) is stops
