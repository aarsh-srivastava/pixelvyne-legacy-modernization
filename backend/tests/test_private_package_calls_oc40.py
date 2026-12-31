"""OC-40 / RZ-3: code outside a package that uses a member only the body has (PLS-00302) never passes."""

from __future__ import annotations

import pytest

from app.contracts import Route
from app.contracts.pipeline import SourceFile
from app.migration.converter import OracleToPostgresConverter
from app.migration.features import analyze_package, detect_features
from app.orchestration.pipeline import analyse
from app.orchestration.run_result import routes_for
from app.parsers.oracle_parser import parse_sources
from app.validation.triage import routing_reasons

TABLE = "CREATE TABLE emp (emp_id NUMBER(6) PRIMARY KEY, ename VARCHAR2(40), salary NUMBER(10,2));\n"
SPEC = """CREATE OR REPLACE PACKAGE pay AS
  g_public NUMBER := 1;
  FUNCTION shown(p_n IN NUMBER) RETURN NUMBER;
END pay;
/
"""
BODY = """CREATE OR REPLACE PACKAGE BODY pay AS
  g_hidden NUMBER := 7;
  FUNCTION hidden(p_n IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN p_n + g_hidden;
  END hidden;
  PROCEDURE hidden_proc IS
  BEGIN
    INSERT INTO emp (emp_id) VALUES (1);
  END hidden_proc;
  FUNCTION shown(p_n IN NUMBER) RETURN NUMBER IS
  BEGIN
    RETURN hidden(p_n) + pay.hidden(p_n);
  END shown;
END pay;
/
"""


def fn(expression: str, name: str = "peek") -> str:
    return (f"CREATE OR REPLACE FUNCTION {name}(p_n IN NUMBER) RETURN NUMBER IS\nBEGIN\n  RETURN {expression};\n"
            f"END {name};\n/\n")


def stopped(*code: str) -> dict[str, str]:
    objects = parse_sources({"1.sql": TABLE, **{f"{i}.sql": c for i, c in enumerate(code, 2)}})
    routes, reasons = routes_for(objects), routing_reasons(objects)
    found = {o.name: reasons[o.object_id] for o in objects if "PLS-00302" in reasons.get(o.object_id, "")}
    assert all(routes[o.object_id] is Route.REVIEW for o in objects if o.name in found)
    return found


@pytest.mark.parametrize("expression", [
    "pay.hidden(p_n)", "PAY . Hidden (p_n)", "legacy.pay.hidden(p_n)", '"PAY"."HIDDEN"(p_n)',
    'legacy."PAY".hidden(p_n)', "1 + pay.shown(pay.hidden(p_n))", "pay.g_hidden",
])
def test_a_private_member_used_from_outside_goes_to_review(expression):
    found = stopped(SPEC + BODY, fn(expression))
    assert set(found) == {"peek"} and "only in the body of package pay" in found["peek"]


@pytest.mark.parametrize("expression", [
    "pay.shown(p_n)", "legacy.pay.shown(p_n)", '"PAY"."SHOWN"(p_n)', "p_n",
])
def test_public_members_and_calls_inside_the_package_still_convert(expression):
    code = (SPEC + BODY, fn(expression))
    assert stopped(*code) == {}
    objects = parse_sources({"1.sql": TABLE, "2.sql": code[0], "3.sql": code[1]})
    routes = routes_for(objects)
    assert {routes[f"function:legacy.{n}"] for n in ("peek", "pay.shown", "pay.hidden")} == {Route.RULES}


def test_a_name_in_a_string_or_comment_does_not_count():
    code = fn("p_n").replace("RETURN p_n;", "-- pay.hidden(1)\n  IF 'pay.hidden' = 'x' THEN RETURN 0; END IF;\n  RETURN p_n;")
    assert stopped(SPEC + BODY, code) == {}


def test_procedures_triggers_views_and_other_packages_are_checked():
    proc = "CREATE OR REPLACE PROCEDURE run_it IS\nBEGIN\n  pay.hidden_proc;\nEND run_it;\n/\n"
    trigger = ("CREATE OR REPLACE TRIGGER emp_trg BEFORE INSERT ON emp FOR EACH ROW\nBEGIN\n"
               "  :NEW.salary := pay.hidden(1);\nEND;\n/\n")
    view = "CREATE OR REPLACE VIEW emp_v AS SELECT emp_id, pay.hidden(salary) AS s FROM emp;\n"
    sql = ("CREATE OR REPLACE FUNCTION in_sql RETURN NUMBER IS\n  v NUMBER;\nBEGIN\n"
           "  SELECT MAX(pay.hidden(salary)) INTO v FROM emp;\n  RETURN v;\nEND in_sql;\n/\n")
    other = ("CREATE OR REPLACE PACKAGE oth AS\n  FUNCTION f RETURN NUMBER;\nEND oth;\n/\n"
             "CREATE OR REPLACE PACKAGE BODY oth AS\n  FUNCTION f RETURN NUMBER IS\n  BEGIN\n"
             "    RETURN pay.hidden(1);\n  END f;\nEND oth;\n/\n")
    assert set(stopped(SPEC + BODY, proc, trigger, view, sql, other)) == {"run_it", "emp_trg", "emp_v", "in_sql", "f"}


def test_a_loop_bound_right_after_the_dots_is_seen():
    code = fn("p_n").replace("  RETURN", "  FOR i IN 1..pay.hidden(2) LOOP NULL; END LOOP;\n  RETURN")
    assert set(stopped(SPEC + BODY, code)) == {"peek"}


def test_without_a_specification_nothing_says_what_is_public():
    found = stopped(BODY, fn("pay.shown(p_n)"))
    assert set(found) == {"peek"} and "no specification for package pay" in found["peek"]


def test_spec_and_body_in_any_file_order():
    assert set(stopped(BODY, fn("pay.hidden(p_n)"), SPEC)) == {"peek"}
    assert stopped(BODY, fn("pay.shown(p_n)"), SPEC) == {}


OVERLOADS = """CREATE OR REPLACE PACKAGE o AS
  FUNCTION f(a IN NUMBER) RETURN NUMBER;
  PROCEDURE both(a IN NUMBER);
  PROCEDURE both(a IN NUMBER, b IN NUMBER);
END o;
CREATE OR REPLACE PACKAGE BODY o AS
  FUNCTION f(a IN NUMBER, b IN NUMBER) RETURN NUMBER;
  FUNCTION f(a IN NUMBER, b IN NUMBER) RETURN NUMBER IS BEGIN RETURN 2; END;
  FUNCTION f(a IN NUMBER) RETURN NUMBER IS BEGIN RETURN f(a, 1); END;
  PROCEDURE both(a IN NUMBER) IS BEGIN NULL; END;
  PROCEDURE both(a IN NUMBER, b IN NUMBER) IS BEGIN NULL; END;
END o;
"""


@pytest.mark.parametrize("source, call, private", [
    (OVERLOADS, "o.f(1)", False),
    (OVERLOADS, "o.f(1, 2)", True),
    (OVERLOADS, "o.f(NVL(1, 2))", False),
    (OVERLOADS, "o.both(1, 2)", False),
    # a private overload with the same number of arguments: which one is meant is not known
    (OVERLOADS.replace("FUNCTION f(a IN NUMBER, b IN NUMBER)", "FUNCTION f(a IN VARCHAR2)"), "o.f(1)", True),
    (OVERLOADS.replace("b IN NUMBER) RETURN", "b IN NUMBER DEFAULT 1) RETURN"), "o.f(1)", True),
])
def test_a_private_overload_of_a_public_name(source, call, private):
    """The parser refuses two implementations with one object id (ObjectIdCollisionError), so this is checked
    on the package's symbols."""
    report = detect_features(f"FUNCTION g RETURN NUMBER IS BEGIN RETURN {call}; END;",
                             packages={"o": analyze_package(source)})
    assert ("PRIVATE_PACKAGE_MEMBER" in report.features) is private


def test_everything_else_a_specification_declares_is_public():
    spec = """CREATE OR REPLACE PACKAGE t AS
  TYPE rec IS RECORD (a NUMBER, b NUMBER);
  SUBTYPE money IS NUMBER(10,2);
  CURSOR c(p NUMBER) IS SELECT 1 FROM dual;
  e_bad EXCEPTION;
  "Mixed" CONSTANT NUMBER := 1;
END t;
"""
    for name in ("rec", "money", "c", "e_bad", '"Mixed"'):
        report = detect_features(f"PROCEDURE g IS v NUMBER; BEGIN v := t.{name}; END;",
                                 packages={"t": analyze_package(spec)})
        assert "PRIVATE_PACKAGE_MEMBER" not in report.features, name


def test_the_caller_and_what_depends_on_it_stop_and_the_finding_has_the_line():
    code = [SPEC + BODY, fn("pay.hidden(p_n)"), fn("peek(p_n)", "above")]
    found = analyse([SourceFile.of("1.sql", TABLE), *(SourceFile.of(f"{i}.sql", c) for i, c in enumerate(code, 2))])
    finding = next(f for f in found.readiness.findings if f.detail.startswith("PRIVATE_PACKAGE_MEMBER"))
    assert (finding.object_id, finding.line, finding.text) == ("function:legacy.peek", 3, "pay.hidden")
    assert "function:legacy.above" in found.graph.downstream("function:legacy.peek")

    class NoDeploy:
        def deploy(self, *a, **k):
            raise AssertionError("must not be deployed")

    obj = next(o for o in found.objects if o.name == "peek")
    result = OracleToPostgresConverter(objects=found.objects, deployer=NoDeploy()).convert(obj)
    assert result.failure_code == "review_required" and not result.compiled_ok
