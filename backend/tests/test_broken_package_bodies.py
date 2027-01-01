"""Oracle compiles a package body as one unit: when it would refuse the body, no routine of the package passes.

On 34a6229 each routine was judged on its own, so the healthy ones of a broken package passed, with what uses them.
What Oracle refuses is taken from its documented rules; nothing here ran on Oracle."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.contracts import MigrationInputError, SourceFile
from app.contracts.readiness import TicketStatus
from app.orchestration.demo_engine import run_demo_migration
from app.orchestration.human_fix import verify_fix
from app.orchestration.pipeline import analyse
from tests.target_pg import ADMIN_URL, scratch_db  # noqa: F401 - fixture
from tests.test_pipeline_engine import ENV, SAMPLE, FakeStages, engine, run, sources, statuses

UPLOAD = """CREATE TABLE t (id NUMBER PRIMARY KEY, amt NUMBER, nm VARCHAR2(10), twice NUMBER GENERATED ALWAYS AS (id * 2));
CREATE SEQUENCE sq;
CREATE OR REPLACE VIEW v AS SELECT id vid, amt FROM t;
CREATE OR REPLACE FUNCTION f (a NUMBER, b NUMBER DEFAULT 1) RETURN NUMBER IS BEGIN RETURN a; END;
/
CREATE OR REPLACE PROCEDURE pr (a NUMBER) IS BEGIN NULL; END;
/
CREATE OR REPLACE PACKAGE o AS c CONSTANT NUMBER := 1; FUNCTION pub RETURN NUMBER; END;
/
CREATE OR REPLACE PACKAGE BODY o AS FUNCTION priv RETURN NUMBER IS BEGIN RETURN 1; END;
FUNCTION pub RETURN NUMBER IS BEGIN RETURN priv; END; END;
/
"""
A, GOOD, PACKAGE = "procedure:legacy.p.a", "procedure:legacy.p.good", "package:legacy.p"
CALLER = "CREATE OR REPLACE PROCEDURE caller IS BEGIN p.good(1); END;\n/\n"


def package(stmt="NULL;", decl="", spec="", body="", after="", init="", head="p_n NUMBER", bhead=None) -> str:
    """An upload with package p: routine a holds what is tested, routine good is valid on its own."""
    return UPLOAD + f"""CREATE OR REPLACE PACKAGE p AS
 {spec}
 PROCEDURE a ({head}); PROCEDURE good (p_n NUMBER);
END p;
/
CREATE OR REPLACE PACKAGE BODY p AS
 {body}
 PROCEDURE a ({bhead or head}) IS x NUMBER; w DATE; TYPE n_list IS TABLE OF NUMBER; ns n_list; {decl}
 BEGIN {stmt} END a;
 PROCEDURE good (p_n NUMBER) IS BEGIN NULL; END good;
 {after}
{init}END p;
/
"""


def readiness(text: str):
    return analyse([SourceFile.of("a.sql", text)]).readiness


INVALID_STATEMENTS = [
    'FORALL i IN 1..3 UPDATE t SET amt = 1;',
    'FORALL i IN 1..3 UPDATE t SET amt = i;',
    'SELECT 1 INTO x FROM t a, t b JOIN t c ON c.id = a.id;',
    'SELECT ROWNUM, COUNT(*) INTO x, x FROM t;',
    'SELECT DISTINCT sq.NEXTVAL INTO x FROM t;',
    'INSERT INTO t (id) SELECT id FROM t RETURNING id INTO x;',
    'INSERT INTO t (twice) VALUES (1);',
    "INSERT INTO t VALUES (1, 2, 'x');",
    'UPDATE v SET amt = 1;',
    'BEGIN NULL; EXCEPTION WHEN NO_DATA_FOUND THEN NULL; WHEN NO_DATA_FOUND THEN NULL; END;',
    'x := CASE WHEN x = 1 THEN NULL END;',
    'x := NULLIF(NULL, 1);',
    'x := CASE WHEN x = 1 THEN TRUE ELSE 2 END;',
    'SELECT * INTO x FROM t;',
    'SELECT *, 1 INTO x FROM dual;',
    'x := +;',
    'x := f(p_n => 1);',
    'x := ns;',
    'ns := NULL; x := ns(1, 2);',
    'SELECT id FROM t INTO x;',
    'IF TRUE > FALSE THEN NULL; END IF;',
    'DECLARE PRAGMA AUTONOMOUS_TRANSACTION; BEGIN NULL; END;',
    'FOR UPDATE IN 1..2 LOOP NULL; END LOOP;',
    'x := nope;',
    'SELECT nope INTO x FROM t;',
    'SELECT t.nope INTO x FROM t;',
    'SELECT q.nope INTO x FROM t q;',
    'x := pr(1);',
    'f(1);',
    'f(1,2);',
    'x := f();',
    'x := f(1,2,3);',
    'x := f(z => 1);',
    'x := t(1);',
    'x := sq;',
    'x := sq.NEXTVALUE;',
    'x := o.priv;',
    'x := o.nope;',
    'x := o.pub(1);',
    'o.pub;',
    'p_n := 1;',
    'o.c := 2;',
    'RAISE nope;',
    'BEGIN NULL; EXCEPTION WHEN nope THEN NULL; END;',
    'FOR i IN 1..nope LOOP NULL; END LOOP;',
    'UPDATE t SET nope = 1;',
    'DELETE FROM t WHERE nope = 1;',
    'INSERT INTO t (id, nope) VALUES (1, 2);',
    'x := legacy.nope(1);',
    'p.nope;',
    'x := p.g;',
    'good;',
    'good(1,2);',
    'x := good(1);',
    'IF nope THEN NULL; END IF;',
    'x := CASE WHEN x = 1 THEN pr(1) END;',
    'OPEN nope;',
    'x := :b;',
    'nope.EXTEND;',
    'x := nope(1);',
    'legacy.f(1);',
    'x := id;',
    'SELECT v.id INTO x FROM v;',
    'MERGE INTO t a USING v b ON (a.id = b.id) WHEN MATCHED THEN UPDATE SET a.amt = 1;',
    'SELECT x.nope INTO x FROM (SELECT id FROM t) x;',
    'SELECT COUNT(*) INTO x FROM t, nope;',
]
INVALID_DECLARATIONS = [
    'TYPE r IS RECORD (a NUMBER, a NUMBER);',
    'TYPE c IS TABLE OF SYS_REFCURSOR;',
    'e EXCEPTION; PRAGMA EXCEPTION_INIT(e, -1403);',
    'n NUMBER NOT NULL := 1; m n%TYPE;',
    'TYPE r1 IS RECORD (a NUMBER); TYPE r2 IS RECORD (a NUMBER); a1 r1; a2 r2 := a1;',
    'PROCEDURE q (a NUMBER, b NUMBER := a) IS BEGIN NULL; END;',
    'PROCEDURE q (a NUMBER) IS a NUMBER; BEGIN NULL; END;',
    'PROCEDURE q (a NUMBER := 1, a NUMBER := 2) IS BEGIN NULL; END;',
    'PROCEDURE q; PROCEDURE q IS BEGIN NULL; END;',
    'y nope;',
    'y t.nope%TYPE;',
    'y nope%ROWTYPE;',
    'y NUMBER := nope;',
    'CURSOR c IS SELECT nope FROM t;',
]
INVALID_PACKAGES = [
    dict(bhead='p_n IN NUMBER'),
    dict(head='p_n NUMBER := 1', bhead='p_n NUMBER'),
    dict(body='rc SYS_REFCURSOR;'),
    dict(head="p_c VARCHAR2 := 'a'", bhead="p_c VARCHAR2 := 'b'"),
    dict(decl='r t%ROWTYPE;', stmt='r.nope := 1;'),
    dict(spec='g NUMBER := later; later NUMBER;'),
    dict(spec='FUNCTION m RETURN NUMBER;'),
    dict(spec='CURSOR c RETURN t%ROWTYPE;'),
    dict(spec='g NUMBER;', body='g NUMBER;'),
    dict(spec='g NUMBER; g NUMBER;'),
    dict(body='FUNCTION q RETURN NUMBER;'),
    dict(after='late NUMBER;'),
    dict(init='BEGIN nope := 1; '),
    dict(init='BEGIN SELECT nope INTO nope2 FROM t; '),
    dict(head='p_n NUMBER', bhead='p_n VARCHAR2'),
    dict(bhead='p_m NUMBER'),
    dict(bhead='p_n OUT NUMBER'),
    dict(bhead='p_n NUMBER, z NUMBER'),
    dict(bhead='p_n NUMBER DEFAULT 2'),
    dict(stmt='later;', after='PROCEDURE later IS BEGIN NULL; END;'),
    dict(spec='PROCEDURE good (p_n NUMBER);'),
    dict(spec='PRAGMA NOPE; x y z;'),
    dict(spec='FUNCTION body_in_spec RETURN NUMBER IS BEGIN RETURN 1; END;'),
    dict(spec='CURSOR c RETURN t%ROWTYPE;', body='CURSOR c RETURN v%ROWTYPE IS SELECT * FROM v;'),
    dict(spec='CURSOR c (k NUMBER) RETURN t%ROWTYPE;', body='CURSOR c RETURN t%ROWTYPE IS SELECT * FROM t;'),
    dict(spec='CURSOR c (k NUMBER) RETURN t%ROWTYPE;', body='CURSOR c (k DATE) RETURN t%ROWTYPE IS SELECT * FROM t;'),
    dict(spec='FUNCTION m RETURN NUMBER; g NUMBER := m;', after='FUNCTION m RETURN NUMBER IS BEGIN RETURN 1; END;'),
    dict(spec='PROCEDURE q(a nope);', after='PROCEDURE q(a nope) IS BEGIN NULL; END;'),
]
VALID_STATEMENTS = [
    'SELECT id, SUM(amt) INTO x, x FROM t WHERE amt > 1 GROUP BY id ORDER BY id DESC NULLS LAST;',
    'SELECT COUNT(*) INTO x FROM t a WHERE a.id NOT IN (SELECT b.id FROM t b WHERE b.amt = a.amt);',
    'FOR r IN (SELECT id FROM t WHERE amt > 1 FOR UPDATE NOWAIT) LOOP DELETE FROM t WHERE id = r.id; END LOOP;',
    'INSERT INTO t (id) VALUES (sq.NEXTVAL);',
    'DECLARE n NUMBER NOT NULL := 1; BEGIN n := 2; x := n; END;',
    'SELECT t.id, t.amt INTO x, x FROM t;',
    'BEGIN pr(1); EXCEPTION WHEN NO_DATA_FOUND OR TOO_MANY_ROWS THEN RAISE; WHEN OTHERS THEN pr(SQLCODE); END;',
    '<<o>> LOOP LOOP EXIT o WHEN x > 1; CONTINUE o; END LOOP; END LOOP o;',
    "EXECUTE IMMEDIATE 'select 1 from t where id = :1' INTO x USING p_n;",
    'SELECT DISTINCT amt INTO x FROM t ORDER BY amt;',
    'x := x * -1 + (-p_n);',
    'x := NVL(x, NULL);',
    'x := f(1);',
    'x := f(b => 1, a => 2);',
    'x := f(1, b => 2);',
    'pr(1);',
    'pr(a => x);',
    'x := o.pub;',
    'x := o.pub();',
    'x := o.c;',
    'p.good(1);',
    'good(p_n);',
    'legacy.p.good(1);',
    'legacy.pr(1);',
    'x := sq.NEXTVAL;',
    'x := legacy.sq.CURRVAL;',
    'SELECT sq.NEXTVAL INTO x FROM dual;',
    'SELECT f(id), o.pub INTO x, x FROM t WHERE f(amt) > 1;',
    'SELECT vid INTO x FROM v ORDER BY vid;',
    "UPDATE t SET amt = 1, nm = 'x' WHERE id = p_n;",
    'INSERT INTO legacy.t (id) VALUES (1);',
    'IF x = 1 THEN pr(1); ELSIF x = 2 THEN x := 1; ELSE pr(2); END IF;',
    'CASE x WHEN 1 THEN pr(1); ELSE pr(2); END CASE;',
    'x := CASE WHEN x = 1 THEN f(1) ELSE f(2) END;',
    'SELECT s.i INTO x FROM (SELECT id i FROM t) s;',
    'WHILE x < 3 LOOP x := x + 1; END LOOP;',
    'x := MOD(x, 2) + ABS(-1) + 1e3 + .5;',
    "x := TO_NUMBER(TO_CHAR(SYSDATE, 'YYYY'));",
    'SELECT c.amt + id total INTO x FROM t a JOIN v b ON a.id = b.vid LEFT JOIN (SELECT amt, nm FROM t) c ON c.amt = b.vid;',
    'SELECT "ID" INTO x FROM T;',
    'x := p_n; RETURN;',
    "SELECT 1 INTO x FROM t WHERE nm LIKE 'a%' ESCAPE '\\';",
    'x := SQL%ROWCOUNT;',
    'SELECT CAST(id AS VARCHAR2(10)) INTO x FROM t;',
    "SELECT TRUNC(SYSDATE) - DATE '2020-01-01' INTO x FROM dual;",
    'DELETE t WHERE id = 1;',
    'ns := n_list(1, 2); ns.DELETE; ns.DELETE(1);',
    'DECLARE TYPE v IS VARRAY(5) OF NUMBER; a v := v(1); BEGIN a.DELETE; END;',
    'SELECT id BULK COLLECT INTO ns FROM t;',
    'DECLARE TYPE m IS TABLE OF NUMBER INDEX BY PLS_INTEGER; a m; BEGIN SELECT id BULK COLLECT INTO a FROM t; END;',
    "RAISE_APPLICATION_ERROR(-20001, 'x', TRUE);",
    "RAISE_APPLICATION_ERROR(-20001, 'x', x = 1);",
    'IF (x = 1) IS NULL THEN NULL; END IF;',
    'SELECT COUNT(*) INTO x FROM t WHERE amt IS NULL OR NVL(amt, 0) = 0;',
    'DECLARE r t%ROWTYPE; BEGIN FOR k IN (SELECT * FROM t) LOOP r := k; END LOOP; END;',
    'DECLARE TYPE rt IS RECORD (a NUMBER, b NUMBER, c VARCHAR2(10), d NUMBER); u rt; r t%ROWTYPE; BEGIN u := r; END;',
    'UPDATE t SET amt = (SELECT MAX(b.amt) FROM t b WHERE b.id = t.id) WHERE id = 1 RETURNING NVL(amt, 0) INTO x;',
    'SELECT COUNT(*) INTO x FROM (SELECT a.id FROM t a WHERE EXISTS (SELECT 1 FROM t b WHERE b.id = a.id)) i;',
]
VALID_DECLARATIONS = [
    'e EXCEPTION; PRAGMA EXCEPTION_INIT(e, -20001);',
    'y t.id%TYPE;',
    'y legacy.t.id%TYPE;',
    'y t%ROWTYPE;',
    'y x%TYPE;',
    'y NUMBER(3) NOT NULL := 1;',
    'CURSOR c (k NUMBER) IS SELECT id FROM t WHERE amt = k; r c%ROWTYPE;',
    "y VARCHAR2(10 CHAR) := 'a';",
    '"My x" NUMBER;',
]
VALID_PACKAGES = [
    dict(spec='g NUMBER := 1; h g%TYPE := g + 1;'),
    dict(body='FUNCTION q RETURN NUMBER; g NUMBER;', after='FUNCTION q RETURN NUMBER IS BEGIN RETURN g; END;'),
    dict(init='BEGIN good(1); '),
    dict(spec='CURSOR c RETURN t%ROWTYPE;', body='CURSOR c RETURN t%ROWTYPE IS SELECT * FROM t;'),
    dict(spec='TYPE r IS RECORD (a NUMBER); FUNCTION m RETURN r;', after='FUNCTION m RETURN r IS v r; BEGIN v.a := 1; RETURN v; END;'),
]
#: Valid Oracle that the reader does not know: it cannot be told from invalid code, so it stops the package too.
NOT_UNDERSTOOD = [
    'FORALL i IN 1..3 UPDATE t SET amt = ns(i) WHERE id = ns(i);',
    'SELECT id, SUM(amt) INTO x, x FROM t WHERE amt > 1 GROUP BY id HAVING COUNT(*) > 1 ORDER BY 2 DESC NULLS LAST;',
    "SELECT TRUNC(d, 'MM'), COUNT(*) INTO w, x FROM (SELECT SYSDATE d FROM t) GROUP BY TRUNC(d, 'MM');",
    'INSERT INTO t (id, amt) SELECT sq.NEXTVAL, a.amt FROM t a WHERE a.id NOT IN (SELECT b.id FROM t b WHERE b.amt = a.amt);',
    'UPDATE t a SET (amt, nm) = (SELECT b.amt, b.nm FROM t b WHERE b.id = a.id) WHERE id = 1 RETURNING amt INTO x;',
    'SELECT SUM(amt) tot INTO x FROM t GROUP BY id HAVING SUM(amt) > 1 ORDER BY tot;',
    'FOR r IN (SELECT id AS k FROM t UNION ALL SELECT vid FROM v) LOOP x := r.k; END LOOP;',
    'DECLARE e EXCEPTION; PRAGMA EXCEPTION_INIT(e, -1); BEGIN NULL; END;',
    'DECLARE TYPE e IS TABLE OF t%ROWTYPE; z e := e(); BEGIN NULL; END;',
    'SELECT COUNT(*) INTO x FROM t WHERE ROWID IS NOT NULL;',
    'SELECT a.id INTO x FROM t a WHERE (a.id, a.amt) IN (SELECT b.id, b.amt FROM t b);',
    'a.x := 1;',
    'x := 5 MOD 2;',
    'DBMS_LOCK.SLEEP(1);',
    'x := DBMS_UTILITY.GET_TIME;',
    'GOTO done; <<done>> NULL;',
    'SELECT MAX(amt) KEEP (DENSE_RANK LAST ORDER BY id) INTO x FROM t;',
    "SELECT COUNT(*) INTO x FROM user_tables WHERE table_name = 'X';",
    'LOCK TABLE t IN EXCLUSIVE MODE;',
    'SELECT r.no_matter INTO x FROM t@far r;',
    'UPDATE (SELECT id, amt FROM t) SET amt = 1;',
    'SELECT id INTO x FROM t WHERE id = ANY (SELECT vid FROM v);',
    'MERGE INTO t a USING v b ON (a.id = b.vid) WHEN MATCHED THEN UPDATE SET a.amt = 1;',
    '$IF 1 = 1 $THEN NULL; $END',
    'SELECT SUM(amt) OVER (ORDER BY id) INTO x FROM t;',
    'SELECT id INTO x FROM t START WITH id = 1 CONNECT BY PRIOR id = amt;',
]
INVALID = [*(dict(stmt=s) for s in INVALID_STATEMENTS), *(dict(decl=d) for d in INVALID_DECLARATIONS), *INVALID_PACKAGES]
VALID = [*(dict(stmt=s) for s in VALID_STATEMENTS), *(dict(decl=d) for d in VALID_DECLARATIONS), *VALID_PACKAGES]


@pytest.mark.parametrize("parts", INVALID, ids=str)
def test_an_invalid_part_stops_every_routine_and_every_caller(parts):
    report = readiness(package(**parts) + CALLER)
    stopped = [PACKAGE, A, GOOD, "procedure:legacy.caller"]
    assert [report.entry(i).can_proceed for i in stopped] == [False] * 4
    assert any(f.object_id == PACKAGE and "package p is incomplete" in f.detail for f in report.findings)


@pytest.mark.parametrize("parts", VALID, ids=str)
def test_valid_code_stops_nothing(parts):
    report = readiness(package(**parts) + CALLER)
    assert report.cannot_proceed == [] and not any("incomplete" in f.detail for f in report.findings)


@pytest.mark.parametrize("statement", NOT_UNDERSTOOD)
def test_what_is_not_understood_stops_the_package_with_its_place(statement):
    report = readiness(package(stmt=statement))
    assert GOOD in report.cannot_proceed
    found = [f for f in report.findings if f.object_id == A and f.blocks]
    assert found and found[0].line is not None and found[0].text


def test_code_nested_too_deeply_is_not_understood():
    report = readiness(package(stmt="x := " + "(" * 20000 + "1" + ")" * 20000 + ";"))
    assert GOOD in report.cannot_proceed and any("nested too deeply" in f.detail for f in report.findings)


def test_the_reason_names_the_routine_and_the_line():
    result = run({"a.sql": package(stmt="x := nope;") + CALLER})
    assert statuses(result)[GOOD] == "not_converted" and result.outcome(GOOD).blocked_by == [A]
    assert "procedure p.a cannot be shown to compile" in result.outcome(GOOD).reason
    assert "procedure p.a cannot be shown to compile" in result.outcome(PACKAGE).reason
    (found,) = [f for f in result.readiness.findings if f.object_id == A and f.blocks]
    assert found.line is not None and "x := nope" in found.text and "nope" in found.detail


def test_the_other_objects_of_the_upload_go_on():
    result = statuses(run({"a.sql": package(stmt="x := nope;")}))
    assert result["function:legacy.f"] == result["function:legacy.o.pub"] == "passed"


@pytest.mark.parametrize("stmt", ["UPDATE nope SET id = 1;", "SELECT 1 INTO x FROM other.t;", "x := no_seq.NEXTVAL;"])
def test_a_missing_or_external_reference_in_one_routine_stops_the_package(stmt):
    assert GOOD in readiness(package(stmt=stmt)).cannot_proceed


def test_a_body_without_its_specification_and_the_reverse():
    whole = package()
    start, middle = whole.index("CREATE OR REPLACE PACKAGE p "), whole.index("CREATE OR REPLACE PACKAGE BODY p ")
    assert GOOD in readiness(whole[:start] + whole[middle:]).cannot_proceed
    no_body = readiness(whole[:middle] + CALLER)
    assert {PACKAGE, "procedure:legacy.caller"} <= set(no_body.cannot_proceed)
    constants = "CREATE OR REPLACE PACKAGE c AS k CONSTANT NUMBER := 1; END;\n/\n"
    assert readiness(constants).cannot_proceed == []                     # a specification that needs no body


def test_an_invalid_view_or_function_makes_the_package_that_uses_it_invalid():
    view = "CREATE OR REPLACE VIEW bad_v AS SELECT id FROM nope;\n"
    function = "CREATE OR REPLACE FUNCTION bad_f RETURN NUMBER IS BEGIN RETURN nope + 1; END;\n/\n"
    assert GOOD in readiness(view + package(stmt="SELECT id INTO x FROM bad_v;")).cannot_proceed
    assert GOOD in readiness(function + package(stmt="x := bad_f;")).cannot_proceed
    assert GOOD in readiness(function + package(stmt="x := nested;")
                             + "CREATE FUNCTION nested RETURN NUMBER IS BEGIN RETURN bad_f; END;\n/\n").cannot_proceed


@pytest.mark.parametrize("parts, own_compiles", [
    (dict(stmt="x := nope;"), True), (dict(spec="PROCEDURE missing;"), True), (dict(init="BEGIN nope := 1; "), True),
    (dict(spec="g nope;"), False), (dict(spec="g NUMBER; g NUMBER;"), False)], ids=str)
def test_a_caller_of_a_broken_body_does_not_break_its_own_package(parts, own_compiles):
    """Code outside compiles against the specification: with a valid one Oracle refuses it only when it runs."""
    report = readiness(package(**parts) + (
        "CREATE PACKAGE z AS PROCEDURE uses; PROCEDURE own; END;\n/\nCREATE PACKAGE BODY z AS\n"
        " PROCEDURE uses IS BEGIN p.good(1); END;\n PROCEDURE own IS BEGIN NULL; END;\nEND;\n/\n"))
    assert not report.entry("procedure:legacy.z.uses").can_proceed
    assert report.entry("procedure:legacy.z.own").can_proceed is own_compiles


@pytest.mark.parametrize("stmt", ["EXECUTE IMMEDIATE 'x';", "x := MONTHS_BETWEEN(SYSDATE, SYSDATE);", "COMMIT;"])
def test_valid_oracle_without_a_rule_stops_only_its_own_routine(stmt):
    text = package(stmt=stmt)
    assert GOOD in readiness(text).can_proceed
    result = run({"a.sql": text}, stages=Unsupported({A}, "needs_gemini"))
    assert statuses(result)[A] == "needs_human" and statuses(result)[GOOD] == "passed"


@pytest.mark.parametrize("second", ["RETURN one;", "RETURN nope;"])
def test_functions_that_call_each_other_are_not_understood(second):
    """While one is being read, the other cannot count as understood."""
    text = package(stmt="x := one;") + (
        "CREATE FUNCTION one RETURN NUMBER IS BEGIN RETURN two; END;\n/\n"
        f"CREATE FUNCTION two RETURN NUMBER IS BEGIN {second} END;\n/\n") + CALLER
    stops = {"function:legacy.two"} if "nope" in second else set()       # a name that nothing explains has no rule
    result = run({"a.sql": text}, stages=Unsupported(stops, "unsupported"))
    assert statuses(result)[GOOD] == statuses(result)["procedure:legacy.caller"] == "not_converted"


def test_a_function_that_calls_itself_is_understood():
    itself = "CREATE FUNCTION down (n NUMBER) RETURN NUMBER IS BEGIN IF n < 1 THEN RETURN 0; END IF; RETURN down(n - 1); END;\n/\n"
    assert GOOD in readiness(itself + package(stmt="x := down(3);")).can_proceed


# --- the tables and sequences a package uses


def with_ddl(before="", after="", table="", stmt="SELECT u.amount INTO x FROM u;") -> dict[str, str]:
    """An upload whose package p uses table u and sequence us; ``before`` and ``after`` stand around their CREATE."""
    return {"a.sql": f"""{before}
CREATE TABLE u (id NUMBER(6) PRIMARY KEY, amount NUMBER(8,2){table});
CREATE SEQUENCE us;
{after}
""" + package(stmt=stmt)}


def good_goes_on(files: dict[str, str]) -> bool:
    return GOOD in analyse([SourceFile.of(name, text) for name, text in files.items()]).readiness.can_proceed


@pytest.mark.parametrize("statement", [
    "ALTER TABLE u DROP COLUMN amount;", "ALTER TABLE u DROP (amount);", "alter table legacy.u\n  drop column amount\n/",
    "ALTER TABLE u RENAME COLUMN amount TO total;", "ALTER TABLE u RENAME TO w;", "RENAME u TO w;", "DROP TABLE u;",
    "DROP TABLE u CASCADE CONSTRAINTS PURGE;", "ALTER TABLE u SET UNUSED (amount);", "ALTER TABLE u MODIFY (amount INVISIBLE);",
    "ALTER TABLE u ADD (id NUMBER);", "ALTER TABLE u ADD COLUMN extra NUMBER;", "REM it's\nDROP TABLE u;", 'DROP TABLE "U";',
    "ALTER TABLE u ADD CONSTRAINT c CHECK (id > 0) DROP COLUMN amount;"])
def test_a_table_that_is_dropped_renamed_or_loses_a_column_stops_the_package(statement):
    assert not good_goes_on(with_ddl(after=statement))
    files = with_ddl()
    assert not good_goes_on({**files, "b.sql": statement})                # nothing says which file runs first


def test_the_reason_names_the_statement_that_drops_the_table():
    report = analyse([SourceFile.of(n, t) for n, t in with_ddl(after="DROP TABLE u;").items()]).readiness
    assert any("a.sql line 4 has DROP TABLE" in f.detail for f in report.findings if f.object_id == A)


def test_other_dropped_objects_stop_the_package():
    assert not good_goes_on(with_ddl(after="DROP SEQUENCE us;", stmt="x := us.NEXTVAL;"))
    assert not good_goes_on({"a.sql": package(stmt="x := f(1);") + "DROP FUNCTION f;\n"})
    assert not good_goes_on({"a.sql": package(stmt="SELECT vid INTO x FROM v;") + "DROP VIEW v;\n"})
    for what in ("PACKAGE", "PACKAGE BODY"):
        assert not good_goes_on({"a.sql": package() + f"DROP {what} p;\n"})


@pytest.mark.parametrize("statement", [
    "ALTER TABLE u ADD CONSTRAINT u_ck CHECK (amount > 0);", "ALTER TABLE u ADD PRIMARY KEY (amount);",
    "ALTER TABLE u ADD (note VARCHAR2(5), CONSTRAINT u_n UNIQUE (note));", "ALTER TABLE u ADD note VARCHAR2(5);",
    "ALTER TABLE u DROP CONSTRAINT u_ck;", "ALTER TABLE u RENAME CONSTRAINT a TO b;", "ALTER TABLE u MODIFY (amount NOT NULL);",
    "ALTER TABLE u ENABLE ROW MOVEMENT;", "-- DROP TABLE u;", "PROMPT DROP TABLE u;", "DROP TABLE other;", "DROP INDEX u;",
    "ALTER TABLE t DROP COLUMN nm;", "COMMENT ON TABLE u IS 'DROP TABLE u;';"])
def test_other_changes_stop_nothing(statement):
    assert good_goes_on(with_ddl(after=statement))


def test_a_drop_before_the_create_in_the_same_file_stops_nothing():
    assert good_goes_on(with_ddl(before="DROP TABLE u;\nDROP SEQUENCE us;"))


def test_added_columns_count():
    note = "ALTER TABLE u ADD (note VARCHAR2(5));"
    assert good_goes_on(with_ddl(after=note, stmt="SELECT note INTO x FROM u;"))
    assert good_goes_on(with_ddl(after=note, stmt="INSERT INTO u VALUES (1, 2, 'a');"))
    assert not good_goes_on(with_ddl(after=note, stmt="INSERT INTO u VALUES (1, 2);"))
    assert not good_goes_on(with_ddl(after="ALTER TABLE u ADD amt NUMBER;",
                                     stmt="SELECT amt INTO x FROM u JOIN t ON t.id = u.id;"))


#: What follows the name of a column that Oracle refuses, or that is not certain.
COLUMN_FAULTS = (
    "NUMBER NOT", "NUMBER NOT NOT NULL", "NUMBER NULL NOT NULL", "NUMBER NOT NULL NOT NULL", "NUMBER NOT NULL FOO", "NUMBER FOO BAR",
    "NUMBER DEFAULT", "NUMBER DEFAULT nope", "NUMBER DEFAULT amount", "NUMBER DEFAULT (amount + 1)", "NUMBER DEFAULT f(1)",
    "NUMBER DEFAULT nope.NEXTVAL", "NUMBER DEFAULT 1 DEFAULT 2", "NUMBER DEFAULT (SELECT 1 FROM dual)", "NUMBER GENERATED FOO",
    "NUMBER GENERATED BY DEFAULT AS (id)", "NUMBER AS ()", "NUMBER AS (nope + 1)", "NUMBER AS (id +)", "DATE AS (SYSDATE)",
    "VARCHAR2(5) GENERATED ALWAYS AS IDENTITY", "NUMBER GENERATED ALWAYS AS IDENTITY, k NUMBER GENERATED ALWAYS AS IDENTITY",
    "NUMBER GENERATED ALWAYS AS IDENTITY (INCREMENT BY 0)", "NUMBER PRIMARY", "NUMBER CHECK ()", "NUMBER CHECK (nope > 1)",
    "NUMBER CHECK (n >)", "NUMBER CHECK (n > amount)", "NUMBER CHECK (n)", "DATE CHECK (n < SYSDATE)", "NUMBER CHECK (f(n) > 1)",
    "NUMBER CHECK (n IN (SELECT id FROM t))", "NUMBER REFERENCES t (id) ON DELETE DESTROY", "NUMBER REFERENCES t (id) ON UPDATE CASCADE",
    "DATE REFERENCES t (id)", "CLOB UNIQUE", "TIMESTAMP WITH TIME ZONE UNIQUE", "INTERVAL DAY", "INTERVAL SECOND TO DAY",
    "INTERVAL YEAR TO SECOND", "DATE(3)", "TIMESTAMP(10)", "TIMESTAMP WITH ZONE", "NUMBER(3", "NUMBER(5,200)", "VARCHAR2(5 CHARS)",
    "LONG RAW", "BOOLEAN", "VARCHAR2(32767)", "NUMBER ENABLE DISABLE", "NUMBER NOT NULL ENABLE DISABLE", "NUMBER ENCRYPT FOO",
    "NUMBER CONSTRAINT NOT NULL", "NUMBER UNIQUE USING INDEX TABLESPACE")
#: The same for something that is no column.
TABLE_FAULTS = (
    "CHECK (nope > 1)", "CONSTRAINT c CHECK ()", "UNIQUE (amount), UNIQUE (amount)", "UNIQUE (id)", "UNIQUE (amount, amount)",
    "CONSTRAINT c UNIQUE (amount), CONSTRAINT c CHECK (id > 0)", "CONSTRAINT c", "CONSTRAINT c FOO (id)", "FOREIGN KEY (amount) t (id)",
    "PRIMARY (amount)", "x" * 130 + " NUMBER", "1n NUMBER", "k CLOB, UNIQUE (k)", "SUPPLEMENTAL LOG", "UNIQUE (amount) FOO",
    "CHECK (id > 0) DROP COLUMN id")
COLUMNS = (
    "NUMBER DEFAULT 0 NOT NULL ENABLE", "NUMBER CONSTRAINT n1 NOT NULL CONSTRAINT n2 UNIQUE USING INDEX ENABLE", "NUMBER NULL",
    "NUMBER DEFAULT us.NEXTVAL NOT NULL", "NUMBER DEFAULT ON NULL legacy.us.NEXTVAL", "NUMBER(38,127) DEFAULT -1", "NUMBER DEFAULT NULL",
    "RAW(16) DEFAULT SYS_GUID()", "VARCHAR2(30) DEFAULT SYS_CONTEXT('USERENV', 'OS_USER')",
    "VARCHAR2(30) DEFAULT USER", "DATE DEFAULT TRUNC(SYSDATE) + 1", "TIMESTAMP(6) DEFAULT CURRENT_TIMESTAMP", "CLOB DEFAULT EMPTY_CLOB()",
    "DATE DEFAULT TO_DATE('01-01-2000', 'DD-MM-YYYY')", "VARCHAR2(9) DEFAULT 'a, b)' NOT NULL",
    "CHAR(1) DEFAULT 'N' CHECK (n IN ('Y', 'N'))",
    "VARCHAR2(80) CHECK (REGEXP_LIKE(n, '^[a-z]+$', 'i'))",
    "VARCHAR2(80) CONSTRAINT nn CHECK (n IS NOT NULL AND n = UPPER(n)) ENABLE NOVALIDATE",
    "CLOB CHECK (n IS JSON)", "CLOB CONSTRAINT j CHECK (n IS NOT JSON WITH UNIQUE KEYS)",
    "NUMBER CHECK (n BETWEEN 1 AND 9 OR n IS NULL) DISABLE",
    "NUMBER GENERATED ALWAYS AS (amount * 2 + NVL(id, 0)) VIRTUAL VISIBLE", "AS (UPPER(k)), k VARCHAR2(5)",
    "VARCHAR2(9) AS (SUBSTR(k, 1, 3)) NOT NULL, k CLOB",
    "NUMBER GENERATED BY DEFAULT ON NULL AS IDENTITY (START WITH 5 NOCACHE) UNIQUE",
    "NUMBER GENERATED ALWAYS AS IDENTITY MINVALUE 1 MAXVALUE 9999999999999999999999999999 INCREMENT BY 1 START WITH 1 CACHE 20 NOORDER "
    "NOCYCLE NOKEEP NOSCALE NOT NULL ENABLE", "NUMBER GENERATED ALWAYS AS IDENTITY (START WITH LIMIT VALUE)", "CHARACTER VARYING(10)",
    "CHARACTER(5)",
    '"SYS"."XMLTYPE"', "SYS.XMLTYPE", "XMLTYPE", 'VARCHAR2(20 CHAR) COLLATE "USING_NLS_COMP"', "INTERVAL YEAR(3) TO MONTH",
    "INTERVAL DAY TO SECOND",
    "VARCHAR2(20) ENCRYPT USING 'AES256' NO SALT", "NUMBER REFERENCES t ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED",
    "NUMBER UNIQUE NOT DEFERRABLE INITIALLY IMMEDIATE RELY", "UROWID", "NUMBER SORT", 'NUMBER, "Mixed" NUMBER, "DATE" DATE')
ITEMS = (
    "CHECK (id > 0 AND (amount IS NULL OR amount >= id))", "CONSTRAINT c CHECK (CASE WHEN id > 1 THEN amount ELSE 0 END >= 0) DEFERRABLE",
    'CONSTRAINT c UNIQUE ("AMOUNT", "ID") USING INDEX PCTFREE 10 INITRANS 2 MAXTRANS 255 COMPUTE STATISTICS'
    ' STORAGE(INITIAL 65536 NEXT 1048576)\n'
    '  TABLESPACE "USERS" ENABLE', "UNIQUE (amount) USING INDEX (CREATE UNIQUE INDEX i ON u (amount) TABLESPACE users)",
    'UNIQUE (amount) USING INDEX "LEGACY"."U_AMT" ENABLE', "UNIQUE (id, amount), UNIQUE (amount, id)",
    "SUPPLEMENTAL LOG DATA (PRIMARY KEY) COLUMNS", "SUPPLEMENTAL LOG GROUP g (id, amount) ALWAYS", "x" * 60 + " NUMBER")


@pytest.mark.parametrize("table", [
    ", n NUMBRE(5)", ", n SERIAL", ", n VARCHAR2", ", n VARCHAR2(5000)", ", n NUMBER(50)", ", level NUMBER", ", n NUMBER PRIMARY KEY",
    ", n NUMBER, PRIMARY KEY (n)", ", UNIQUE (nope)", ", ", ", n NUMBER INVISIBLE", ", n LONG", ", n NUMBER REFERENCES nope (id)",
    ", n NUMBER REFERENCES t (amt)", ", n NUMBER, FOREIGN KEY (n) REFERENCES t (id, amt)", ", FOREIGN KEY (nope) REFERENCES t (id)",
    ", n NUMBER, n NUMBER", *(f", n {rest}" for rest in COLUMN_FAULTS), *(f", {item}" for item in TABLE_FAULTS)])
def test_a_table_that_oracle_would_refuse_stops_the_package(table):
    assert not good_goes_on(with_ddl(table=table))


@pytest.mark.parametrize("table", [
    ", n NUMBER(*, 2) DEFAULT 0 NOT NULL", ", type VARCHAR2(4000 CHAR)", ", n TIMESTAMP(6) WITH LOCAL TIME ZONE",
    ", n NUMBER(5) REFERENCES t", ", n NUMBER CONSTRAINT fk REFERENCES legacy.t (id) ON DELETE CASCADE",
    ", up NUMBER, CONSTRAINT s FOREIGN KEY (up) REFERENCES u (id)",
    ", n INTERVAL DAY(2) TO SECOND(6)", ", n CLOB, m BLOB, k RAW(16), CHECK (id > 0)", ", n DATE DEFAULT SYSDATE, UNIQUE (id, n)",
    ", n AS (id * 2)", ", n DOUBLE PRECISION, k INTEGER", *(f", n {rest}" for rest in COLUMNS), *(f", {item}" for item in ITEMS)])
def test_an_ordinary_table_stops_nothing(table):
    assert good_goes_on(with_ddl(table=table))


@pytest.mark.parametrize("options, valid", [
    ("START WITH 10 INCREMENT BY -1 MAXVALUE 10 MINVALUE -99 NOCACHE NOCYCLE ORDER", True), ("CACHE 20 NOMAXVALUE", True),
    ("INCREMENT BY 0", False), ("FOO", False), ("CACHE 1", False), ("START WITH", False),
    ("MINVALUE 1 MAXVALUE 9999999999999999999999999999 INCREMENT BY 1 START WITH 21 CACHE 20 NOORDER NOCYCLE NOKEEP NOSCALE GLOBAL", True),
    ("START WITH +1 NOPARTITION", True), ("SCALE EXTEND SESSION", True), ("SHARING = METADATA START WITH 5", True), ("MAXVALUE 100 CYCLE",
    True),
    ("INCREMENT BY -1 MINVALUE -100 CYCLE NOCACHE", True), ("INCREMENT BY -1", True), ("MAXVALUE 99999999999999999999999999999", False),
    ("MINVALUE 10 MAXVALUE 5", False), ("MINVALUE 5 MAXVALUE 5", False), ("START WITH 1 MINVALUE 5", False), ("START WITH 10 MAXVALUE 5",
    False),
    ("START WITH -1", False), ("MAXVALUE 0", False), ("INCREMENT BY -1 START WITH 5", False), ("INCREMENT BY 10 MAXVALUE 5", False),
    ("CYCLE", False), ("INCREMENT BY -1 CYCLE", False), ("MAXVALUE 5 CYCLE", False), ("MAXVALUE 5 CYCLE CACHE 4", True),
    ("MAXVALUE 5 CYCLE CACHE 5", False),
    ("GLOBAL SESSION", False), ("ORDER NOORDER", False), ("INCREMENT BY 1.5", False), ("START WITH LIMIT VALUE", False), ("SHARING = FOO",
    False)])
def test_the_options_of_a_sequence(options, valid):
    text = package(stmt="x := sq.NEXTVAL;").replace("CREATE SEQUENCE sq;", f"CREATE SEQUENCE sq {options};")
    assert good_goes_on({"a.sql": text}) is valid


@pytest.mark.parametrize("options, valid", [
    ("TABLESPACE users PCTFREE 10 STORAGE (INITIAL 64K) NOLOGGING", True), ("ORGANIZATION INDEX COMPRESS 1", True), ("PARALLEL 4 CACHE",
    True),
    ("SEGMENT CREATION IMMEDIATE\n PCTFREE 10 PCTUSED 40 INITRANS 1 MAXTRANS 255\n NOCOMPRESS LOGGING\n TABLESPACE \"USERS\"", True),
    ("ROW STORE COMPRESS ADVANCED ENABLE ROW MOVEMENT", True), ("COMPRESS FOR OLTP", True), ("DEFAULT COLLATION \"USING_NLS_COMP\"", True),
    ("PARTITION BY RANGE (id) INTERVAL (9) (PARTITION p1 VALUES LESS THAN (9) CACHE, PARTITION p2 VALUES LESS THAN (MAXVALUE))", True),
    ("PARTITION BY LIST (id) SUBPARTITION BY HASH (amount) SUBPARTITIONS 4 (PARTITION p VALUES (1, 2))", True),
    ("PARTITION BY HASH (id) PARTITIONS 8", True),
    ("FOO", False), ("(a NUMBER)", False), ("ORGANIZATION SIDEWAYS", False), ("TABLESPACE", False),
    ("PARTITION BY RANGE (nope) (PARTITION p VALUES (1))", False),
    ("PARTITION BY HASH (id) (FOO)", False), ("LOB (nope) STORE AS SECUREFILE", False), ("ENABLE FOO", False), ("COMPRESS FOR FUN", False)])
def test_what_follows_the_columns_of_a_table(options, valid):
    files = with_ddl()
    assert good_goes_on({"a.sql": files["a.sql"].replace("amount NUMBER(8,2));", f"amount NUMBER(8,2)) {options};")}) is valid


def test_a_table_as_oracle_exports_it():
    export = """
  CREATE TABLE "LEGACY"."U"
   (<tab>"ID" NUMBER(6,0) NOT NULL ENABLE,
<tab>"AMOUNT" NUMBER(8,2) DEFAULT 0,
<tab>"DOC" CLOB,
<tab>"X" "SYS"."XMLTYPE" ,
<tab> CONSTRAINT "U_PK" PRIMARY KEY ("ID")
  USING INDEX PCTFREE 10 INITRANS 2 MAXTRANS 255 COMPUTE STATISTICS
  TABLESPACE "USERS"  ENABLE,
<tab> CONSTRAINT "U_FK" FOREIGN KEY ("AMOUNT")
<tab>  REFERENCES "LEGACY"."T" ("ID") ON DELETE CASCADE ENABLE
   ) SEGMENT CREATION DEFERRED
  PCTFREE 10 PCTUSED 40 INITRANS 1 MAXTRANS 255
 NOCOMPRESS LOGGING
  TABLESPACE "USERS"
 LOB ("DOC") STORE AS SECUREFILE (
  TABLESPACE "USERS" ENABLE STORAGE IN ROW CHUNK 8192
  NOCACHE LOGGING  NOCOMPRESS  KEEP_DUPLICATES )
 XMLTYPE COLUMN "X" STORE AS SECUREFILE BINARY XML (
  TABLESPACE "USERS" NOCACHE LOGGING ) ALLOW NONSCHEMA DISALLOW ANYSCHEMA ;
""".replace("<tab>", "\t")
    text = with_ddl()["a.sql"].replace("CREATE TABLE u (id NUMBER(6) PRIMARY KEY, amount NUMBER(8,2));", export)
    assert export in text and good_goes_on({"a.sql": text})


@pytest.mark.parametrize("added", [
    "(note VARCHAR2)", "(note NUMBRE(3))", "(note NUMBER(50))", "(note NUMBER, id NUMBER)", "(note NUMBER, note NUMBER)",
    "(note NUMBER PRIMARY KEY)",
    "(note NUMBER REFERENCES nope (id))", "(note NUMBER REFERENCES t (amt))", "(note NUMBER, UNIQUE (nope))", "(note NUMBER FOO)",
    "(note NUMBER CHECK (nope > 1))", "(note NUMBER) FOO", "(note NUMBER", "(note NUMBER,)", "note NUMBER FOO", "note NUMBER DEFAULT id",
    "note NUMBER NOT", "(note NUMBER) MODIFY (id NUMBER(9))", "(note NUMBER, CONSTRAINT c CHECK (note >))"])
def test_a_column_added_by_a_statement_that_is_not_understood_stops_the_package(added):
    stmt = "SELECT note INTO x FROM u;"
    assert good_goes_on(with_ddl(after="ALTER TABLE u ADD (note NUMBER);", stmt=stmt))
    assert not good_goes_on(with_ddl(after=f"ALTER TABLE u ADD {added};", stmt=stmt))


def test_a_virtual_column_added_later_cannot_be_written():
    virtual = "ALTER TABLE u ADD (note NUMBER GENERATED ALWAYS AS (amount * 2) VIRTUAL);"
    assert good_goes_on(with_ddl(after=virtual, stmt="SELECT note INTO x FROM u;"))
    assert not good_goes_on(with_ddl(after=virtual, stmt="UPDATE u SET note = 1;"))
    assert good_goes_on(with_ddl(after="ALTER TABLE u ADD (note NUMBER);", stmt="UPDATE u SET note = 1;"))


@pytest.mark.parametrize("statement", [
    "ALTER TABLE u ADD (CONSTRAINT c1 UNIQUE (amount) USING INDEX TABLESPACE users, CONSTRAINT c2 CHECK (amount > 0));",
    "ALTER TABLE u ADD note NUMBER DEFAULT 1 NOT NULL ADD other DATE;", "ALTER TABLE u ADD (doc CLOB) LOB (doc) STORE AS SECUREFILE;",
    "ALTER TABLE u ADD CONSTRAINT c CHECK (own_function(amount) > 0);",       # it fails, and takes nothing from the table
    "ALTER TABLE u ADD SUPPLEMENTAL LOG DATA (ALL) COLUMNS;", "ALTER TABLE u ADD (n NUMBER, m NUMBER AS (n + id), CHECK (n > id));"])
def test_what_an_alter_table_can_add(statement):
    assert good_goes_on(with_ddl(after=statement))


def test_a_foreign_key_needs_a_key_that_the_other_table_really_gets():
    def files(cat, after=""):
        text = with_ddl(table=", cat NUMBER(5) REFERENCES cat (id)")["a.sql"]
        return {"a.sql": f"CREATE TABLE cat ({cat});\n{after}\n{text}"}

    assert good_goes_on(files("id NUMBER(5) PRIMARY KEY"))
    assert good_goes_on(files("id NUMBER(5)", "ALTER TABLE cat ADD CONSTRAINT cat_pk PRIMARY KEY (id);"))
    assert not good_goes_on(files("id NUMBER(5)"))
    assert not good_goes_on(files("id NUMBER(5)", "ALTER TABLE cat ADD CONSTRAINT cat_pk PRIMARY KEY (id) FOO;"))
    assert not good_goes_on(files("id NUMBER(5) PRIMARY KEY DISABLE"))
    assert not good_goes_on(files("id VARCHAR2(5) PRIMARY KEY"))
    assert not good_goes_on(files("id NUMBER(5) PRIMARY KEY, x NUMBRE"))
    assert good_goes_on(files("id VARCHAR2(5) PRIMARY KEY", "ALTER TABLE cat MODIFY (id NUMBER(5));"))


@pytest.mark.parametrize("before, drops", [
    ("/* old\nREM x */", True), ("/* old\nPROMPT it's */", True), ("REM /* x", True), ("PROMPT it's gone", True), ("REMARK -- '", True),
    ("COMMENT ON TABLE u IS 'a\nREM b';", True), ("COMMENT ON TABLE u IS q'[it's\nREM b]';", True), ("/* REM x", None)])
def test_a_line_of_sqlplus_hides_nothing_after_it(before, drops):
    if drops is None:                                          # the upload is refused
        with pytest.raises(MigrationInputError, match="unclosed comment"):
            good_goes_on(with_ddl(after=f"{before}\nDROP TABLE u;"))
        return
    assert not good_goes_on(with_ddl(after=f"{before}\nDROP TABLE u;"))
    if drops:
        assert good_goes_on(with_ddl(after=f"{before}\nDROP TABLE other;"))


def test_dropping_the_user_drops_what_it_owns():
    assert not good_goes_on(with_ddl(after="DROP USER legacy CASCADE;"))
    assert good_goes_on(with_ddl(before="DROP USER legacy CASCADE;", after="DROP USER hr CASCADE;"))


def test_a_routine_named_like_a_table_stops_the_package():
    text = package(stmt="x := u;") + "CREATE FUNCTION u RETURN NUMBER IS BEGIN RETURN 1; END;\n/\n"
    assert good_goes_on({"a.sql": text})
    assert not good_goes_on({"a.sql": "CREATE TABLE u (id NUMBER);\n" + text})


def test_a_package_variable_that_starts_with_a_value_of_a_stopped_package():
    """The specification of the other package is broken, so this one does not compile either."""
    other = "CREATE PACKAGE bad AS k CONSTANT NUMBER := nope; END;\n/\n"
    assert not good_goes_on({"a.sql": other + package(body="g NUMBER := bad.k;")})
    assert not good_goes_on({"a.sql": other + package(spec="g NUMBER := bad.k;")})


OTHER = """CREATE PACKAGE z AS FUNCTION f RETURN NUMBER; v NUMBER := 1; END;
/
CREATE PACKAGE BODY z AS FUNCTION f RETURN NUMBER IS BEGIN RETURN 1; END; END;
/
CREATE FUNCTION h RETURN NUMBER IS BEGIN RETURN z.f; END;
/
"""
OWN = "FUNCTION own RETURN NUMBER IS BEGIN RETURN h; END;"


@pytest.mark.parametrize("parts", [
    dict(body="g NUMBER := z.f;"), dict(spec="g NUMBER := z.f;"), dict(spec="g NUMBER := h;"), dict(body="g NUMBER := z.v;"),
    dict(init="BEGIN good(z.f); "), dict(init="BEGIN good(own); ", after=OWN),
    dict(body="FUNCTION own RETURN NUMBER; g NUMBER := own;", after=OWN)], ids=str)
def test_what_runs_when_a_package_is_first_used_stops_all_of_it(parts):
    """The start values and the BEGIN block of a package run before any of its routines."""
    broken = OTHER.replace("IS BEGIN RETURN 1; END; END;", "IS BEGIN RETURN nope; END; END;")
    assert good_goes_on({"a.sql": OTHER + package(**parts)})
    report = readiness(broken + package(**parts) + CALLER)
    assert {A, GOOD, PACKAGE, "procedure:legacy.caller"} <= set(report.cannot_proceed)
    # and when the other routine fails only during the run, before or after this package is converted
    result = run({"a.sql": OTHER + package(**parts) + CALLER}, stages=FakeStages(fail={"function:legacy.z.f"}))
    if "z.v" not in str(parts):
        assert {i for i, s in statuses(result).items() if s == "passed"} & {A, GOOD, "procedure:legacy.caller"} == set()


@pytest.mark.parametrize("table", ["id NUMBER, f BFILE", "id NUMBER REFERENCES hr.x (id)", "id NUMBER"], ids=str)
def test_a_begin_block_that_uses_a_table_for_a_person_stops_the_whole_package(table):
    """The BEGIN block runs before any routine of the package, so none of them passes, and no caller."""
    text = f"CREATE TABLE odd ({table});\n" + package(body="n NUMBER;", init="BEGIN SELECT COUNT(*) INTO n FROM odd; ")
    result = statuses(run({"a.sql": text + CALLER}))
    works = table == "id NUMBER"
    assert {result[i] == "passed" for i in (A, GOOD, "procedure:legacy.caller")} == {works}, result


def test_a_routine_that_uses_a_stopped_package_stops_no_other_routine():
    broken = OTHER.replace("IS BEGIN RETURN 1; END; END;", "IS BEGIN RETURN nope; END; END;")
    assert good_goes_on({"a.sql": broken + package(stmt="x := z.f;")})
    assert good_goes_on({"a.sql": broken + package(after=OWN)})


# --- a failure found only while converting, deploying or testing


class Unsupported(FakeStages):
    """A converter that fails on ``ids`` with ``code``."""

    def __init__(self, ids, code):
        super().__init__()
        self.ids, self.code = ids, code

    def convert(self, obj, feedback=None, *, context=None, run_id=None):
        result = super().convert(obj, feedback)
        if obj.object_id not in self.ids:
            return result
        return result.model_copy(update={"compiled_ok": False, "compile_error": "refused", "failure_code": self.code})


@pytest.mark.parametrize("broken, healthy", [(A, GOOD), (GOOD, A)])       # converted before and after the other one
@pytest.mark.parametrize("code", ["deploy_failed", "translator_gap", "converter_error", "deploy_refused"])
def test_a_routine_that_may_be_invalid_takes_its_package_with_it(broken, healthy, code):
    result = run({"a.sql": package() + CALLER}, stages=Unsupported({broken}, code))
    assert statuses(result)[broken] == "needs_human"
    assert statuses(result)[healthy] in ("needs_human", "not_converted")
    assert statuses(result)["procedure:legacy.caller"] in ("needs_human", "not_converted")
    assert broken in result.outcome(healthy).reason and "is incomplete" in result.outcome(PACKAGE).reason
    assert statuses(result)["function:legacy.f"] == "passed"


def test_an_engine_failure_takes_the_package_with_it():
    result = run({"a.sql": package()}, stages=FakeStages(boom={GOOD}))
    assert statuses(result)[GOOD] == "error" and statuses(result)[A] == "needs_human"


def test_a_standalone_function_that_may_be_invalid_takes_the_package_that_uses_it():
    result = run({"a.sql": package(stmt="x := f(1);") + CALLER},
                 stages=Unsupported({"function:legacy.f"}, "deploy_failed"))
    assert {i for i, s in statuses(result).items() if s == "passed"} & {A, GOOD, "procedure:legacy.caller"} == set()


def test_a_routine_with_another_result_stops_only_what_uses_it():
    result = run({"a.sql": package()}, stages=FakeStages(fail={A}))
    assert statuses(result)[A] == "needs_human" and statuses(result)[GOOD] == "passed"


def test_a_fix_in_a_package_with_another_broken_routine_is_not_plainly_verified():
    stages = Unsupported({GOOD}, "deploy_failed")          # A passes first, then loses its pass
    stages.target_for = lambda obj: ("target", None)
    stages.deployer = SimpleNamespace(deploy=lambda code, target: SimpleNamespace(ok=True, error=None, refused=False))
    files = {"a.sql": package()}
    result = run(files, stages=stages)
    ticket = next(t for t in result.tickets if t.object_id == A)
    checked = verify_fix(result, ticket.ticket_id, "CREATE ...", sources=sources(files), env=ENV, engine=engine(stages))
    assert checked.status is TicketStatus.VERIFIED_IMPACT_INCOMPLETE and GOOD in checked.reason


# --- what worked goes on working


def test_the_sample_package_is_unchanged():
    report = analyse(sources(SAMPLE)).readiness
    assert report.cannot_proceed == [] and not any("incomplete" in f.detail for f in report.findings)


def test_two_stopped_objects_in_a_row_name_the_first_one_only():
    """The contract refuses a run in which a named blocker is itself blocked; the whole run was lost."""
    text = ("CREATE PROCEDURE a1 IS n NUMBER; BEGIN SELECT 1 INTO n FROM nope1; END;\n/\n"
            "CREATE PROCEDURE a2 IS n NUMBER; BEGIN a1; SELECT 1 INTO n FROM nope2; END;\n/\n"
            "CREATE PROCEDURE a3 IS BEGIN a2; END;\n/\n")
    result = run({"a.sql": text})
    assert result.outcome("procedure:legacy.a3").blocked_by == ["procedure:legacy.a1"]


def test_db_no_routine_of_a_broken_package_passes(scratch_db):  # noqa: F811
    """Through the real converter and PostgreSQL, where the healthy routine works on its own."""
    def ends(expression):
        source = ("CREATE PACKAGE q AS FUNCTION one (a NUMBER) RETURN NUMBER; FUNCTION two RETURN NUMBER; END;\n/\n"
                  "CREATE PACKAGE BODY q AS\n  FUNCTION one (a NUMBER) RETURN NUMBER IS x NUMBER := 1;\n  BEGIN\n"
                  f"    IF a < 0 THEN x := {expression}; END IF;\n    RETURN x;\n  END one;\n"
                  "  FUNCTION two RETURN NUMBER IS\n  BEGIN\n    RETURN 2;\n  END two;\nEND q;\n/\n")
        found = run_demo_migration([SourceFile.of("q.sql", source)], admin_url=ADMIN_URL, pv_env="development",
                                   run_id="pv-" + "0" * 32)
        return [found.outcome(f"function:legacy.q.{name}").status.value for name in ("one", "two")]

    assert ends("a") == ["passed_needs_review"] * 2
    assert ends("nope") == ["not_converted"] * 2


def test_a_package_that_cannot_be_read_is_still_refused():
    with pytest.raises(MigrationInputError):
        readiness(package(stmt="IF x = 1 THEN NULL;"))
