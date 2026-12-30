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
    'x := NVL(NULL, 1);',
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
    result = run({"a.sql": text})
    assert statuses(result)[GOOD] == statuses(result)["procedure:legacy.caller"] == "not_converted"


def test_a_function_that_calls_itself_is_understood():
    itself = "CREATE FUNCTION down (n NUMBER) RETURN NUMBER IS BEGIN IF n < 1 THEN RETURN 0; END IF; RETURN down(n - 1); END;\n/\n"
    assert GOOD in readiness(itself + package(stmt="x := down(3);")).can_proceed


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
