"""OC-34: a handler that catches an error after its block changed data is never converted silently.

Oracle undoes only the failed statement; a PL/pgSQL block with an EXCEPTION section undoes everything since
its BEGIN. Such code must go to review, and harmless handlers must keep converting."""

from __future__ import annotations

import pytest

from app.contracts import Route
from app.migration.caught_errors import RoutineEffects, caught_changes
from app.migration.converter import OracleToPostgresConverter
from app.migration.features import mask_oracle
from app.orchestration.pipeline import analyse
from app.orchestration.run_result import routes_for
from app.contracts.pipeline import SourceFile
from app.parsers.oracle_parser import parse_sources
from app.validation.triage import routing_reasons
from tests import caught_errors_model as model

CODE = "CAUGHT_ERROR_UNDO"
TABLES = """
CREATE TABLE emp (emp_id NUMBER(6) PRIMARY KEY, ename VARCHAR2(40), salary NUMBER(10,2));
CREATE TABLE log_t (id NUMBER(6), msg VARCHAR2(200));
CREATE SEQUENCE emp_seq;
"""
UPDATE = "UPDATE emp SET salary = salary + 1 WHERE emp_id = p_id;"
INSERT = "INSERT INTO emp (emp_id) VALUES (p_id);"
LOG = "INSERT INTO log_t (id) VALUES (p_id);"
SELECT = "SELECT salary INTO v FROM emp WHERE emp_id = p_id;"
IGNORE = "EXCEPTION WHEN OTHERS THEN NULL;"


def proc(body: str, name: str = "p", decls: str = "v NUMBER;") -> str:
    return (f"CREATE OR REPLACE PROCEDURE {name}(p_id IN NUMBER, p_status OUT VARCHAR2) IS\n  {decls}\nBEGIN\n"
            f"{body}\nEND {name};\n/\n")


def reasons(*code: str) -> dict[str, str]:
    objects = parse_sources({"01.sql": TABLES, "02.sql": "\n".join(code)})
    routes = routes_for(objects)
    found = {o.name: r for o in objects if "Oracle keeps" in (r := routing_reasons(objects).get(o.object_id, ""))}
    for obj in objects:
        if obj.name in found:
            assert routes[obj.object_id] is Route.REVIEW
    return found


STOPPED = {
    "update, then insert": f"{UPDATE}\n{INSERT}\nEXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL;",
    "update, then select into": f"{UPDATE}\n{SELECT}\nEXCEPTION WHEN NO_DATA_FOUND THEN NULL;",
    "update, then raise": f"{UPDATE}\nIF p_id = 1 THEN RAISE NO_DATA_FOUND; END IF;\nEXCEPTION WHEN NO_DATA_FOUND THEN NULL;",
    "update, then a value that may not fit": f"{UPDATE}\nv := p_id / 0;\n{IGNORE}",
    "handler logs and goes on": f"{UPDATE}\n{INSERT}\nEXCEPTION WHEN OTHERS THEN {LOG}",
    "handler logs, then raises again": f"{UPDATE}\n{INSERT}\nEXCEPTION WHEN OTHERS THEN {LOG} RAISE;",
    "handler raises only sometimes": f"{UPDATE}\n{INSERT}\nEXCEPTION WHEN OTHERS THEN IF p_id = 1 THEN RAISE; END IF;",
    "one handler of two raises again":
        f"{UPDATE}\n{INSERT}\nEXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; WHEN OTHERS THEN RAISE;",
    "handler in a loop, two statements":
        f"FOR i IN 1..3 LOOP BEGIN {UPDATE} {INSERT} {IGNORE} END; END LOOP;",
    "loop inside the block": f"FOR i IN 1..3 LOOP {LOG} END LOOP;\n{IGNORE}",
    "cursor loop inside the block": f"FOR r IN (SELECT emp_id FROM emp) LOOP {LOG} END LOOP;\n{IGNORE}",
    "change in an inner block": f"BEGIN {UPDATE} END;\n{INSERT}\n{IGNORE}",
    "inner block raises again, outer catches":
        f"BEGIN {UPDATE} {INSERT} EXCEPTION WHEN OTHERS THEN RAISE; END;\n{IGNORE}",
    "inner handler catches something else":
        f"{UPDATE}\nBEGIN {SELECT} EXCEPTION WHEN TOO_MANY_ROWS THEN NULL; END;\nEXCEPTION WHEN NO_DATA_FOUND THEN NULL;",
    "change in an inner handler":
        f"BEGIN {SELECT} EXCEPTION WHEN NO_DATA_FOUND THEN {LOG} END;\n{INSERT}\n{IGNORE}",
    "locked rows": f"SELECT salary INTO v FROM emp WHERE emp_id = p_id FOR UPDATE;\n{INSERT}\n{IGNORE}",
    "change in one branch": f"IF p_id = 1 THEN {UPDATE} END IF;\n{INSERT}\n{IGNORE}",
    "change in a case branch":
        f"CASE WHEN p_id = 1 THEN {UPDATE} ELSE NULL; END CASE;\n{INSERT}\n{IGNORE}",
    "FORALL": f"FORALL i IN 1..3 {INSERT}\n{IGNORE}",
    "dynamic SQL": f"EXECUTE IMMEDIATE 'DELETE FROM emp';\n{INSERT}\n{IGNORE}",
    "text too long for the variable": f"{UPDATE}\nw := 'abcdef';\n{IGNORE}",
    "left by EXIT, the body ends in RETURN":
        f"FOR i IN 1..3 LOOP {UPDATE} IF p_id = 1 THEN EXIT; END IF; RETURN; END LOOP;\n{INSERT}\n"
        "EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL;",
    "the same in WHILE, the body ends in RAISE":
        f"WHILE p_id > 1 LOOP {UPDATE} IF p_id = 1 THEN EXIT; END IF; RAISE TOO_MANY_ROWS; END LOOP;\n{INSERT}\n"
        "EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL;",
    "a plain loop left by EXIT WHEN":
        f"LOOP {UPDATE} EXIT WHEN p_id = 1; RETURN; END LOOP;\n{INSERT}\n{IGNORE}",
    "EXIT of an outer loop":
        f"<<a>> LOOP LOOP {UPDATE} EXIT a; END LOOP; RETURN; END LOOP a;\n{INSERT}\n{IGNORE}",
    "EXIT from a handler":
        f"LOOP BEGIN {SELECT} RETURN; EXCEPTION WHEN NO_DATA_FOUND THEN {LOG} EXIT; END; END LOOP;\n{INSERT}\n{IGNORE}",
    "CONTINUE, then the next turn fails":
        f"FOR i IN 1..3 LOOP {UPDATE} CONTINUE WHEN p_id = 1; RETURN; END LOOP;\n{IGNORE}",
    "CONTINUE of an outer loop":
        f"<<a>> FOR i IN 1..3 LOOP LOOP {INSERT} CONTINUE a; END LOOP; END LOOP;\n{IGNORE}",
    "a condition that converts": f"{UPDATE}\nIF w = 1 THEN NULL; END IF;\n{IGNORE}",
    "a condition with arithmetic": f"{UPDATE}\nIF p_id / v > 1 THEN NULL; END IF;\n{IGNORE}",
    "a CASE selector that converts": f"{UPDATE}\nCASE w WHEN 1 THEN NULL; ELSE NULL; END CASE;\n{IGNORE}",
    "a loop to a variable, which can be null": f"{UPDATE}\nFOR i IN 1..v LOOP NULL; END LOOP;\n{IGNORE}",
    "a value that may not fit in an inner declaration":
        f"{UPDATE}\nDECLARE d NUMBER(1) := p_id; BEGIN NULL; END;\n{IGNORE}",
    "text whose bytes may not fit": f"{UPDATE}\nw := '\u00e4\u00f6';\n{IGNORE}",
    "PUT_LINE of a call": f"{UPDATE}\nDBMS_OUTPUT.PUT_LINE(TO_NUMBER(w));\n{IGNORE}",
    "nextval between": f"{UPDATE}\nv := emp_seq.NEXTVAL;\n{INSERT}\n{IGNORE}",
}


@pytest.mark.parametrize("body", STOPPED.values(), ids=STOPPED)
def test_a_change_before_a_caught_error_goes_to_review(body):
    assert "p" in reasons(proc(body, decls="v NUMBER; w VARCHAR2(3);"))


HARMLESS = {
    "a single select into": f"{SELECT}\nEXCEPTION WHEN NO_DATA_FOUND THEN p_status := 'none';",
    "select into, then one change": f"{SELECT}\n{UPDATE}\nEXCEPTION WHEN NO_DATA_FOUND THEN p_status := 'none';",
    "one change": f"{INSERT}\nEXCEPTION WHEN DUP_VAL_ON_INDEX THEN {UPDATE}",
    "one change, then a literal that fits": f"{INSERT}\np_status := 'ok';\nEXCEPTION WHEN OTHERS THEN p_status := 'ko';",
    "one change, then return": f"{INSERT}\nRETURN;\n{IGNORE}",
    "an error no later statement raises": f"{SELECT}\n{UPDATE}\n{INSERT}\nEXCEPTION WHEN NO_DATA_FOUND THEN NULL;",
    "the usual fix, a block of its own": f"{UPDATE}\nBEGIN {INSERT} EXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL; END;",
    "one change for each turn of a loop": f"FOR i IN 1..3 LOOP BEGIN {INSERT} {IGNORE} END; END LOOP;",
    "raises again": f"{UPDATE}\n{INSERT}\nEXCEPTION WHEN OTHERS THEN v := 0; RAISE;",
    "lock, then only errors the handler does not catch":
        f"SELECT salary INTO v FROM emp WHERE emp_id = p_id FOR UPDATE;\nv := v * 2;\n{UPDATE}\n"
        "EXCEPTION WHEN NO_DATA_FOUND THEN p_status := 'none';",
    "either one change or the other": f"IF p_id = 1 THEN {UPDATE} ELSE {INSERT} END IF;\n{IGNORE}",
    "return after the change": f"IF p_id = 1 THEN {UPDATE} RETURN; END IF;\n{INSERT}\n{IGNORE}",
    "a number compared": f"{INSERT}\nIF p_id > 5 AND NOT (v = -1 OR p_id <= v) THEN NULL; END IF;\n{IGNORE}",
    "a test for NULL": f"{INSERT}\nIF v IS NOT NULL THEN p_status := 'ok'; END IF;\n{IGNORE}",
    "a plain loop with one change in a block of its own":
        f"LOOP BEGIN {INSERT} {IGNORE} END; EXIT WHEN p_id = 1; END LOOP;",
    "a plain loop left after its only change": f"LOOP {INSERT} EXIT; END LOOP;\n{IGNORE}",
    "a loop with numbers after the change": f"{INSERT}\nFOR i IN 1..3 LOOP NULL; END LOOP;\n{IGNORE}",
    "nextval is not undone in Oracle or PostgreSQL": f"v := emp_seq.NEXTVAL;\n{INSERT}\n{IGNORE}",
}


@pytest.mark.parametrize("body", HARMLESS.values(), ids=HARMLESS)
def test_a_harmless_handler_is_not_stopped(body):
    code = proc(body)
    assert reasons(code) == {}
    objects = parse_sources({"01.sql": TABLES, "02.sql": code})
    # a routine that keeps a sequence number goes to a person for that (SEQUENCE_PASSED_ON), not for its handler
    assert routes_for(objects)["procedure:legacy.p"] is (Route.REVIEW if "NEXTVAL" in body else Route.RULES)


ONE = proc(UPDATE, "one_change", "")
TWO = proc(f"{UPDATE}\n{INSERT}", "two_changes", "")
READS = proc(SELECT, "only_reads")


@pytest.mark.parametrize("helper, call, stopped", [
    (ONE, "one_change(p_id, p_status);", True),        # copying p_status back can still fail
    (TWO, "two_changes(p_id, p_status);", True),
    (READS, "only_reads(p_id, p_status);", False),
    (READS, f"{UPDATE} only_reads(p_id, p_status);", True),
    (ONE, f"one_change(p_id, p_status); {INSERT}", True),
    (TWO + proc("two_changes(p_id, p_status);", "middle", ""), "middle(p_id, p_status);", True),
    (proc(f"{UPDATE}\n{INSERT}\nEXCEPTION WHEN OTHERS THEN RAISE;", "again"), "again(p_id, p_status);", True),
    (proc("again(p_id, p_status);\n" + UPDATE, "again", ""), "again(p_id, p_status);", True),       # recursion
])
def test_calls_are_followed(helper, call, stopped):
    assert ("p" in reasons(helper, proc(f"{call}\n{IGNORE}"))) is stopped


def test_a_call_with_one_change_and_no_out_argument_is_atomic():
    helper = f"CREATE OR REPLACE PROCEDURE add_one(p_id IN NUMBER) IS\nBEGIN\n{INSERT}\nEND add_one;\n/\n"
    assert reasons(helper, proc(f"add_one(p_id);\n{IGNORE}")) == {}
    assert "p" in reasons(helper, proc(f"add_one(p_id);\nadd_one(p_id);\n{IGNORE}"))
    assert "p" in reasons(helper, proc(f"legacy.add_one(p_id);\n{INSERT}\n{IGNORE}"))


def test_a_function_that_changes_data_counts_in_an_expression():
    helper = (f"CREATE OR REPLACE FUNCTION add_f(p_id IN NUMBER) RETURN NUMBER IS\nBEGIN\n{INSERT}\nRETURN 1;\n"
              "END add_f;\n/\n")
    assert "p" in reasons(helper, proc(f"v := add_f(p_id);\n{LOG}\n{IGNORE}"))


def test_package_members_are_followed():
    package = f"""CREATE OR REPLACE PACKAGE emp_pkg AS
  PROCEDURE outer_p(p_id IN NUMBER);
END emp_pkg;
/
CREATE OR REPLACE PACKAGE BODY emp_pkg AS
  PROCEDURE both(p_id IN NUMBER) IS
  BEGIN
    {UPDATE}
    {INSERT}
  END both;
  PROCEDURE outer_p(p_id IN NUMBER) IS
  BEGIN
    both(p_id);
  EXCEPTION
    WHEN DUP_VAL_ON_INDEX THEN NULL;
  END outer_p;
END emp_pkg;
/
"""
    assert set(reasons(package)) == {"outer_p"}
    assert set(reasons(package, proc(f"emp_pkg.both(p_id);\n{IGNORE}"))) == {"outer_p", "p"}


TRIGGER = """CREATE OR REPLACE TRIGGER emp_trg BEFORE INSERT ON emp FOR EACH ROW
DECLARE
  v NUMBER;
BEGIN
  %s
END;
/
"""


def test_a_message_after_the_change_does_not_stop_it():
    for message in ("'saved'", "v"):
        assert reasons(proc(f"{INSERT}\nDBMS_OUTPUT.PUT_LINE({message});\n{IGNORE}")) == {}


def test_a_function_checks_its_return_value():
    code = ("CREATE OR REPLACE FUNCTION f(p_id IN NUMBER) RETURN NUMBER IS\n  t VARCHAR2(9);\nBEGIN\n"
            f"{INSERT}\nRETURN t;\nEXCEPTION WHEN OTHERS THEN RETURN 0;\nEND f;\n/\n")
    assert "f" in reasons(code)
    assert reasons(code.replace("RETURN t;", "RETURN p_id;")) == {}


def test_a_raised_exception_with_an_error_number_is_caught_by_that_error_s_handler():
    body = f"{UPDATE}\nIF p_id = 1 THEN RAISE e_dup; END IF;\nEXCEPTION WHEN DUP_VAL_ON_INDEX THEN NULL;"
    assert "p" in reasons(proc(body, decls="e_dup EXCEPTION; PRAGMA EXCEPTION_INIT(e_dup, -1);"))


def test_random_control_flow_has_no_missed_case():
    """caught_errors_model runs each program by both databases' rules: whenever they can differ, a routine of
    the program must be stopped."""
    diverging = 0
    for seed in range(1000):
        routines, source = model.program(seed)
        if not model.diverges(routines, seed, 40):
            continue
        diverging += 1
        objects = parse_sources({"1.sql": source})
        effects = RoutineEffects(objects)
        found = [caught_changes(mask_oracle(o.source_code, keep_positions=True), effects, None, o.source_code)
                 for o in objects if o.type.value in ("function", "procedure", "trigger")]
        assert len(found) == 4 and None not in found, source
        assert any(found), f"seed {seed} is missed:\n{source}"
    assert diverging >= 60


def test_a_trigger_body_is_checked_like_a_routine():
    body = "INSERT INTO log_t (id) VALUES (1); SELECT id INTO v FROM log_t WHERE id = 2;"
    assert "emp_trg" in reasons(TRIGGER % f"{body} EXCEPTION WHEN NO_DATA_FOUND THEN NULL;")
    assert reasons(TRIGGER % "SELECT id INTO v FROM log_t WHERE id = 2; EXCEPTION WHEN NO_DATA_FOUND THEN NULL;") == {}


def test_an_error_from_a_trigger_reaches_the_handler():
    code = proc(f"{LOG}\n{INSERT}\nEXCEPTION WHEN NO_DATA_FOUND THEN NULL;")
    assert reasons(code) == {}
    assert "p" in reasons(TRIGGER % "SELECT id INTO v FROM log_t WHERE id = 2;", code)


def test_a_change_with_its_trigger_is_one_statement():
    trigger = TRIGGER % "INSERT INTO log_t (id) VALUES (1); SELECT id INTO v FROM log_t WHERE id = 2;"
    assert reasons(trigger, proc(f"{INSERT}\n{IGNORE}")) == {}


def test_a_user_exception_is_caught_by_its_own_handler_only():
    body = f"{SELECT}\nIF v = 0 THEN RAISE e_none; END IF;\n{UPDATE}\n{INSERT}\nEXCEPTION WHEN e_none THEN NULL;"
    assert reasons(proc(body, decls="v NUMBER; e_none EXCEPTION;")) == {}
    late = f"{UPDATE}\nIF v = 0 THEN RAISE e_none; END IF;\nEXCEPTION WHEN e_none THEN NULL;"
    assert "p" in reasons(proc(late, decls="v NUMBER; e_none EXCEPTION;"))
    init = "v NUMBER; e_none EXCEPTION; PRAGMA EXCEPTION_INIT(e_none, -2291);"
    assert "p" in reasons(proc(body, decls=init))


def test_the_finding_names_the_lines_and_nothing_is_deployed():
    code = proc(f"{UPDATE}\n{INSERT}\nEXCEPTION\nWHEN DUP_VAL_ON_INDEX THEN NULL;")
    found = analyse([SourceFile.of("01.sql", TABLES), SourceFile.of("02.sql", code)])
    finding = next(f for f in found.readiness.findings if f.detail.startswith(CODE))
    assert (finding.object_id, finding.line) == ("procedure:legacy.p", 4)
    assert "line 4" in finding.detail and "line 5" in finding.detail and "line 7" in finding.detail

    class NoDeploy:
        def deploy(self, *a, **k):
            raise AssertionError("must not be deployed")

    obj = next(o for o in found.objects if o.name == "p")
    result = OracleToPostgresConverter(objects=found.objects, deployer=NoDeploy()).convert(obj)
    assert result.failure_code == "review_required" and result.needs_review and not result.compiled_ok


def test_code_that_cannot_be_read_is_not_passed():
    trigger = ("CREATE OR REPLACE TRIGGER emp_trg BEFORE INSERT ON emp FOR EACH ROW\nBEGIN\n  IF 1 = 1 THEN\n"
               "  INSERT INTO log_t (id) VALUES (1);\nEXCEPTION WHEN OTHERS THEN NULL;\nEND;\n/\n")
    assert "emp_trg" in reasons(trigger)
    glued = proc(f"{UPDATE}\n{INSERT}\nEXCEPTION/* a */WHEN OTHERS THEN NULL;")     # the parser drops the comment
    assert "p" in reasons(glued)


def test_a_long_chain_of_calls_and_recursion_end():
    chain = [proc(f"c{i + 1}(p_id, p_status);", f"c{i}", "") for i in range(300)]
    chain.append(proc(f"{UPDATE}\n{INSERT}\nc0(p_id, p_status);", "c300", ""))
    chain.append(proc(f"c0(p_id, p_status);\n{IGNORE}"))
    objects = parse_sources({"01.sql": TABLES, "02.sql": "\n".join(chain)})
    assert routes_for(objects)["procedure:legacy.p"] is Route.REVIEW


# --- RETURNING ... INTO a variable that may not hold the value -------------------------------------

def findings_in_p(objects):
    source = next(o.source_code for o in objects if o.name == "p")
    return caught_changes(mask_oracle(source, keep_positions=True), RoutineEffects(objects))


def returning(statement: str, decls: str, handler: str = IGNORE) -> str:
    return proc(f"{statement}\n{handler}", decls=decls)


SET = "UPDATE emp SET salary = 1 WHERE emp_id = p_id"
MAY_NOT_FIT = {
    "a smaller number": (f"{SET} RETURNING salary INTO v;", "v NUMBER(3);"),
    "fewer decimals": (f"{SET} RETURNING salary INTO v;", "v NUMBER(10,1);"),
    "fewer digits, more decimals": (f"{SET} RETURNING salary INTO v;", "v NUMBER(10,4);"),
    "an integer": (f"{SET} RETURNING salary INTO v;", "v PLS_INTEGER;"),
    "a shorter text": (f"{SET} RETURNING ename INTO v;", "v VARCHAR2(39);"),
    "text into a number": (f"{SET} RETURNING ename INTO v;", "v NUMBER;"),
    "a number into text": (f"{SET} RETURNING salary INTO v;", "v VARCHAR2(200);"),
    "bytes for a column whose unit is not known": (f"{SET} RETURNING ename INTO v;", "v VARCHAR2(40 BYTE);"),
    "NOT NULL": (f"{SET} RETURNING salary INTO v;", "v NUMBER NOT NULL := 0;"),
    "NOT NULL with the column's type": (f"{SET} RETURNING salary INTO v;", "v emp.salary%TYPE NOT NULL := 0;"),
    "another column's type": (f"{SET} RETURNING salary INTO v;", "v emp.emp_id%TYPE;"),
    "another table's column": (f"{SET} RETURNING emp_id INTO v;", "v log_t.id%TYPE;"),
    "an expression": (f"{SET} RETURNING salary * 2 INTO v;", "v NUMBER;"),
    "a column that is not in the upload": (f"{SET} RETURNING bonus INTO v;", "v NUMBER;"),
    "a table that is not in the upload": ("DELETE FROM other WHERE x = 1 RETURNING x INTO v;", "v NUMBER;"),
    "the second of two": (f"{SET} RETURNING emp_id, ename INTO v, w;", "v NUMBER; w VARCHAR2(3);"),
    "a record": (f"{SET} RETURNING emp_id, ename INTO r;", "r emp%ROWTYPE;"),
    "a field of a record type": (f"{SET} RETURNING ename INTO r.n;", "TYPE t IS RECORD (n VARCHAR2(3)); r t;"),
    "another field": (f"{SET} RETURNING ename INTO r.salary;", "r emp%ROWTYPE;"),
    "BULK COLLECT": (f"{SET} RETURNING ename BULK COLLECT INTO t;", "TYPE x IS TABLE OF VARCHAR2(3); t x;"),
    "an OUT parameter": (f"{SET} RETURNING ename INTO p_status;", "v NUMBER;"),
    "a package variable": (f"{SET} RETURNING ename INTO some_pkg.g_name;", "v NUMBER;"),
    "an unknown name": (f"{SET} RETURNING ename INTO g_name;", "v NUMBER;"),
    "INSERT": ("INSERT INTO emp (emp_id) VALUES (p_id) RETURNING ename INTO v;", "v VARCHAR2(3);"),
    "DELETE": ("DELETE FROM emp WHERE emp_id = p_id RETURNING ename INTO v;", "v VARCHAR2(3);"),
    "DELETE without FROM": ("DELETE emp WHERE emp_id = p_id RETURNING ename INTO v;", "v VARCHAR2(3);"),
    "RETURN": (f"{SET} RETURN ename INTO v;", "v VARCHAR2(3);"),
    "a cursor with the table's name": (f"{SET} RETURNING ename INTO r.ename;",
                                       "CURSOR emp IS SELECT 'a' ename FROM log_t; r emp%ROWTYPE;"),
    "a record with the table's name": (f"{SET} RETURNING ename INTO v;",
                                       "TYPE t IS RECORD (ename VARCHAR2(1)); emp t; v emp.ename%TYPE;"),
    "a comment after RETURNING": (f"{SET} RETURNING/* a */ename INTO v;", "v VARCHAR2(3);"),   # the parser drops it
    "a comment before INTO": (f"{SET} RETURNING ename/* a */INTO v;", "v VARCHAR2(3);"),
    "a variable of an inner block": (f"DECLARE v VARCHAR2(3); BEGIN {SET} RETURNING ename INTO v; END;",
                                     "v VARCHAR2(40);"),
    "a quoted column": (f'{SET} RETURNING "Ename" INTO v;', "v emp.ename%TYPE;"),
    "a quoted table": ('UPDATE "Emp" SET salary = 1 RETURNING ename INTO v;', "v emp.ename%TYPE;"),
}


@pytest.mark.parametrize("statement, decls", MAY_NOT_FIT.values(), ids=MAY_NOT_FIT)
def test_returning_into_a_variable_that_may_not_fit_goes_to_review(statement, decls):
    objects = parse_sources({"01.sql": TABLES, "02.sql": returning(statement, decls)})
    assert routes_for(objects)["procedure:legacy.p"] is Route.REVIEW
    found = findings_in_p(objects)
    assert [(c.change == c.failure, c.unverified) for c in found] == [(True, True)]


FITS = {
    "the column's own type": (f"{SET} RETURNING ename INTO v;", "v emp.ename%TYPE;"),
    "the same with an alias": (
        "UPDATE emp e SET e.salary = 1 WHERE e.emp_id = p_id RETURNING e.ename INTO v;", "v emp.ename%TYPE := 'a';"),
    "a field of the table's row": (f"{SET} RETURNING ename INTO r.ename;", "r emp%ROWTYPE;"),
    "a number without a size": (f"{SET} RETURNING salary INTO v;", "v NUMBER;"),
    "the same size": (f"{SET} RETURNING salary INTO v;", "v NUMBER(10,2);"),
    "a larger number": (f"{SET} RETURNING emp_id, salary INTO v, w;", "v INTEGER; w NUMBER(12,3);"),
    "a number that fits an integer": (f"{SET} RETURNING emp_id INTO v;", "v PLS_INTEGER;"),
    "the same length": (f"{SET} RETURNING ename INTO v;", "v VARCHAR2(40);"),
    "the length in letters": (f"{SET} RETURNING ename INTO v;", "v VARCHAR2(40 CHAR);"),
    "four bytes a letter": (f"{SET} RETURNING ename INTO v;", "v VARCHAR2(160 BYTE);"),
    "INSERT": ("INSERT INTO emp (emp_id) VALUES (p_id) RETURNING emp_id INTO v;", "v NUMBER;"),
    "INSERT with a schema": ("INSERT INTO legacy.emp (emp_id) VALUES (p_id) RETURNING emp_id INTO v;", "v NUMBER;"),
    "DELETE": ("DELETE FROM emp WHERE emp_id = p_id RETURN emp_id INTO v;", "v NUMBER;"),
}


@pytest.mark.parametrize("statement, decls", FITS.values(), ids=FITS)
def test_returning_into_a_variable_that_fits_still_converts(statement, decls):
    objects = parse_sources({"01.sql": TABLES, "02.sql": returning(statement, decls)})
    assert routes_for(objects)["procedure:legacy.p"] is Route.RULES, routing_reasons(objects)


SMALL = f"{SET} RETURNING ename INTO w;"
SMALL_DECLS = "w VARCHAR2(3); v NUMBER;"


def test_returning_without_a_handler_that_can_catch_the_error_is_not_affected():
    for handler in ("", "EXCEPTION WHEN NO_DATA_FOUND THEN NULL;", "EXCEPTION WHEN OTHERS THEN RAISE;"):
        assert reasons_any(returning(SMALL, SMALL_DECLS, handler)) == set(), handler
    alone = proc(SMALL, "helper", SMALL_DECLS)
    assert reasons_any(alone, proc("helper(p_id, p_status);")) == set()


def reasons_any(*code: str) -> set[str]:
    """The stopped routines, whichever words the reason has."""
    objects = parse_sources({"01.sql": TABLES, "02.sql": "\n".join(code)})
    return {o.name for o in objects if CODE.lower() in str(routing_reasons(objects).get(o.object_id, "")).lower()
            or "handler" in routing_reasons(objects).get(o.object_id, "")}


def test_a_handler_further_out_counts():
    assert "p" in reasons_any(returning(f"BEGIN {SMALL} END;", SMALL_DECLS))
    assert "p" in reasons_any(returning(f"BEGIN {SMALL} EXCEPTION WHEN NO_DATA_FOUND THEN NULL; END;", SMALL_DECLS))
    assert "p" in reasons_any(returning(f"BEGIN {SMALL} EXCEPTION WHEN OTHERS THEN RAISE; END;", SMALL_DECLS))
    helper = proc(SMALL, "helper", SMALL_DECLS)
    assert reasons_any(helper, proc(f"helper(p_id, p_status);\n{IGNORE}")) == {"p"}


def test_several_rows_for_one_variable_are_an_error_too():
    body = f"{LOG}\n{SET} RETURNING salary INTO v;\nEXCEPTION WHEN TOO_MANY_ROWS THEN NULL;"
    assert "p" in reasons(proc(body))


def test_the_reason_does_not_say_what_oracle_keeps():
    for body in (SMALL, f"BEGIN {SMALL} EXCEPTION WHEN OTHERS THEN RAISE; END;", "helper(p_id);"):
        helper = proc(SMALL, "helper", SMALL_DECLS).replace(", p_status OUT VARCHAR2", "")
        objects = parse_sources({"01.sql": TABLES, "02.sql": helper
                                 + returning(body, SMALL_DECLS)})
        reason = routing_reasons(objects)["procedure:legacy.p"]
        assert "RETURNING" in reason and "what Oracle keeps was not verified" in reason
        assert "Oracle keeps what" not in reason
    # a change of its own before it is known to be lost, whatever happens to the second one
    assert "p" in reasons(returning(f"{LOG}\n{SMALL}", SMALL_DECLS))


def test_a_variable_of_the_package_goes_to_review():
    package = f"""CREATE OR REPLACE PACKAGE k AS
  PROCEDURE a(p_id IN NUMBER);
END k;
/
CREATE OR REPLACE PACKAGE BODY k AS
  g VARCHAR2(40);
  PROCEDURE a(p_id IN NUMBER) IS
  BEGIN
    {SET} RETURNING ename INTO g;
  EXCEPTION WHEN OTHERS THEN NULL;
  END a;
END k;
/
"""
    assert "a" in reasons_any(package)


def test_types_whose_size_is_not_what_it_seems():
    tables = """CREATE TABLE t (a LONG, b NUMBER(*,2), c NUMBER, d CHAR(3), e DATE, f VARCHAR2(5 CHAR), g VARCHAR2(8 BYTE));
"""
    cases = {("a", "NUMBER"): False, ("b", "NUMBER(38,2)"): True, ("b", "NUMBER(38)"): False, ("c", "NUMBER(38)"): False,
             ("c", "DECIMAL"): False, ("d", "VARCHAR2(3)"): True, ("d", "VARCHAR2(2)"): False, ("e", "DATE"): True,
             ("f", "VARCHAR2(5)"): False, ("f", "VARCHAR2(20)"): True, ("g", "VARCHAR2(8)"): True,
             ("g", "VARCHAR2(7 CHAR)"): False}
    for (column, declared), fits in cases.items():
        code = (f"CREATE PROCEDURE p IS\n v {declared};\nBEGIN\nDELETE FROM t RETURNING {column} INTO v;\n"
                "EXCEPTION WHEN VALUE_ERROR THEN NULL;\n"
                "END p;\n/\n")
        objects = parse_sources({"01.sql": tables, "02.sql": code})
        found = findings_in_p(objects)
        assert (found == []) is fits, (column, declared)


# --- RETURNING ... INTO single variables from several rows -----------------------------------------

KEYS = """CREATE TABLE two (a NUMBER(6), b VARCHAR2(9), c NUMBER, d DATE, CONSTRAINT two_pk PRIMARY KEY (a, b));
CREATE TABLE txt (code VARCHAR2(9) PRIMARY KEY, c NUMBER);
CREATE TABLE off (id NUMBER PRIMARY KEY DISABLE, c NUMBER);
CREATE TABLE late_k (id NUMBER, c NUMBER, PRIMARY KEY (id) DEFERRABLE);
CREATE TABLE uq (id NUMBER UNIQUE, c NUMBER);
CREATE VIEW emp_v AS SELECT emp_id, salary FROM emp;
"""
ONE_DECLS = ("v NUMBER; t VARCHAR2(9); r emp%ROWTYPE; k emp.emp_id%TYPE; bd BINARY_DOUBLE; salary NUMBER; "
             "TYPE l IS TABLE OF NUMBER; arr l;")


def one_row_stops(statement: str, handler: str = "TOO_MANY_ROWS") -> bool:
    code = returning(statement, ONE_DECLS, f"EXCEPTION WHEN {handler} THEN NULL;")
    found = findings_in_p(parse_sources({"01.sql": TABLES + KEYS, "02.sql": code}))
    assert found is not None and all(c.unverified for c in found)
    return bool(found)


@pytest.mark.parametrize("statement", [
    "INSERT INTO emp (emp_id, ename) VALUES (p_id, (SELECT 'a' FROM dual)) RETURNING emp_id INTO v;",
    "INSERT INTO emp VALUES r RETURNING emp_id INTO v;",
    "UPDATE emp SET salary = 1 WHERE emp_id = p_id RETURNING salary INTO v;",
    "UPDATE emp e SET e.salary = 1 WHERE 5 = e.emp_id AND e.ename LIKE 'a%' RETURNING e.salary INTO v;",
    "DELETE FROM emp WHERE (emp_id = k) RETURNING salary INTO v;",
    "DELETE emp WHERE ename = t AND (emp_id = r.emp_id AND salary > 1) RETURN salary INTO v;",
    "DELETE FROM two WHERE a = p_id AND b = 'x' RETURNING c INTO v;",
    "DELETE FROM txt WHERE code = t RETURNING c INTO v;",
])
def test_returning_at_most_one_row_still_converts(statement):
    assert not one_row_stops(statement) and not one_row_stops(statement, "OTHERS")


@pytest.mark.parametrize("statement", [
    "UPDATE emp SET salary = 1 RETURNING salary INTO v;",
    "UPDATE emp SET salary = 1 WHERE ename = t RETURNING salary INTO v;",
    "DELETE FROM emp WHERE emp_id = p_id OR ename = t RETURNING salary INTO v;",
    "DELETE FROM emp WHERE (emp_id = p_id OR ename = t) RETURNING salary INTO v;",
    "DELETE FROM emp WHERE NOT emp_id = p_id RETURNING salary INTO v;",
    "DELETE FROM emp WHERE NOT (emp_id = p_id) RETURNING salary INTO v;",
    "DELETE FROM emp WHERE emp_id >= p_id RETURNING salary INTO v;",
    "DELETE FROM emp WHERE emp_id IN (1, 2) RETURNING salary INTO v;",
    "DELETE FROM emp WHERE emp_id = ANY (SELECT id FROM log_t) RETURNING salary INTO v;",
    "DELETE FROM emp WHERE emp_id = emp_id RETURNING salary INTO v;",
    "DELETE FROM emp WHERE emp_id = salary RETURNING salary INTO v;",            # the column, not the variable
    "DELETE FROM emp e WHERE e.emp_id = e.salary RETURNING salary INTO v;",
    "DELETE FROM emp WHERE emp_id = bd RETURNING salary INTO v;",                # rounded to a double
    "DELETE FROM emp WHERE emp_id = unknown_name RETURNING salary INTO v;",
    "DELETE FROM emp WHERE emp_id = arr(1) RETURNING salary INTO v;",
    "DELETE FROM emp WHERE CASE WHEN p_id = 1 AND emp_id = 2 THEN 1 ELSE 1 END = 1 RETURNING salary INTO v;",
    "DELETE FROM two WHERE a = p_id RETURNING c INTO v;",
    "DELETE FROM two WHERE a = p_id AND b > 'x' RETURNING c INTO v;",
    "DELETE FROM txt WHERE code = 1 RETURNING c INTO v;",                        # '1' and '01'
    "DELETE FROM txt WHERE code = p_id RETURNING c INTO v;",
    "DELETE FROM off WHERE id = p_id RETURNING c INTO v;",
    "DELETE FROM late_k WHERE id = p_id RETURNING c INTO v;",
    "DELETE FROM uq WHERE id = p_id RETURNING c INTO v;",
    "DELETE FROM emp_v WHERE emp_id = p_id RETURNING salary INTO v;",
    "DELETE FROM other WHERE id = p_id RETURNING id INTO v;",
    "INSERT INTO emp (emp_id) SELECT id FROM log_t RETURNING emp_id INTO v;",
    "INSERT INTO emp (emp_id) VALUES (1), (2) RETURNING emp_id INTO v;",
])
def test_returning_perhaps_several_rows_goes_to_review(statement):
    assert one_row_stops(statement) and one_row_stops(statement, "OTHERS")
    assert not one_row_stops(statement, "NO_DATA_FOUND")


# --- the uploaded text says something else than the CREATE TABLE or the usual names ----------------

SAFE = "UPDATE emp SET salary = 1 WHERE emp_id = p_id RETURNING salary INTO v;"


def p_stops(extra: str, statement: str = SAFE, decls: str = "v NUMBER;") -> bool:
    return bool(findings_in_p(parse_sources({"01.sql": TABLES, "02.sql": returning(statement, decls), "03.sql": extra})))


@pytest.mark.parametrize("change", [
    "DROP PRIMARY KEY", "DISABLE PRIMARY KEY", "DISABLE CONSTRAINT emp_pk", "ADD CONSTRAINT k PRIMARY KEY (ename)",
    "ADD UNIQUE (ename)", "MODIFY salary NUMBER(20,2)", "MODIFY (salary NUMBER(20,2))", "ADD (p_id NUMBER)", "DROP COLUMN salary",
    "RENAME COLUMN salary TO pay", "SET UNUSED (salary)",
])
def test_an_altered_table_is_not_certain(change):
    assert not p_stops("")
    for statement in (f"ALTER TABLE emp {change};",
                      f'alter/* a */table legacy . "EMP" {change};', f"PROMPT x\nALTER TABLE\n  Emp {change}\n/",
                      f"BEGIN\n  EXECUTE IMMEDIATE 'ALTER TABLE emp {change}';\nEND;\n/"):
        assert p_stops(statement + "\n"), statement
        for decls in ("v emp.salary%TYPE;", "v NUMBER(10,2);"):
            assert p_stops(statement + "\n", decls=decls)
    assert not p_stops(f"ALTER TABLE log_t {change};\nCOMMENT ON TABLE emp IS 'x';\n")
    assert not p_stops("-- ALTER TABLE emp " + change + "\n")


@pytest.mark.parametrize("declared, decls", [
    ("CURSOR emp IS SELECT 'a' salary FROM log_t;", "r emp%ROWTYPE; v NUMBER;"),
    ("SUBTYPE number IS PLS_INTEGER RANGE 0..5;", "v NUMBER;"),
    ("TYPE emp IS RECORD (salary VARCHAR2(1));", "v emp.salary%TYPE;"), ('SUBTYPE "NUMBER" IS PLS_INTEGER;', "v NUMBER;"),
    ("TYPE t_r IS RECORD (salary VARCHAR2(1));\n  emp t_r;", "v emp.salary%TYPE;"),
    ("SUBTYPE/* a */number IS PLS_INTEGER;", "v NUMBER;"),
])
@pytest.mark.parametrize("place", ["spec", "body", "local"])
def test_a_declaration_with_the_name_of_the_table_or_type_is_not_certain(declared, decls, place):
    def package(spec: str = "", body: str = "", local: str = "") -> str:
        target = "r.salary" if "r emp%" in decls else "v"
        return f"""CREATE OR REPLACE PACKAGE k AS
  {spec}
  PROCEDURE p(p_id IN NUMBER);
END k;
/
CREATE OR REPLACE PACKAGE BODY k AS
  {body}
  PROCEDURE p(p_id IN NUMBER) IS
    {local}
    {decls}
  BEGIN
    UPDATE emp SET salary = 1 WHERE emp_id = 5 RETURNING salary INTO {target};
  EXCEPTION WHEN OTHERS THEN NULL;
  END p;
END k;
/
"""

    def found(text: str):
        objects = parse_sources({"01.sql": TABLES, "02.sql": text})
        member = next(o for o in objects if o.name == "p")
        return caught_changes(mask_oracle(member.source_code, keep_positions=True), RoutineEffects(objects), "k",
                              member.source_code)
    assert found(package()) == []
    assert found(package(**{place: declared}))


def test_a_type_of_the_package_that_a_key_value_uses_is_not_certain():
    code = """CREATE OR REPLACE PACKAGE BODY k AS
  SUBTYPE number IS BINARY_DOUBLE;
  PROCEDURE p IS
    x NUMBER; v emp.salary%TYPE;
  BEGIN
    DELETE FROM emp WHERE emp_id = x RETURNING salary INTO v;
  EXCEPTION WHEN TOO_MANY_ROWS THEN NULL;
  END p;
END k;
/
"""
    assert findings_of(code) and not findings_of(code.replace("SUBTYPE number IS BINARY_DOUBLE;", ""))


def findings_of(code: str):
    objects = parse_sources({"01.sql": TABLES, "02.sql": code})
    member = next(o for o in objects if o.name == "p")
    return caught_changes(mask_oracle(member.source_code, keep_positions=True), RoutineEffects(objects), "k", member.source_code)


@pytest.mark.parametrize("change", [
    "ALTER TABLE IF EXISTS emp DROP PRIMARY KEY;", "alter table if exists legacy.emp drop primary key;", "RENAME emp TO emp_old;",
    "RENAME other TO emp;", "ALTER TABLE other RENAME TO emp;",
    "BEGIN EXECUTE IMMEDIATE 'ALTER TABLE ' || t || ' DROP PRIMARY KEY'; END;\n/", "BEGIN run(q'[ALTER ]' || t); END;\n/",
    "BEGIN run('ALTER TABLE em' || 'p DROP PRIMARY KEY'); END;\n/",
    "BEGIN run('ALTER ' || 'TABLE emp DROP PRIMARY KEY'); END;\n/", "BEGIN run('ALTER TABLE legacy.' || t); END;\n/",
    "BEGIN run('RENAME ' || t || ' TO x'); END;\n/", "ALTER TABLE &tab DROP PRIMARY KEY;", "BEGIN run('ALTER TABLE emp' || x); END;\n/",
])
def test_a_renamed_table_or_a_change_that_cannot_be_read_is_not_certain(change):
    assert p_stops(change + "\n")


def test_a_change_of_another_table_or_kind_that_can_be_read_stops_nothing():
    for change in ("ALTER TABLE IF EXISTS log_t DROP PRIMARY KEY;", "RENAME log_t TO log_old;", "ALTER SESSION SET x = 1;",
                   "BEGIN run('ALTER TABLE log_t DROP COLUMN msg'); END;\n/", "ALTER TABLE log_t RENAME COLUMN msg TO emp;"):
        assert not p_stops(change + "\n"), change


#: A type name declared again; what happens after the change; the variable's declaration.
REDECLARED = [
    ("SUBTYPE integer IS PLS_INTEGER RANGE 0..5;", "x := 9;", "x INTEGER;"),
    ("SUBTYPE number IS NUMBER(1);", "x := 99;", "x NUMBER;"), ('SUBTYPE "NUMBER" IS PLS_INTEGER RANGE 0..5;', "x := 9;", "x NUMBER;"),
    ("SUBTYPE varchar2 IS STANDARD.VARCHAR2(2);", "x := 'abc';", "x VARCHAR2(9);"), ("SUBTYPE date IS NUMBER;", "x := SYSDATE;", "x DATE;"),
    ("SUBTYPE number IS PLS_INTEGER RANGE 0..5;", "x := NULL;\n    x := y;", "x INTEGER; y INTEGER;"),
    ("SUBTYPE number IS VARCHAR2(9);", "IF x > 1 THEN NULL; END IF;", "x NUMBER;"),
    ("SUBTYPE integer IS PLS_INTEGER RANGE 0..5;", "DECLARE z INTEGER := 9; BEGIN NULL; END;", "x NUMBER;"),
]


@pytest.mark.parametrize("declared, after, decls", REDECLARED)
@pytest.mark.parametrize("place", ["spec", "body", "local"])
def test_an_assignment_to_a_type_that_is_declared_again_can_fail(declared, after, decls, place):
    def package(spec: str = "", body: str = "", local: str = "") -> str:
        return f"""CREATE OR REPLACE PACKAGE k AS
  {spec}
  PROCEDURE p;
END k;
/
CREATE OR REPLACE PACKAGE BODY k AS
  {body}
  PROCEDURE p IS
    {local}
    {decls}
  BEGIN
    UPDATE emp SET salary = 1 WHERE emp_id = 5;
    {after}
  EXCEPTION WHEN OTHERS THEN NULL;
  END p;
END k;
/
"""
    if declared.startswith("SUBTYPE number IS PLS") and "INTEGER; y" in decls:
        assert not findings_of(package(**{place: declared}))          # another type's name changes nothing
        return
    assert not findings_of(package())
    assert findings_of(package(**{place: declared}))


def test_parameters_and_return_values_of_such_a_type_can_fail_too():
    code = """CREATE OR REPLACE PACKAGE BODY k AS
  SUBTYPE integer IS PLS_INTEGER RANGE 0..5;
  %s
    UPDATE emp SET salary = 1 WHERE emp_id = 5;
    %s
  EXCEPTION WHEN OTHERS THEN %s;
  END p;
END k;
/
"""
    for parts in (("PROCEDURE p(x OUT INTEGER) IS\n  BEGIN", "x := 9;", "NULL"),
                  ("FUNCTION p RETURN INTEGER IS\n  BEGIN", "RETURN 9;", "RETURN 0")):
        assert findings_of(code % parts)
        assert not findings_of((code % parts).replace("SUBTYPE integer IS PLS_INTEGER RANGE 0..5;", ""))


def test_the_payroll_package_with_a_type_declared_again_goes_to_review():
    from tests.test_pipeline_engine import SAMPLE

    def route(subtype: str) -> Route:
        files = dict(SAMPLE)
        name = next(n for n, text in files.items() if "PACKAGE BODY payroll_pkg" in text)
        text = files[name].replace("PACKAGE BODY payroll_pkg AS", f"PACKAGE BODY payroll_pkg AS\n  {subtype}")
        start = text.index("PROCEDURE close_month (p_pay_month IN DATE, p_total OUT NUMBER) IS", text.index("PACKAGE BODY"))
        end = text.index("END close_month;", start)
        body = ("  x INTEGER;\n  BEGIN\n    UPDATE employees SET base_salary = base_salary + 1 WHERE emp_id = 1;\n    x := 9;\n"
                "  EXCEPTION WHEN OTHERS THEN p_total := -1;\n  ")
        files[name] = text[:text.index("\n", start) + 1] + body + text[end:]
        return routes_for(parse_sources(files))["procedure:legacy.payroll_pkg.close_month"]
    assert route("") is Route.RULES
    assert route("SUBTYPE integer IS PLS_INTEGER RANGE 0..5;") is Route.REVIEW


@pytest.mark.parametrize("place", ["spec", "body", "local"])
def test_two_types_declared_again_are_not_taken_for_one(place):
    types = "SUBTYPE integer IS PLS_INTEGER RANGE 0..5; SUBTYPE int IS PLS_INTEGER;"
    spec, body, local = (types if place == p else "" for p in ("spec", "body", "local"))
    assert findings_of(f"""CREATE OR REPLACE PACKAGE k AS
  {spec}
  PROCEDURE p;
END k;
/
CREATE OR REPLACE PACKAGE BODY k AS
  {body}
  PROCEDURE p IS
    {local}
    x INTEGER; y INT;
  BEGIN
    UPDATE emp SET salary = 1 WHERE emp_id = 5;
    x := y;
  EXCEPTION WHEN OTHERS THEN NULL;
  END p;
END k;
/
""")
