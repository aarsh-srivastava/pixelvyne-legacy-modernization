"""q(1) outside package p is not p.q: Oracle refuses it (PLS-00201) unless something else is called q.

On 34a6229 the rules converted such a call as if q were known, so the caller could pass."""

from __future__ import annotations

import pytest

from app.contracts import SourceFile
from app.orchestration.pipeline import analyse
from tests.test_pipeline_engine import run, statuses

TABLES = "CREATE TABLE t (id NUMBER, amount NUMBER, col NUMBER);\n"
PACKAGES = """CREATE PACKAGE p AS
  FUNCTION q (a NUMBER) RETURN NUMBER;
  FUNCTION now RETURN NUMBER;
  FUNCTION opt (a NUMBER := 1, b NUMBER DEFAULT 2) RETURN NUMBER;
  FUNCTION col RETURN NUMBER;
  PROCEDURE act;
  PROCEDURE act2 (a NUMBER);
END p;
/
CREATE PACKAGE BODY p AS
  FUNCTION hidden RETURN NUMBER IS BEGIN RETURN 1; END hidden;
  FUNCTION q (a NUMBER) RETURN NUMBER IS BEGIN RETURN a; END q;
  FUNCTION now RETURN NUMBER IS BEGIN RETURN 1; END now;
  FUNCTION opt (a NUMBER := 1, b NUMBER DEFAULT 2) RETURN NUMBER IS BEGIN RETURN a; END opt;
  FUNCTION col RETURN NUMBER IS BEGIN RETURN 1; END col;
  PROCEDURE act IS BEGIN NULL; END act;
  PROCEDURE act2 (a NUMBER) IS BEGIN act; act2(q(now)); END act2;
END p;
/
"""
CALLS = ["v := q(1);", "v := Q (1);", 'v := "Q"(1);', "v := legacy.q(1);", 'v := "LEGACY" . q(1);', "v := now;", "v := now();",
         "v := 1 + now;", "v := opt;", "v := hidden;", "act;", "act2(1);", "IF now > 1 THEN NULL; END IF;", "act2(a => 1);",
         "SELECT q(id) INTO v FROM t;", "SELECT now INTO v FROM t;", "SELECT id, now FROM (SELECT id FROM t);",
         "SELECT id INTO v FROM t WHERE amount = q(1);", "UPDATE t SET amount = now;", "INSERT INTO t (id) VALUES (q(1));",
         "v := col;", "IF v = 1 THEN act; ELSE act; END IF;", "v := CASE WHEN (now IS NOT NULL) THEN 1 END;",
         "RETURN now;", "v := NVL(now, 1);", "FOR i IN 1..now LOOP NULL; END LOOP;"]
NOT_CALLS = ["v := p.q(1);", "v := legacy.p.q(1);", "p.act;", "SELECT col INTO v FROM t;", "SELECT amount now INTO v FROM t ORDER BY now;",
             "SELECT SUM(amount) AS now INTO v FROM t HAVING SUM(amount) > 1 ORDER BY now;", "SELECT now.id INTO v FROM t now;",
             "UPDATE t SET col = 1 WHERE col = 2;", "INSERT INTO t (id, col) VALUES (1, 2);", "v := 1; -- now q(1)",
             "SELECT 'q(1) now' INTO w FROM t;", "WITH now AS (SELECT id FROM t) SELECT COUNT(*) INTO v FROM now;",
             "DECLARE now NUMBER; BEGIN now := 1; v := now; END;", "FOR now IN 1..2 LOOP v := now; END LOOP;",
             "<<now>> LOOP EXIT now; END LOOP now;"]


def procedure(statement: str, declare: str = "") -> str:
    return f"CREATE PROCEDURE x IS v NUMBER; w VARCHAR2(9); {declare}\nBEGIN\n  {statement}\nEND x;\n/\n"


def found(code: str, more: str = "", object_id: str = "procedure:legacy.x") -> list:
    readiness = analyse([SourceFile.of("a.sql", TABLES + PACKAGES + more + code)]).readiness
    return [f for f in readiness.findings_for(object_id) if f.detail.startswith("UNQUALIFIED_MEMBER_CALL")]


@pytest.mark.parametrize("statement", CALLS)
def test_a_call_by_the_bare_name_needs_a_person(statement):
    hits = found(procedure(statement))
    assert hits and hits[0].severity.value == "review_required" and hits[0].line is not None
    assert "only inside package p" in hits[0].detail and "PLS-00201" in hits[0].detail
    text = TABLES + PACKAGES + procedure(statement)
    assert analyse([SourceFile.of("a.sql", text)]).routes["procedure:legacy.x"].value == "review"


@pytest.mark.parametrize("statement", NOT_CALLS)
def test_other_uses_of_the_name_are_left_alone(statement):
    assert found(procedure(statement)) == []


@pytest.mark.parametrize("declare", [
    "FUNCTION q (a NUMBER) RETURN NUMBER IS BEGIN RETURN a; END q;", "TYPE l IS TABLE OF NUMBER; q l;", "q NUMBER := 1;",
    "CURSOR q (a NUMBER) IS SELECT id FROM t;", "TYPE q IS TABLE OF NUMBER;"])
def test_a_local_of_that_name_is_meant(declare):
    assert found(procedure("v := q(1);", declare)) == []


def test_a_standalone_routine_of_that_name_is_meant():
    standalone = "CREATE FUNCTION q (a NUMBER) RETURN NUMBER IS BEGIN RETURN a; END q;\n/\n"
    assert found(procedure("v := q(1);"), standalone) == []


def test_a_table_of_that_name_is_no_routine():
    table = "CREATE TABLE now (id NUMBER);\n"
    assert found(procedure("v := now(1);"), table)
    assert found(procedure("SELECT id INTO v FROM now; INSERT INTO now (id) VALUES (1);"), table) == []


def test_a_synonym_is_not_followed_so_a_person_looks():
    assert found(procedure("v := q(1);"), "CREATE SYNONYM q FOR p.q;\n")


@pytest.mark.parametrize("code, object_id", [
    ("CREATE VIEW w AS SELECT q(id) c FROM t;\n", "view:legacy.w"),
    ("CREATE VIEW w (now) AS SELECT now FROM t;\n", "view:legacy.w"),
    ("CREATE TRIGGER g BEFORE INSERT ON t FOR EACH ROW BEGIN :NEW.id := q(1); END;\n/\n", "trigger:legacy.g"),
    ("CREATE TRIGGER g BEFORE UPDATE OF col ON t FOR EACH ROW BEGIN act; END;\n/\n", "trigger:legacy.g"),
    ("CREATE FUNCTION y RETURN NUMBER IS BEGIN RETURN now; END y;\n/\n", "function:legacy.y"),
    ("CREATE PACKAGE z AS PROCEDURE m; END z;\n/\nCREATE PACKAGE BODY z AS\n  PROCEDURE m IS BEGIN act; END m;\nEND z;\n/\n",
     "procedure:legacy.z.m")])
def test_every_kind_of_caller(code, object_id):
    assert found(code, object_id=object_id)


@pytest.mark.parametrize("code, object_id", [
    ("CREATE VIEW w (q, now) AS SELECT id, amount FROM t;\n", "view:legacy.w"),
    ("CREATE TRIGGER g BEFORE UPDATE OF col ON t FOR EACH ROW BEGIN :NEW.col := 1; END;\n/\n", "trigger:legacy.g"),
    ("CREATE PACKAGE z AS now NUMBER; PROCEDURE m; END z;\n/\nCREATE PACKAGE BODY z AS\n  q EXCEPTION;\n"
     "  PROCEDURE act IS BEGIN NULL; END act;\n  PROCEDURE m IS v NUMBER; BEGIN act; v := now; RAISE q; END m;\nEND z;\n/\n",
     "procedure:legacy.z.m")])
def test_names_of_the_caller_itself_are_left_alone(code, object_id):
    assert found(code, object_id=object_id) == []


def test_calls_inside_the_package_stay_as_they_are():
    analysis = analyse([SourceFile.of("a.sql", TABLES + PACKAGES)])
    assert {analysis.routes[o.object_id].value for o in analysis.objects if o.package} == {"rules"}


def test_the_caller_never_passes_and_blocks_what_uses_it():
    from tests.test_pipeline_engine import FakeStages

    class Review(FakeStages):
        """Fails what the real converter sends to a person: everything on the review route."""

        def __call__(self, env, objects, options, llm):
            from app.orchestration.run_result import routes_for
            self.fail = {i for i, route in routes_for(objects).items() if route.value == "review"}
            return super().__call__(env, objects, options, llm)

    text = TABLES + PACKAGES + procedure("act;") + "CREATE PROCEDURE y IS BEGIN x; END y;\n/\n"
    ends = statuses(run({"a.sql": text}, stages=Review()))
    assert ends["procedure:legacy.x"] == "needs_human" and ends["procedure:legacy.y"] == "not_converted"
    assert ends["procedure:legacy.p.act2"] == "passed"
