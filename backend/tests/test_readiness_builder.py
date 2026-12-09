"""app.orchestration.readiness: the readiness report and tickets built from the analysis (0.8).

Broken uploads, as in PR 1's G1/G2 tests: a missing table, another schema's table, dynamic
SQL, a cycle, GREATEST, and chains of dependents (G5: blocked_by names the root only).
"""

from __future__ import annotations

import random

from app.contracts import (
    AttemptRecord,
    FailureCategory,
    FindingCode,
    ObjectOutcome,
    ObjectStatus,
    RepairOutcome,
    RepairRun,
    Severity,
)
from app.orchestration.readiness import build_readiness, build_tickets, reproduce_calls
from app.orchestration.run_result import routes_for
from app.parsers.dependency_analyzer import analyze_dependencies
from app.parsers.oracle_parser import parse_sources_detailed
from app.parsers.references import references_by_line


def _proc(name: str, body: str) -> str:
    return f"CREATE OR REPLACE PROCEDURE {name} IS\n  v NUMBER;\nBEGIN\n  {body}\nEND {name};\n/\n"


BASE = {"employees.sql": "CREATE TABLE employees (id NUMBER PRIMARY KEY, salary NUMBER);\n"}


def analyse(sources: dict[str, str]):
    parsed = parse_sources_detailed(sources)
    graph = analyze_dependencies(parsed.objects)
    refs = references_by_line(parsed.objects, graph, parsed.locations, parsed.declared_names)
    report = build_readiness(parsed.objects, routes_for(parsed.objects), graph, refs, parsed.locations)
    return parsed, graph, refs, report


def findings(report, code=None):
    return [(f.code, f.object_id, f.source_file, f.line, f.blocks) for f in report.findings
            if code is None or f.code is code]


def test_a_clean_upload_has_no_findings_and_everything_proceeds():
    _, _, _, report = analyse({**BASE, "p.sql": _proc("p", "SELECT COUNT(*) INTO v FROM employees;")})
    assert report.findings == [] and report.cannot_proceed == []
    assert report.entry("procedure:legacy.p").line == 1 and report.entry("procedure:legacy.p").source_file == "p.sql"


def test_a_missing_table_stops_the_object_and_its_dependents_with_the_root_only():
    sources = {
        **BASE,
        "p.sql": _proc("p", "SELECT COUNT(*) INTO v FROM bonus_rules;"),
        "q.sql": _proc("q", "p;"),
        "r.sql": _proc("r", "q;"),
        "s.sql": _proc("s", "SELECT COUNT(*) INTO v FROM employees;"),
    }
    _, _, _, report = analyse(sources)
    assert findings(report) == [(FindingCode.UNRESOLVED_REFERENCE, "procedure:legacy.p", "p.sql", 4,
                                 ["procedure:legacy.p", "procedure:legacy.q", "procedure:legacy.r"])]
    assert report.findings[0].severity is Severity.BLOCKER and report.findings[0].text == "bonus_rules"
    assert report.entry("procedure:legacy.p").blocked_by == ["unresolved:legacy.bonus_rules"]
    assert report.entry("procedure:legacy.q").blocked_by == ["procedure:legacy.p"]
    assert report.entry("procedure:legacy.r").blocked_by == ["procedure:legacy.p"]   # the root, not q
    assert report.cannot_proceed == ["procedure:legacy.p", "procedure:legacy.q", "procedure:legacy.r"]
    assert report.entry("procedure:legacy.s").can_proceed


def test_another_schemas_table_requires_a_decision():
    _, _, _, report = analyse({**BASE, "p.sql": _proc("p", "UPDATE hr.employees SET salary = 0;")})
    (finding,) = report.findings
    assert (finding.severity, finding.code, finding.line, finding.text) == \
        (Severity.REQUIRES_DECISION, FindingCode.EXTERNAL_REFERENCE, 4, "hr.employees")
    assert report.entry("procedure:legacy.p").blocked_by == ["unresolved:hr.employees"]


def test_system_objects_never_block():
    _, _, _, report = analyse({**BASE, "p.sql": _proc("p", "SELECT 1 INTO v FROM dual; DBMS_OUTPUT.PUT_LINE(v);")})
    assert report.cannot_proceed == []
    assert findings(report, FindingCode.UNRESOLVED_REFERENCE) == []


def test_dynamic_sql_goes_to_review_and_its_impact_is_incomplete():
    _, _, _, report = analyse({**BASE, "p.sql": _proc("p", "EXECUTE IMMEDIATE 'DELETE FROM employees';")})
    codes = {f.code for f in report.findings}
    assert {FindingCode.REVIEW_FEATURE, FindingCode.ANALYSIS_INCOMPLETE} <= codes
    assert report.entry("procedure:legacy.p").can_proceed and report.entry("procedure:legacy.p").route.value == "review"


def test_a_cycle_is_a_warning_on_each_member():
    _, _, _, report = analyse({**BASE, "a.sql": _proc("a", "b;"), "b.sql": _proc("b", "a;")})
    cycle = [(f.object_id, f.line) for f in report.findings if f.code is FindingCode.DEPENDENCY_CYCLE]
    assert cycle == [("procedure:legacy.a", None), ("procedure:legacy.b", None)]
    assert report.cannot_proceed == []


def test_greatest_is_a_semantic_risk_warning_on_its_file_line():
    _, _, _, report = analyse({**BASE, "p.sql": "\n\n" + _proc("p", "v := GREATEST(1, NULL);")})
    (finding,) = report.findings
    assert (finding.code, finding.severity, finding.line, finding.blocks) == \
        (FindingCode.SEMANTIC_RISK, Severity.WARNING, 6, [])
    assert "GREATEST" in finding.detail


def test_the_report_does_not_depend_on_upload_order():
    sources = {**BASE, "p.sql": _proc("p", "SELECT COUNT(*) INTO v FROM bonus_rules;"), "q.sql": _proc("q", "p;"),
               "x.sql": _proc("x", "EXECUTE IMMEDIATE 'x';"), "g.sql": _proc("g", "v := GREATEST(1, 2);")}
    first = analyse(sources)[3]
    names = list(sources)
    random.Random(7).shuffle(names)
    assert analyse({n: sources[n] for n in names})[3] == first


# --- tickets ---------------------------------------------------------------------------------


def _needs_human(object_id: str, failing: list[str]) -> ObjectOutcome:
    attempt = AttemptRecord(attempt=1, version=1, tool="sqlglot", compiled_ok=True, status="requires_repair",
                            failed=len(failing), failing_tests=failing, feedback_summary="cb-02 returned 0, Oracle 50")
    repair = RepairRun(object_id=object_id, outcome=RepairOutcome.NEEDS_HUMAN, reason="tests still fail",
                       attempts=[attempt], category=FailureCategory.TESTS_FAILED)
    return ObjectOutcome(object_id=object_id, type="procedure", source_file="p.sql", route="rules",
                         status=ObjectStatus.NEEDS_HUMAN, reason="tests still fail", category=FailureCategory.TESTS_FAILED,
                         repair=repair)


class _Test:
    def __init__(self, test_id, inputs):
        self.test_id, self.inputs, self.order_by, self.action = test_id, inputs, [], None


def test_a_ticket_points_at_the_failure_and_what_it_blocks():
    sources = {**BASE, "p.sql": _proc("p", "UPDATE employees SET salary = salary * 1.1;"), "q.sql": _proc("q", "p;")}
    parsed, graph, refs, report = analyse(sources)
    p, q = "procedure:legacy.p", "procedure:legacy.q"
    outcomes = [
        _needs_human(p, ["cb-02"]),
        ObjectOutcome(object_id=q, type="procedure", source_file="q.sql", route="rules", status="not_converted",
                      reason="blocked by p", blocked_by=[p]),
        ObjectOutcome(object_id="table:legacy.employees", type="table", source_file="employees.sql", route="schema",
                      status="passed", reason="present"),
    ]
    tests = {p: [_Test("cb-01", {"p_id": 1}), _Test("cb-02", {"p_id": 2})]}
    (ticket,) = build_tickets(run_id="r1", outcomes=outcomes, objects=parsed.objects, readiness=report, graph=graph,
                              references=refs, tests_for=lambda i: tests.get(i, []), gemini=False)
    assert ticket.ticket_id == f"r1/{p}" and ticket.blocks == [q]
    assert (ticket.location.file_line, ticket.location.basis.value) == (1, "create_line")   # no finding with a line
    assert ticket.evidence.attempts == 1 and ticket.evidence.failing_tests == ["cb-02"]
    assert ticket.evidence.last_error == "cb-02 returned 0, Oracle 50"
    assert ticket.reproduce.oracle_sql == ["BEGIN p(p_id => 2); END;"]       # the failing test only
    assert ticket.reproduce.postgres_sql == ["CALL p(p_id => 2)"]
    assert [(d.object_id, d.distance) for d in ticket.impact.dependents] == [(q, 1)]
    assert [(c.object_id, c.label.value) for c in ticket.causes] == [("table:legacy.employees", "related"),
                                                                       (q, "blocked")]
    assert [h.rule for h in ticket.hints] == []   # tests ran, not Gemini, no CONNECT BY


def test_reproduce_quotes_values_and_names_package_members_the_same_on_both_sides():
    parsed, *_ = analyse({"k.sql": (
        "CREATE OR REPLACE PACKAGE BODY k AS\n  FUNCTION f (p_name VARCHAR2) RETURN NUMBER IS\n  BEGIN\n"
        "    RETURN 1;\n  END f;\nEND k;\n/\n")})
    f = next(o for o in parsed.objects if o.object_id == "function:legacy.k.f")
    calls = reproduce_calls(f, [_Test("t1", {"p_name": "O'Brien"}), _Test("t2", {"p_name": None})])
    assert calls.oracle_sql == ["SELECT k.f(p_name => 'O''Brien') FROM dual", "SELECT k.f(p_name => NULL) FROM dual"]
    assert calls.postgres_sql == ["SELECT k.f(p_name => 'O''Brien')", "SELECT k.f(p_name => NULL)"]
