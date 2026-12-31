"""M1 (10 Dec): the report shows how many deployed objects were tested, and never presents an
untested object as equivalent or as passing validation.

Behavioural tests exist only for sample 1, so on a real upload every converted object is deployed
and then judged by zero tests. Before M1 the report labelled such objects "Equivalent" and counted
them as "passing validation". These tests build that run from the committed sample run, with the
tests removed and the statuses and metrics recomputed by the contract itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.contracts import ExecutionResult, RepairOutcome, RepairRun, TestStatus, ValidationStatus
from app.contracts.pipeline import MigrationRun, ObjectOutcome, RunMetrics
from app.contracts.schema_defs import SchemaMigrationResult
from app.reporting.migration_report import ReportSummary, has_tests, render_report, verdict
from app.reporting.run_report import _insert_after_header, coverage_html, render_run_report

FIXTURE = Path(__file__).with_name("fixtures") / "migration_run_sample.json"


def _run(untested: set[str] | None = None) -> MigrationRun:
    """The sample run; objects in ``untested`` (all converted ones if None) keep their outcome but ran no test."""
    d = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for o in d["objects"]:
        rep = o.get("repair")
        if not rep or not rep.get("final_validation") or (untested is not None and o["object_id"] not in untested):
            continue
        rep["final_validation"].update(tests=[], passed=0, failed=0)
        for a in rep["attempts"]:
            a.update(passed=0, failed=0, errors=0)
        if o["status"] == "passed":
            o["status"] = "passed_needs_review"        # what status_for_repair gives a run of zero tests
    objects = [ObjectOutcome.model_validate(o) for o in d["objects"]]
    schema = SchemaMigrationResult.model_validate(d["schema_result"]) if d.get("schema_result") else None
    d["metrics"] = json.loads(RunMetrics.of(objects, schema, d["metrics"]["source_objects"]).model_dump_json())
    return MigrationRun.model_validate(d)


SAMPLE = _run(untested=set())
ZERO = _run()
CONVERTED = [o.object_id for o in SAMPLE.objects if o.deployed]
MIXED_IDS = set(CONVERTED[:2])
MIXED = _run(untested=MIXED_IDS)


# ------------------------------------------------------------ coverage block (run_report.py)

def test_sample_run_is_fully_covered_and_keeps_its_verdicts():
    html = render_run_report(SAMPLE)
    assert "8 of 8 deployed objects were tested (at least one test, final version)." in html
    assert "were not tested" not in html and "Not tested: deployed only" not in html
    assert html.count(">Equivalent<") == 14                 # 7 objects, overview and card: unchanged
    assert "Validation passed — semantic sign-off required" in html


def test_zero_test_run_names_every_deployed_object_and_says_deployment_is_not_evidence():
    html = render_run_report(ZERO)
    assert "0 of 8 deployed objects were tested" in html
    assert "8 deployed object(s) were not tested" in html
    for object_id in CONVERTED:
        assert f"<li><code>{object_id}</code></li>" in html
    assert "Compilation and deployment alone do not establish behavioural equivalence." in html


def test_the_block_comes_right_after_the_header_before_the_tiles():
    html = render_run_report(ZERO)
    assert html.index("</header>") < html.index("Evidence coverage") < html.index('class="tiles"')


def test_mixed_coverage_names_only_the_untested_and_ignores_objects_not_deployed():
    html = render_run_report(MIXED)
    assert "6 of 8 deployed objects were tested" in html
    block = coverage_html(MIXED)
    named = {o for o in CONVERTED if f"<code>{o}</code>" in block}
    assert named == MIXED_IDS
    not_deployed = [o.object_id for o in MIXED.objects if o.repair and not o.deployed]
    assert not_deployed and not any(o in block for o in not_deployed)     # org_chart: needs human


@pytest.mark.parametrize("run", [SAMPLE, ZERO, MIXED], ids=["sample", "zero", "mixed"])
def test_the_numbers_are_run_metrics(run):
    block = coverage_html(run)
    assert f"{run.metrics.validated} of {run.metrics.deployed} deployed objects" in block
    assert block.count("<li>") == run.metrics.deployed - run.metrics.validated


def test_object_names_are_escaped():
    hostile = "procedure:legacy.<script>alert(1)</script>"
    first = next(o for o in ZERO.objects if o.deployed)
    run = ZERO.model_copy(update={"objects": [first.model_copy(update={"object_id": hostile}),
                                              *[o for o in ZERO.objects if o is not first]]})
    block = coverage_html(run)
    assert "<script>" not in block and "&lt;script&gt;alert(1)&lt;/script&gt;" in block


def test_a_run_with_nothing_converted_has_no_coverage_block():
    bare = SAMPLE.model_copy(update={"objects": [o.model_copy(update={"repair": None}) for o in SAMPLE.objects]})
    html = render_run_report(bare)
    assert "No object was converted" in html and "Evidence coverage" not in html


def test_nothing_deployed_says_so_instead_of_zero_of_zero():
    run = ZERO.model_copy(update={"metrics": ZERO.metrics.model_copy(update={"deployed": 0, "validated": 0})})
    assert "No converted object was deployed" in coverage_html(run)


@pytest.mark.parametrize("page", ["<main><p>x</p><footer></footer>", "<header></header><header></header>"])
def test_the_header_anchor_must_be_found_exactly_once(page):
    with pytest.raises(ValueError):
        _insert_after_header(page, "<section></section>")


# ------------------------------------------------------------ verdicts (migration_report.py)

def _repair(outcome: RepairOutcome, n_tests: int) -> RepairRun:
    from app.contracts import AttemptRecord, TestOutcome, ValidationResult

    tests = [TestOutcome(test_id=f"t-{i}", status=TestStatus.PASSED,
                         source=ExecutionResult(engine="oracle", test_id=f"t-{i}", return_value=1),
                         target=ExecutionResult(engine="postgres", test_id=f"t-{i}", return_value=1))
             for i in range(n_tests)]
    base = ZERO.objects[0].repair if ZERO.objects[0].repair else next(o.repair for o in ZERO.objects if o.repair)
    v = base.final_validation.model_copy(update={"tests": tests, "passed": n_tests, "failed": 0,
                                                 "status": ValidationStatus.PASSED})
    attempt = base.attempts[-1].model_copy(update={"passed": n_tests, "failed": 0, "errors": 0})
    assert isinstance(attempt, AttemptRecord) and isinstance(v, ValidationResult)
    return base.model_copy(update={"outcome": outcome, "final_validation": v, "attempts": [attempt]})


def test_an_untested_pass_is_never_equivalent_and_never_claims_all_tests_match():
    runs = [_repair(RepairOutcome.PASSED, 0), _repair(RepairOutcome.PASSED, 0)]
    s = ReportSummary.of(runs)
    assert (s.equivalent, s.needs_review, s.untested, s.tests_total) == (0, 0, 2, 0)
    html = render_report(runs)
    assert ">Equivalent<" not in html and "all tests match Oracle" not in html
    assert "Not tested: deployed only" in html and "0 / 2" in html and "no test ran" in html
    assert "No test ran for this object" in html


def test_a_tested_pass_is_still_equivalent():
    run = _repair(RepairOutcome.PASSED, 3)
    assert has_tests(run) and verdict(run) == ("Equivalent", "ok")
    html = render_report([run])
    assert ">Equivalent<" in html and "all tests match Oracle" in html and "1 / 1" in html


def test_mixed_summary_does_not_say_all_tests_match():
    s = ReportSummary.of([_repair(RepairOutcome.PASSED, 3), _repair(RepairOutcome.PASSED, 0)])
    assert (s.equivalent, s.untested) == (1, 1)
    html = render_report([_repair(RepairOutcome.PASSED, 3), _repair(RepairOutcome.PASSED, 0)])
    assert "1 / 2" in html and "1 not tested" in html and "all tests match Oracle" not in html


def test_an_untested_sign_off_object_is_not_tested_either():
    run = _repair(RepairOutcome.PASSED_NEEDS_REVIEW, 0)
    assert verdict(run) == ("Not tested: deployed only", "warn")
    assert ReportSummary.of([run]).needs_review == 0


def test_needs_human_keeps_its_verdict_without_tests():
    run = _repair(RepairOutcome.NEEDS_HUMAN, 0)
    assert verdict(run) == ("Needs a human", "bad")


# ------------------------------------------------------------ Validator follow-ups (11 Dec)

BLANKET_CLAIM = "Each object was converted, deployed to PostgreSQL and run against the same"


def test_the_introduction_never_claims_every_object_was_tested():
    for run in (SAMPLE, ZERO, MIXED):
        html = render_run_report(run)
        assert BLANKET_CLAIM not in html
        assert "Where behavioural tests were available" in html
        assert "compilation and deployment alone do not establish equivalence" in html
    assert "In this report, 8 object(s) had no test." in render_run_report(ZERO)
    assert "had no test" not in render_run_report(SAMPLE)


def _tile(html: str, key: str) -> tuple[str, str]:
    import re
    return re.search(rf'<span class="k">{key}</span><span class="v">([^<]*)</span><span class="s">([^<]*)</span>',
                     html).groups()


def test_no_tests_is_not_run_rather_than_zero_of_zero():
    assert _tile(render_run_report(ZERO), "Tests matching Oracle") == ("Not run", "No tests executed")
    assert _tile(render_run_report(SAMPLE), "Tests matching Oracle") == ("28 / 28", "in the final version of each object")


def test_repaired_objects_count_only_fixes_confirmed_by_tests():
    def repaired(n_tests):
        run = _repair(RepairOutcome.PASSED, n_tests)
        return run.model_copy(update={"attempts": [run.attempts[0], run.attempts[0].model_copy(update={"attempt": 2})]})
    assert ReportSummary.of([repaired(0)]).repaired_objects == 0
    assert ReportSummary.of([repaired(2)]).repaired_objects == 1
    assert "objects fixed by the repair loop and confirmed by their tests" in render_report([repaired(2)])


# ------------------------------------------------------------ evidence-driven wording (Validator, 11 Dec)

def _every_object_rows(html: str) -> dict[str, tuple[str, str]]:
    import re
    table = html[html.index("<h2>Every object</h2>"):]
    return {oid: (status, why) for oid, status, why in re.findall(
        r"<code>([^<]+)</code></td><td>[^<]*</td><td><span class='pill [a-z]*'>([^<]*)</span></td><td>([^<]*)</td>",
        table)}


def test_an_untested_object_never_reads_as_passed_even_with_a_stale_reason():
    # ZERO keeps the sample's stored reasons ("All tests pass on attempt 1."), as a run made before
    # the repair loop's honest no-test reason (L2) would: the report must go by the evidence.
    assert any(o.reason.startswith("All tests pass") for o in ZERO.objects if o.deployed)
    html = render_run_report(ZERO)
    assert "All tests pass" not in html
    rows = _every_object_rows(html)
    for object_id in CONVERTED:
        status, why = rows[object_id]
        assert status == "deployed, not tested" and why.startswith("No test ran for this object")
    assert html.count("No test ran for this object: it compiled and was deployed") == 2 * len(CONVERTED)


def test_tested_objects_keep_their_pass_wording():
    html = render_run_report(SAMPLE)
    rows = _every_object_rows(html)
    assert "deployed, not tested" not in html
    assert rows["procedure:legacy.calc_bonus"] == ("passed", "All tests pass on attempt 1.")
    assert rows["view:legacy.org_chart"][0] == "needs human"


def test_mixed_coverage_marks_only_the_untested_rows():
    rows = _every_object_rows(render_run_report(MIXED))
    assert {o for o, (status, _) in rows.items() if status == "deployed, not tested"} == MIXED_IDS


def test_the_repair_loops_own_no_test_reason_is_also_replaced_by_the_evidence_text():
    from app.orchestration.repair_loop import NO_TESTS_REASON

    first = next(o for o in ZERO.objects if o.deployed)
    honest = NO_TESTS_REASON.format(version=1)
    run = ZERO.model_copy(update={"objects": [first.model_copy(update={"reason": honest}),
                                              *[o for o in ZERO.objects if o is not first]]})
    assert _every_object_rows(render_run_report(run))[first.object_id][0] == "deployed, not tested"


# ------------------------------------------------------------ readiness summary (Validator, 11 Dec)

def _readiness_line(html: str) -> str:
    section = html[html.index("<h2>Readiness</h2>"):]
    return section[section.index("<p class='muted'>") + 17:section.index("</p>")]


def test_readiness_says_proceeding_is_not_acceptance_and_names_the_open_gates():
    line = _readiness_line(render_run_report(SAMPLE))
    assert line.startswith("16 object(s) can proceed to conversion (nothing in the code stops them); cannot proceed: none.")
    assert "Proceeding is not acceptance: 4 of them have findings a person must review or accept" in line
    assert "org_chart (review required)" in line and "monthly_payroll (warning)" in line
    assert "departments (warning)" in line and "employees (warning)" in line      # their seed rows are not read


def test_readiness_without_open_findings_says_so():
    clean = SAMPLE.model_copy(update={"readiness": SAMPLE.readiness.model_copy(update={"findings": []})})
    line = _readiness_line(render_run_report(clean))
    assert line.endswith("No finding needs a person's decision or review.")


def test_a_blocked_object_is_not_listed_as_an_open_gate():
    r = SAMPLE.readiness
    blocked = "view:legacy.org_chart"
    readiness = r.model_copy(update={"can_proceed": [i for i in r.can_proceed if i != blocked],
                                     "cannot_proceed": [blocked]})
    line = _readiness_line(render_run_report(SAMPLE.model_copy(update={"readiness": readiness})))
    assert "cannot proceed: org_chart." in line and "org_chart (review required)" not in line
    assert "3 of them have findings" in line and "monthly_payroll (warning)" in line
