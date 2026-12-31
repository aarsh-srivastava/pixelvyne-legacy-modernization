"""The Oracle case collection (tests/oracle_cases, docs/oracle-case-collection.md): diagnostic tests.

Each case is a hand-written Oracle upload with the outcome PixelVyne should reach, justified from Oracle semantics
and the product's own rules. These tests run the real analysis on every case (no database), and the real pipeline
on PostgreSQL: a representative subset by default, every case with PV_ORACLE_CASES=all. A case whose expectation
the product does not meet yet is a strict expected failure naming its finding (oracle_cases/known.py): the
collection documents defects, it does not fix them. Only the documented verdicts count as the expected failure; a
fixed defect, a changed one and a broken runner all fail.

    PV_ORACLE_CASES=all PV_TEST_ADMIN_URL=... python -m pytest -q tests/test_oracle_case_collection.py
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.oracle_cases import catalogue, runner
from tests.oracle_cases.known import FINDINGS, KNOWN, KnownFinding, check
from tests.oracle_cases.targets import FOR_A_PERSON, TARGETS, observe_target

CASES = catalogue.load_cases()
BY_ID = {c.id: c for c in CASES}

#: Run on PostgreSQL in the default suite: every category, plain passes, refusals and some known findings.
DEFAULT_PIPELINE = (
    "dn-001", "dn-002", "dn-007", "dn-015", "dn-022", "dn-027", "dn-050", "rt-001", "rt-005", "rt-016",
    "ex-001", "ex-005", "ex-013", "cu-001", "cu-003", "cu-015", "pk-001", "pk-028", "pk-029", "tg-001", "tg-005",
    "tg-024", "dy-001", "dy-009", "co-001", "hi-001", "hi-011", "qn-001", "qn-018", "sc-001", "sc-002", "dd-001",
    "dd-002", "dd-009", "vw-001", "vw-003", "ex-027", "pk-033", "pk-034", "tg-018",
)


def _param(case, level: str):
    finding, _ = KNOWN.get(case.id, {}).get(level, (None, ()))
    marks = [pytest.mark.xfail(strict=True, raises=KnownFinding, reason=f"{finding}: {FINDINGS[finding]}")] if finding else []
    return pytest.param(case, id=case.id, marks=marks)


# --- the collection itself ------------------------------------------------------------------------------


def test_the_collection_has_at_least_300_cases_in_every_category():
    assert len(CASES) >= 300
    counts = {c: sum(case.category == c for case in CASES) for c in catalogue.CATEGORIES}
    assert all(n >= 10 for n in counts.values()), counts


def test_the_manifest_lists_exactly_the_case_files():
    stored = json.loads(catalogue.MANIFEST.read_text(encoding="utf-8"))
    assert stored == catalogue.manifest(CASES), "manifest.json is stale: rebuild it with scripts/run_oracle_cases.py --manifest"


def test_every_known_finding_names_a_case_a_level_and_a_described_finding():
    used = set()
    for case_id, levels in KNOWN.items():
        assert case_id in BY_ID, case_id
        assert levels and set(levels) <= {"analysis", "pipeline"}, case_id
        for finding, verdicts in levels.values():
            used.add(finding)
            assert verdicts and all(kind in runner.KINDS and fragment for kind, _, fragment in verdicts), case_id
    assert used == set(FINDINGS)


V = runner.Verdict
ONE = {"x": {"analysis": ("OC-22", (("crash", "", "ValueError"),))}}


def test_only_the_documented_verdicts_count_as_a_known_finding():
    with pytest.raises(KnownFinding):
        check("x", "analysis", [V("crash", "", "analyse() raised ValueError")], ONE)
    check("x", "analysis", [], ONE)                          # fixed: nothing raised, the strict xfail then fails
    for changed in ([V("crash", "", "analyse() raised RuntimeError")], [V("incorrect_pass", "", "ValueError")],
                    [V("crash", "table:legacy.t", "ValueError")],
                    [V("crash", "", "ValueError"), V("other", "", "")]):
        with pytest.raises(AssertionError):
            check("x", "analysis", changed, ONE)
    with pytest.raises(AssertionError):
        check("y", "analysis", [V("crash", "", "ValueError")], ONE)


@pytest.mark.parametrize("breakage, seen", [
    ("raise RuntimeError('infrastructure broken')", "RuntimeError"),
    ("return {'input': 'refused', 'reason': 'another reason'}", "AssertionError"),
])
def test_a_broken_runner_or_a_changed_verdict_is_not_an_expected_failure(tmp_path, breakage, seen):
    # A whole pytest run of one known case (pk-021, OC-31) with the analysis step sabotaged by a plugin.
    (tmp_path / "sabotage_oracle_cases.py").write_text(
        f"from tests.oracle_cases import runner\n\n\ndef broken(case):\n    {breakage}\n\n\nrunner.observe_analysis = broken\n")
    backend = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), str(backend)])}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "sabotage_oracle_cases",
         "tests/test_oracle_case_collection.py::test_analysis[pk-021]"],
        cwd=backend, env=env, capture_output=True, text=True, timeout=300, check=False)
    assert done.returncode == 1 and "1 failed" in done.stdout and seen in done.stdout, done.stdout + done.stderr


def test_hand_written_answers_never_come_from_postgresql():
    # Oracle's side of every test is in the case file; the runner only reads it (no database is asked).
    for case in CASES:
        for test in case.tests:
            assert test.oracle and set(test.oracle) <= {"return", "out", "rows", "table_diffs", "error"}, test.test_id


def test_the_default_pipeline_subset_names_real_cases():
    assert set(DEFAULT_PIPELINE) <= set(BY_ID)


# --- analysis: every case, no database ---------------------------------------------------------------


@pytest.mark.parametrize("case", [_param(c, "analysis") for c in CASES])
def test_analysis(case):
    seen = runner.observe_analysis(case)
    check(case.id, "analysis", runner.judge_analysis(case, seen))


# --- pipeline: on PostgreSQL ---------------------------------------------------------------------------


def _pipeline_cases():
    if os.getenv("PV_ORACLE_CASES") == "all":
        return CASES
    return [BY_ID[i] for i in DEFAULT_PIPELINE]


@pytest.fixture(scope="module")
def admin_url():
    psycopg = pytest.importorskip("psycopg")
    from tests.target_pg import ADMIN_URL, _admin_connect

    try:
        _admin_connect().close()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    return ADMIN_URL


@pytest.mark.parametrize("case", [_param(c, "pipeline") for c in _pipeline_cases()])
def test_db_pipeline(case, admin_url):
    seen = runner.observe_pipeline(case, admin_url)
    check(case.id, "pipeline", runner.judge_pipeline(case, seen))


CLOCK_MUTATIONS = [
    ("tg-002", "trigger:legacy.emp_hire_stamp", "tg-002-a", ":NEW.hired_on := SYSDATE;", "NULL;"),
    ("tg-002", "trigger:legacy.emp_hire_stamp", "tg-002-a", ":= SYSDATE;", ":= DATE '2020-01-01';"),
    ("tg-003", "trigger:legacy.emp_salary_hist", "tg-003-a", "SYSDATE", "NULL"),
    ("rt-018", "procedure:legacy.log_event", "rt-018-a", "SYSDATE", "NULL"),
    # the time of day is lost: the right day, so a window of a day would accept it
    ("tg-002", "trigger:legacy.emp_hire_stamp", "tg-002-a", ":= SYSDATE;", ":= TRUNC(SYSDATE);"),
    ("tg-003", "trigger:legacy.emp_salary_hist", "tg-003-a", "SYSDATE", "TRUNC(SYSDATE)"),
    ("rt-018", "procedure:legacy.log_event", "rt-018-a", "SYSDATE", "TRUNC(SYSDATE)"),
]


@pytest.mark.parametrize("case_id, object_id, test_id, before, after", CLOCK_MUTATIONS)
def test_db_a_clock_column_still_tests_the_stamp(case_id, object_id, test_id, before, after, admin_url):
    # The value of a masked column cannot be fixed, but code that stores no time, or another time, must fail.
    case = BY_ID[case_id]
    assert sum(text.count(before) for text in case.files.values()) == 1
    mutant = dataclasses.replace(case, files={n: text.replace(before, after) for n, text in case.files.items()})
    assert runner.observe_pipeline(case, admin_url)["objects"][object_id]["status"] == "passed"
    assert runner.observe_pipeline(mutant, admin_url)["objects"][object_id]["failed_tests"] == [test_id]


def test_every_masked_test_has_a_mutation_that_loses_the_time_of_day():
    masked = {(c.id, t.test_id) for c in CASES for t in c.tests if t.masked}
    assert masked == {("tg-002", "tg-002-a"), ("tg-003", "tg-003-a"), ("rt-018", "rt-018-a")}
    assert masked == {(case_id, test_id) for case_id, _, test_id, _, after in CLOCK_MUTATIONS if "TRUNC(SYSDATE)" in after}


def test_only_the_servers_time_during_the_test_counts_as_the_clock():
    from app.contracts.models import ExecutionResult, TableDiff

    first, last = datetime(2026, 3, 29, 12, 30, 5), datetime(2026, 3, 29, 12, 30, 7)

    def marked(value, column="at"):
        result = ExecutionResult(engine="postgres", test_id="t", table_diffs=[TableDiff(table="log", inserted=[{column: value}])])
        seen = runner.clock_marked(result, {"log": {"at"}}, (first, last))
        return seen.table_diffs[0].inserted[0][column] == catalogue.CLOCK

    assert marked(first) and marked(last) and marked(first + timedelta(seconds=1))
    assert not marked(first, column="other")
    for wrong in (first - timedelta(seconds=1), last + timedelta(seconds=1), first.replace(hour=0, minute=0, second=0),
                  first - timedelta(hours=1), first + timedelta(hours=5, minutes=30), first - timedelta(days=1),
                  first.replace(tzinfo=timezone.utc), None):
        assert not marked(wrong), wrong


def test_the_clock_tests_run_at_midday_whatever_the_time_is():
    from zoneinfo import ZoneInfo

    for hour in range(24):
        for minute in (0, 59):
            now = datetime(2026, 12, 31, hour, minute, 59, tzinfo=timezone.utc)
            assert now.astimezone(ZoneInfo(runner.midday_zone(hour))).hour == 12


# --- targets prepared by a person ----------------------------------------------------------------------


@pytest.mark.parametrize("row", TARGETS, ids=lambda row: row.id)
def test_db_what_the_target_check_accepts_today(row, admin_url):
    # Records today's behaviour (see targets.py): a changed answer must change the table and the document too.
    run, table = observe_target(row, admin_url)
    expected = ("completed", "passed") if row.accepted else ("not_run", "needs_human")
    assert (run, table) == (("completed", "needs_human") if row.id in FOR_A_PERSON else expected)
