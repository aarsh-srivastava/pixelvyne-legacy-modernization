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
