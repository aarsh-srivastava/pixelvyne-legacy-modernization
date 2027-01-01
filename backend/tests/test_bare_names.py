"""A name that nothing in the upload explains stops the object (limit 3 of the acceptance of #94).

``v := run_it;`` can call a function that is not uploaded. PostgreSQL looks the name up only when the line runs, so an
object whose tests never reach the line passed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.contracts import SourceFile
from app.migration.bare_names import unknown_names
from app.migration.converter import OracleToPostgresConverter
from app.migration.features import mask_oracle
from app.orchestration.pipeline import analyse
from app.orchestration.readiness import feature_reports
from app.schema.active import schema_map_in_use
from tests.test_converter import FakeDeployer
from tests.test_pipeline_engine import FakeStages, run, statuses

TABLES = """CREATE TABLE emp (id NUMBER PRIMARY KEY, name VARCHAR2(20), hired DATE, dept_id NUMBER);
CREATE TABLE dept (id NUMBER PRIMARY KEY, title VARCHAR2(20));
CREATE SEQUENCE emp_seq;
"""
F = "function:legacy.f"


def _findings(code: str, object_id: str = F) -> list[str]:
    with schema_map_in_use({"legacy": "public"}):
        analysis = analyse([SourceFile.of("a.sql", TABLES + code)])
        report = feature_reports(analysis.objects)[object_id]
    return [f.detail for f in report.findings if "is no variable" in f.detail]


def _f(body: str, declare: str = "", parameters: str = "(p NUMBER)") -> str:
    return f"CREATE FUNCTION f{parameters} RETURN NUMBER IS v NUMBER; {declare} BEGIN {body} RETURN v; END;\n/\n"


UNKNOWN = [
    "IF p > 1000000 THEN v := run_it; END IF;", "SELECT run_it INTO v FROM dual;", "IF p > 9 THEN run_it; END IF;",
    "v := util.run_it;", "v := NVL(run_it, 0);", "v := ABS(p + run_it);", "IF run_it THEN v := 1; END IF;",
    "IF (run_it IS NULL) THEN v := 1; END IF;", "IF (run_it AND p > 1) THEN v := 1; END IF;",
    "FOR i IN 1..run_it LOOP v := i; END LOOP;", "WHILE run_it > 1 LOOP v := 1; END LOOP;",
    "SELECT id INTO v FROM emp WHERE id = run_it;", "SELECT id, run_it INTO v, v FROM emp;",
    "SELECT (run_it) x INTO v FROM dual;", "SELECT run_it x INTO v FROM dual;", "SELECT (SELECT run_it FROM dual) INTO v FROM dual;",
    "SELECT MAX(id) INTO v FROM emp GROUP BY run_it;", "UPDATE emp SET name = run_it WHERE id = 1;",
    "INSERT INTO emp (id) VALUES (run_it);", "DELETE FROM emp WHERE id IN (run_it, 1);", "RETURN run_it;",
    "v := CASE WHEN p = 1 THEN run_it ELSE 0 END;", "v := CASE run_it WHEN 1 THEN 1 END;", "EXIT_IT;",
    "v := legacy.run_it;", "SELECT legacy.run_it INTO v FROM dual;", "v := legacy.pkg.run_it;", "legacy.run_it;",
    "FOR i IN REVERSE run_it..3 LOOP v := i; END LOOP;", "SELECT COUNT(ALL run_it) INTO v FROM emp;",
    "SELECT EXTRACT(YEAR FROM run_it) INTO v FROM emp;", "v := LENGTH(TRIM('x' FROM run_it));", "v := LENGTH(TRIM(BOTH 'x' FROM run_it));",
    "INSERT INTO emp VALUES run_it;", "SELECT id INTO v FROM emp START WITH run_it = 1 CONNECT BY PRIOR id = dept_id;",
    "SELECT CONNECT_BY_ROOT run_it INTO v FROM emp CONNECT BY PRIOR id = dept_id;",
    "SELECT id INTO v FROM emp FETCH FIRST run_it ROWS ONLY;",
    'v := "RUN_IT";', "FOR r IN (SELECT id FROM emp ORDER BY run_it) LOOP v := r.id; END LOOP;",
]


@pytest.mark.parametrize("body", UNKNOWN)
def test_a_name_that_nothing_explains_is_found(body):
    found = _findings(OTHERS + _f(body))
    assert len(found) == 1 and "called without brackets" in found[0]


@pytest.mark.parametrize("name", ["error", "next", "key", "wait", "limit"])
def test_a_word_that_oracle_does_not_reserve_can_be_a_function(name):
    assert _findings(_f(f"v := {name};"))


def test_in_a_declaration_a_view_and_a_trigger():
    assert _findings(_f("v := 1;", declare="w NUMBER := run_it;"))
    assert _findings(_f("v := 1;", parameters="(p NUMBER DEFAULT run_it)"))
    trigger = "CREATE TRIGGER t BEFORE INSERT ON emp FOR EACH ROW BEGIN IF :NEW.id < 0 THEN :NEW.name := run_it; END IF; END;\n/\n"
    assert _findings(trigger, "trigger:legacy.t")


KNOWN = [
    "v := p;", "v := emp_seq.NEXTVAL;", "v := other;", "other_proc;", "v := pkg.g;", "v := pkg.member;", "v := legacy.other;",
    "v := legacy.pkg.g;",
    "v := legacy.pkg.member; legacy.other_proc; v := legacy.emp_seq.NEXTVAL; v := legacy.f(1);", "DBMS_OUTPUT.NEW_LINE;",
    "SELECT legacy.emp.id INTO v FROM legacy.emp, legacy.dept;", "INSERT INTO emp VALUES rs(1);", "INSERT INTO emp VALUES rec;",
    "SELECT CONNECT_BY_ROOT id, LEVEL INTO v, v FROM emp START WITH id = 1 CONNECT BY PRIOR id = dept_id;",
    "FOR i IN REVERSE 1..p LOOP v := i; END LOOP;", "SELECT id INTO v FROM emp ORDER BY id FETCH FIRST 1 ROWS ONLY;",
    "SELECT EXTRACT(MONTH FROM hired), COUNT(DISTINCT id), COUNT(ALL id) INTO v, v, v FROM emp WHERE id IN (SELECT 1 FROM dept);",
    "SELECT COUNT(*) INTO v FROM emp e, dept d WHERE e.dept_id = d.id;",
    "SELECT e.id INTO v FROM (emp e JOIN dept d ON d.id = e.dept_id);",
    'SELECT e.id INTO v FROM"DEPT"d JOIN"EMP"e ON d.id = e.dept_id;', "DELETE emp e WHERE e.id = 1;", "UPDATE emp e SET e.name = 'x';",
    "SELECT COUNT(*) INTO v FROM emp PARTITION (p1) e WHERE e.id = 1;", "SELECT * BULK COLLECT INTO rs FROM emp;",
    "FOR r IN (SELECT id a, name b, COUNT(*) c FROM emp GROUP BY id, name ORDER BY a, c) LOOP v := r.a; END LOOP;",
    "WITH q (a, b) AS (SELECT id, name FROM emp), z AS (SELECT a FROM q) SELECT a INTO v FROM z WHERE a = 1;",
    "SELECT EXTRACT(YEAR FROM hired) INTO v FROM emp;", "v := LENGTH(TRIM(BOTH FROM 'x'));",
    "IF SQL%ROWCOUNT = 0 THEN v := SQLCODE; END IF;",
    "SELECT SUM(id) OVER (PARTITION BY name ORDER BY id ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) INTO v FROM emp;",
    "MERGE INTO emp t USING (SELECT id x FROM dept) s ON (t.id = s.x) WHEN MATCHED THEN UPDATE SET name = 'x' "
    "WHEN NOT MATCHED THEN INSERT (id) VALUES (s.x);", "INSERT INTO emp (id, name) VALUES (1, DEFAULT) RETURNING id INTO v;",
    "IF p = 1 THEN MERGE INTO emp t USING dept s ON (t.id = s.id) WHEN MATCHED THEN UPDATE SET t.name = 'x'; END IF;",
    "UPDATE emp SET name = DEFAULT RETURNING id INTO v;", "<<top>> FOR i IN 1..3 LOOP EXIT top WHEN i = 2; END LOOP;",
    "BEGIN v := 1; EXCEPTION WHEN NO_DATA_FOUND OR e_own THEN v := 2; WHEN OTHERS THEN RAISE; END;", "COMMIT;",
    "OPEN c(p); FETCH c INTO v; CLOSE c;", "FOR r IN c(p_from => p) LOOP v := r.id; END LOOP;",
    "v := rs(1).id; v := rec.a;", "v := local_f;",
    "v := CASE WHEN SYSDATE > DATE '2026-01-01' THEN 1 ELSE NULL END;", "SELECT ROWNUM, USER INTO v, v FROM dual;",
]
DECLARE = ("CURSOR c (p_from NUMBER) IS SELECT id FROM emp WHERE id > p_from; "
           "TYPE t_rs IS TABLE OF emp%ROWTYPE INDEX BY PLS_INTEGER; rs t_rs; "
           "TYPE t_rec IS RECORD (a NUMBER, b DATE); rec t_rec; e_own EXCEPTION; PRAGMA EXCEPTION_INIT(e_own, -20001); "
           "FUNCTION local_f RETURN NUMBER IS BEGIN RETURN 1; END;")
OTHERS = """CREATE FUNCTION other RETURN NUMBER IS BEGIN RETURN 1; END;
/
CREATE PROCEDURE other_proc IS BEGIN NULL; END;
/
CREATE PACKAGE pkg AS g NUMBER; FUNCTION member RETURN NUMBER; END;
/
CREATE PACKAGE BODY pkg AS h NUMBER;
 FUNCTION member RETURN NUMBER IS BEGIN h := g; RETURN h; END;
END;
/
"""


@pytest.mark.parametrize("body", KNOWN)
def test_a_name_that_is_explained_is_not_found(body):
    assert _findings(OTHERS + _f(body, declare=DECLARE)) == []


VIEWS = ("CREATE VIEW w1 (first_id, n) AS SELECT id, COUNT(*) FROM emp GROUP BY id;\n"
         "CREATE VIEW w2 AS SELECT id AS second_id, UPPER(name) big, SYSDATE today FROM emp;\n")


def test_the_columns_of_a_view_are_known_but_not_what_it_calls():
    assert _findings(VIEWS + _f("SELECT first_id INTO v FROM w1 WHERE n = 1;")) == []
    assert _findings(VIEWS + _f("SELECT second_id INTO v FROM w2 WHERE big = 'X' AND today > hired;")) == []
    assert _findings(VIEWS, "view:legacy.w1") == _findings(VIEWS, "view:legacy.w2") == []
    calls = "CREATE VIEW w3 AS SELECT id, run_it, run_it + 1 more FROM emp;\n"
    assert _findings(calls, "view:legacy.w3") and _findings(calls + _f("v := run_it;"))


def test_a_package_knows_its_own_names_and_others_only_its_qualified_ones():
    assert _findings(OTHERS, "function:legacy.pkg.member") == []
    assert _findings(OTHERS + _f("v := member;"))


@pytest.mark.parametrize("sample, found", [
    ("oracle", []), ("oracle_orders", []),
    ("multi_schema", ["hr.headcount"]),           # a function of another schema: the call stopped before this rule too
])
def test_no_name_in_the_samples_stops_an_object_that_did_not_stop_before(sample, found):
    root = Path(__file__).resolve().parents[2] / "samples" / sample
    files = [SourceFile.of(p.name, p.read_text()) for p in sorted(root.rglob("*.sql")) if "postgres_target" not in p.parts]
    with schema_map_in_use({"legacy": "public", "hr": "hr", "finance": "finance"}):
        reports = feature_reports(analyse(files).objects)
    assert reports
    assert [f.detail.split()[0] for r in reports.values() for f in r.findings if "is no variable" in f.detail] == found


class RealRules(FakeStages):
    """The real conversion rules, a deployer that accepts everything, and tests that all pass: what a run does when no test
    reaches the line."""

    def __call__(self, env, objects, options, llm):
        self.rules = OracleToPostgresConverter(FakeDeployer(), list(objects))
        return super().__call__(env, objects, options, llm)

    def convert(self, obj, feedback=None, *, context=None, run_id=None):
        return self.rules.convert(obj, feedback)


def test_the_object_and_what_depends_on_it_stop_and_nothing_else_does():
    upload = "".join((
        TABLES, "CREATE FUNCTION other RETURN NUMBER IS BEGIN RETURN 1; END;\n/\n", _f("IF p > 1000000 THEN v := run_it; END IF;"),
        "CREATE FUNCTION uses_f RETURN NUMBER IS BEGIN RETURN f(1); END;\n/\n"))
    result = run({"a.sql": upload}, stages=RealRules())
    assert statuses(result)[F] == "needs_human" and "run_it is no variable" in result.outcome(F).reason
    assert statuses(result)["function:legacy.uses_f"] == "not_converted"
    assert statuses(result)["function:legacy.other"] == "passed"


def test_strings_and_comments_are_not_read():
    masked = mask_oracle("BEGIN v := 'run_it;'; -- v := run_it;\n END;", keep_positions=True)
    assert list(unknown_names(masked, {"v"})) == []
