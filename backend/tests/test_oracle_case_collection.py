"""The Oracle case collection (tests/oracle_cases, docs/oracle-case-collection.md): diagnostic tests.

Each case is a hand-written Oracle upload with the outcome PixelVyne should reach, justified from Oracle semantics
and the product's own rules. These tests run the real analysis on every case (no database), and the real pipeline
on PostgreSQL: a representative subset by default, every case with PV_ORACLE_CASES=all. A case whose expectation
the product does not meet yet is a strict expected failure naming its finding (oracle_cases/known.py): the
collection documents defects, it does not fix them.

    PV_ORACLE_CASES=all PV_TEST_ADMIN_URL=... python -m pytest -q tests/test_oracle_case_collection.py
"""

from __future__ import annotations

import json
import os

import pytest

from tests.oracle_cases import catalogue, runner
from tests.oracle_cases.known import FINDINGS, KNOWN, known

CASES = catalogue.load_cases()
BY_ID = {c.id: c for c in CASES}

#: Run on PostgreSQL in the default suite: every category, plain passes, refusals and some known findings.
DEFAULT_PIPELINE = (
    "dn-001", "dn-002", "dn-007", "dn-015", "dn-022", "dn-027", "dn-050", "rt-001", "rt-005", "rt-016",
    "ex-001", "ex-005", "ex-013", "cu-001", "cu-003", "cu-015", "pk-001", "pk-028", "pk-029", "tg-001", "tg-005",
    "tg-024", "dy-001", "dy-009", "co-001", "hi-001", "hi-011", "qn-001", "qn-018", "sc-001", "sc-002", "dd-001",
    "dd-002", "dd-009", "vw-001", "vw-003",
)


def _param(case, level: str):
    finding = known(case.id, level)
    marks = [pytest.mark.xfail(strict=True, reason=f"{finding}: {FINDINGS[finding]}")] if finding else []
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
    for case_id, levels in KNOWN.items():
        assert case_id in BY_ID, case_id
        assert set(levels) <= {"analysis", "pipeline"}, case_id
        assert all(f in FINDINGS for f in levels.values()), case_id
    assert {f for levels in KNOWN.values() for f in levels.values()} <= set(FINDINGS)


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
    assert runner.judge_analysis(case, seen) == []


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
    assert runner.judge_pipeline(case, seen) == []
