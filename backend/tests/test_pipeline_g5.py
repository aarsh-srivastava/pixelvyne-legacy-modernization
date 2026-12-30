"""G5 (M1 step B): an object that fails blocks what depends on it, and only that.

Rules (M1 proposal, section 4): needs_human and error block, passed and passed_needs_review
never do; uses links count, plus one execution link (a failing trigger blocks the objects
that write its table); blocking is transitive; blocked_by names the root causes only; the
reason names the root and the path; unrelated objects carry on; a package container blocks
nothing. With the fake converter from test_pipeline_engine.py, so no database is needed.
"""

from __future__ import annotations

import pytest

from app.contracts import ObjectStatus, RunStatus
from app.orchestration.pipeline import failure_paths
from tests.test_pipeline_engine import SAMPLE, FakeStages, run, statuses

TABLE = "CREATE TABLE t (id NUMBER PRIMARY KEY, v NUMBER);\n"


def proc(name: str, body: str) -> str:
    return f"CREATE OR REPLACE PROCEDURE {name} IS\n  x NUMBER;\nBEGIN\n  {body}\nEND {name};\n/\n"


def p(name: str) -> str:
    return f"procedure:legacy.{name}"


def test_a_failure_blocks_its_dependents_transitively_with_the_root_only():
    files = {"t.sql": TABLE, "a.sql": proc("a", "SELECT COUNT(*) INTO x FROM t;"), "b.sql": proc("b", "a;"),
             "c.sql": proc("c", "b;"), "u.sql": proc("u", "SELECT COUNT(*) INTO x FROM t;")}
    stages = FakeStages(fail={p("a")})
    result = run(files, stages=stages)
    assert statuses(result) | {} == {**statuses(result), p("a"): "needs_human", p("b"): "not_converted",
                                     p("c"): "not_converted", p("u"): "passed"}
    assert result.outcome(p("b")).blocked_by == [p("a")] and result.outcome(p("c")).blocked_by == [p("a")]
    assert result.outcome(p("b")).reason == f"Not attempted: depends on {p('a')} (needs_human)."
    assert result.outcome(p("c")).reason == f"Not attempted: depends on {p('a')} (needs_human) through {p('b')}."
    assert p("b") not in stages.converted and p("c") not in stages.converted
    (ticket,) = result.tickets
    assert ticket.object_id == p("a") and ticket.blocks == [p("b"), p("c")]
    assert [(c.object_id, c.label.value) for c in ticket.causes if c.label.value == "blocked"] == [
        (p("b"), "blocked"), (p("c"), "blocked")]
    assert result.status is RunStatus.COMPLETED


def test_a_diamond_names_one_root():
    files = {"t.sql": TABLE, "a.sql": proc("a", "SELECT COUNT(*) INTO x FROM t;"), "b.sql": proc("b", "a;"),
             "c.sql": proc("c", "a;"), "d.sql": proc("d", "b; c;")}
    result = run(files, stages=FakeStages(fail={p("a")}))
    for name in ("b", "c", "d"):
        assert result.outcome(p(name)).blocked_by == [p("a")]
    assert result.outcome(p("d")).reason == f"Not attempted: depends on {p('a')} (needs_human) through {p('b')}."


def test_two_roots_are_both_named_sorted():
    files = {"t.sql": TABLE, "x.sql": proc("x", "SELECT COUNT(*) INTO x FROM t;"),
             "y.sql": proc("y", "SELECT COUNT(*) INTO x FROM t;"), "z.sql": proc("z", "x; y;")}
    result = run(files, stages=FakeStages(fail={p("x"), p("y")}))
    assert result.outcome(p("z")).blocked_by == [p("x"), p("y")]
    assert result.outcome(p("z")).reason == (f"Not attempted: depends on {p('x')} (needs_human); "
                                             f"depends on {p('y')} (needs_human).")
    assert {t.object_id for t in result.tickets} == {p("x"), p("y")}


def test_roots_are_sorted_whatever_order_they_failed_in():
    # a1's test calls b1 first (setup), so b1 is planned and fails before a1; cc depends on both.
    from app.contracts import TestCase

    files = {"t.sql": TABLE, "b1.sql": proc("b1", "SELECT COUNT(*) INTO x FROM t;"),
             "a1.sql": proc("a1", "SELECT COUNT(*) INTO x FROM t;"), "cc.sql": proc("cc", "b1; a1;")}

    def tests_for(object_id, edge=False):
        setup = [p("b1")] if object_id == p("a1") else []
        return [TestCase(test_id=f"t-{object_id}", object_id=object_id, description="fake", setup_calls=setup)]

    stages = FakeStages(fail={p("b1")}, boom={p("a1")})
    result = run(files, tests_for=tests_for, stages=stages)
    assert stages.converted.index(p("b1")) == 0   # b1 failed first
    assert result.outcome(p("cc")).blocked_by == [p("a1"), p("b1")]
    assert result.outcome(p("cc")).reason == (f"Not attempted: depends on {p('a1')} (error); "
                                              f"depends on {p('b1')} (needs_human).")


def test_passed_needs_review_never_blocks():
    files = {"t.sql": TABLE, "a.sql": proc("a", "SELECT COUNT(*) INTO x FROM t;"), "b.sql": proc("b", "a;")}
    result = run(files, tests_for=lambda object_id, edge=False: [], stages=FakeStages())
    assert result.outcome(p("a")).status is ObjectStatus.PASSED_NEEDS_REVIEW
    assert result.outcome(p("b")).status is ObjectStatus.PASSED_NEEDS_REVIEW and not result.outcome(p("b")).blocked_by


def test_a_cycle_ends_with_one_attempted_and_the_other_blocked():
    files = {"t.sql": TABLE, "a.sql": proc("a", "b;"), "b.sql": proc("b", "a;")}
    stages = FakeStages(fail={p("a"), p("b")})
    result = run(files, stages=stages)
    attempted = [i for i in (p("a"), p("b")) if result.outcome(i).status is ObjectStatus.NEEDS_HUMAN]
    blocked = [i for i in (p("a"), p("b")) if result.outcome(i).status is ObjectStatus.NOT_CONVERTED]
    assert len(attempted) == 1 and len(blocked) == 1
    assert result.outcome(blocked[0]).blocked_by == attempted
    assert result.readiness.findings and {f.code.value for f in result.readiness.findings} == {"DEPENDENCY_CYCLE"}


def test_a_failing_package_member_blocks_its_callers_but_the_package_blocks_nothing():
    stages = FakeStages(fail={"function:legacy.payroll_pkg.net_pay"})
    result = run(stages=stages)
    close = result.outcome("procedure:legacy.payroll_pkg.close_month")
    assert close.status is ObjectStatus.NOT_CONVERTED and close.blocked_by == ["function:legacy.payroll_pkg.net_pay"]
    package = result.outcome("package:legacy.payroll_pkg")
    assert package.reason.startswith("Not deployed on its own") and package.blocked_by == []
    assert not any("package:legacy.payroll_pkg" in o.blocked_by for o in result.objects)
    assert result.outcome("procedure:legacy.monthly_payroll").status is ObjectStatus.PASSED   # uses the package's constant


def test_a_failing_trigger_blocks_the_writers_of_its_table_not_its_readers():
    stages = FakeStages(fail={"trigger:legacy.emp_salary_audit_trg"})
    result = run(stages=stages)
    apply_raise = result.outcome("procedure:legacy.apply_raise")   # UPDATE employees SET base_salary ...
    assert apply_raise.status is ObjectStatus.NOT_CONVERTED
    assert apply_raise.blocked_by == ["trigger:legacy.emp_salary_audit_trg"]
    assert apply_raise.reason == ("Not attempted: depends on trigger:legacy.emp_salary_audit_trg (needs_human) "
                                  "through table:legacy.employees.")
    for reader in ("procedure:legacy.calc_bonus", "function:legacy.get_emp_grade", "view:legacy.org_chart"):
        assert result.outcome(reader).status is ObjectStatus.PASSED, reader   # they only read employees
    (ticket,) = result.tickets
    assert ticket.object_id == "trigger:legacy.emp_salary_audit_trg" and "procedure:legacy.apply_raise" in ticket.blocks


def test_an_engine_error_is_that_objects_outcome_and_blocks_its_dependents():
    files = {"t.sql": TABLE, "a.sql": proc("a", "SELECT COUNT(*) INTO x FROM t;"), "b.sql": proc("b", "a;"),
             "u.sql": proc("u", "SELECT COUNT(*) INTO x FROM t;")}
    result = run(files, stages=FakeStages(boom={p("a")}))
    a = result.outcome(p("a"))
    assert a.status is ObjectStatus.ERROR and a.repair is None
    assert a.reason == "The engine failed on this object outside the repair loop (RuntimeError); see the engine log."
    assert result.outcome(p("b")).blocked_by == [p("a")]
    assert result.outcome(p("b")).reason == f"Not attempted: depends on {p('a')} (error)."
    assert result.outcome(p("u")).status is ObjectStatus.PASSED
    assert result.metrics.unexplained == [p("a")] and result.tickets == []   # tickets are for needs_human only


def test_a_readiness_stop_and_a_runtime_failure_combine():
    files = {"t.sql": TABLE, "m.sql": proc("m", "SELECT COUNT(*) INTO x FROM ghost;"), "n.sql": proc("n", "m;"),
             "a.sql": proc("a", "SELECT COUNT(*) INTO x FROM t;"), "b.sql": proc("b", "a; m;")}
    stages = FakeStages(fail={p("a")}, forbid={p("m"), p("n"), p("b")})
    result = run(files, stages=stages)
    assert stages.violations == []
    assert result.outcome(p("m")).blocked_by == ["unresolved:legacy.ghost"]
    assert result.outcome(p("n")).blocked_by == [p("m")]
    assert result.outcome(p("b")).blocked_by == result.readiness.entry(p("b")).blocked_by == [p("m")]


@pytest.mark.parametrize("object_id", sorted(
    o for o in ["function:legacy.get_emp_grade", "function:legacy.payroll_pkg.net_pay",
                "trigger:legacy.emp_salary_audit_trg", "procedure:legacy.calc_bonus", "table:legacy.employees",
                "package:legacy.payroll_pkg"]))
def test_failure_paths_reach_exactly_what_downstream_reaches(object_id):
    from app.parsers.dependency_analyzer import analyze_dependencies
    from app.parsers.oracle_parser import parse_sources

    graph = analyze_dependencies(parse_sources(SAMPLE))
    paths = failure_paths(graph, object_id)
    # A trigger's table is on the way to what writes it, but does not rely on the trigger.
    on_the_way = {"trigger:legacy.emp_salary_audit_trg": {"table:legacy.employees"}}.get(object_id, set())
    assert set(paths) == set(graph.downstream(object_id)) - on_the_way
    for target, path in paths.items():
        assert path[0] == object_id and path[-1] == target and len(path) == graph.downstream(object_id)[target] + 1
