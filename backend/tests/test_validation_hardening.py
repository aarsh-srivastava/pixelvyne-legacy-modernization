"""Shared validation hardening (decisions 2, 3 (06512 half), 4, 5, 6 and 11 of 25 Nov).

Each test failed, or would have, before its change:
- decision 4: ORA-00028, ORA-01012, ORA-02396 are session errors (harness), not differences;
- decision 3: a missing table raised inside the object is behaviour, at the call it is harness;
- decision 2 (F2): a failing fixture row or setup call is a harness error, never "same error";
- decision 5 (F12): the stability check leaves out the caller's masked columns;
- decision 11: a table diff stores its rows in one order, whatever the database or hash seed;
- decision 6 (F13): PV_REQUIRE_DB=1 turns database-test skips into failures.
"""

from __future__ import annotations

import datetime as dt
import os
import random
import subprocess
import sys
import textwrap
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import oracledb
import pytest

from app.contracts.models import ExecutionError, ExecutionResult, TableDiff, TestCase, TestStatus
from app.validation import triage
from app.validation.comparator import compare
from app.validation.errors import HARNESS, categorize, is_harness_error
from app.validation.golden_tests import CALC_BONUS
from app.validation.oracle_runner import run_oracle
from app.validation.table_diff import diff_snapshots

BACKEND = Path(__file__).resolve().parents[1]


def _err(code: str, context: str | None = None) -> ExecutionError:
    return ExecutionError(code=code, message=f"{code}: something", context=context)


def _result(engine: str, error: ExecutionError | None = None, **fields) -> ExecutionResult:
    return ExecutionResult(engine=engine, test_id="t1", error=error, **fields)


CASE = TestCase(test_id="t1", object_id=CALC_BONUS, description="d", origin="golden")


# --- decision 4: three more session errors ------------------------------------------------------

@pytest.mark.parametrize("code", ["ORA-00028", "ORA-01012", "ORA-02396"])
def test_a_killed_or_expired_session_is_a_harness_error_not_a_difference(code):
    assert is_harness_error("oracle", _err(code))
    outcome = compare(CASE, _result("oracle", _err(code)), _result("postgres"))
    assert outcome.status is TestStatus.ERROR            # not judged, so never sent to repair


# --- decision 3, the 06512 half: where a missing table was raised -------------------------------

IN_ORACLE_OBJECT = 'ORA-06512: at "LEGACY.CALC_BONUS", line 12\nORA-06512: at line 1'
IN_PG_FUNCTION = "PL/pgSQL function legacy.calc_bonus(numeric) line 12 at EXECUTE"


@pytest.mark.parametrize(("engine", "code", "context", "expected"), [
    ("oracle", "ORA-00942", IN_ORACLE_OBJECT, "undefined_table"),     # dynamic SQL inside the object
    ("oracle", "ORA-00942", "ORA-06512: at line 1", HARNESS),          # only the harness's own call block
    ("oracle", "ORA-00942", None, HARNESS),                            # at the call: a view that is not there
    ("postgres", "42P01", IN_PG_FUNCTION, "undefined_table"),
    ("postgres", "42P01", None, HARNESS),
    ("oracle", "ORA-06550", IN_ORACLE_OBJECT, HARNESS),                # only a missing table moves
    ("postgres", "42883", IN_PG_FUNCTION, HARNESS),
])
def test_a_missing_table_is_behaviour_inside_the_object_and_harness_at_the_call(engine, code, context, expected):
    assert categorize(engine, _err(code, context)) == expected


def test_the_same_missing_table_inside_the_object_on_both_engines_is_the_same_behaviour():
    same = compare(CASE, _result("oracle", _err("ORA-00942", IN_ORACLE_OBJECT)),
                   _result("postgres", _err("42P01", IN_PG_FUNCTION)))
    assert same.status is TestStatus.PASSED
    differs = compare(CASE, _result("oracle", _err("ORA-00942", IN_ORACLE_OBJECT)), _result("postgres"))
    assert differs.status is TestStatus.FAILED                # compared now, where before it was not judged


# --- decision 2 (F2): a fixture or setup failure is a harness error -----------------------------

FIXTURE_CASE = TestCase(test_id="fx", object_id=CALC_BONUS, description="d", origin="rule",
                        fixture_rows={"employees": [{"emp_id": 101, "full_name": "X", "dept_id": 20,
                                                     "hire_date": dt.datetime(2024, 1, 2),
                                                     "base_salary": Decimal("1")}]})


class _OracleClash:
    """A connection whose fixture INSERT fails with ORA-00001, as a clashing key does."""

    def cursor(self):
        return self

    def execute(self, statement, *args, **kwargs):
        if statement.startswith("INSERT INTO EMPLOYEES"):
            raise oracledb.DatabaseError(SimpleNamespace(
                full_code="ORA-00001", message="ORA-00001: unique constraint (LEGACY.EMP_PK) violated"))
        raise AssertionError("the object must not run after a failed fixture row")

    def rollback(self):
        pass


def test_oracle_a_fixture_row_that_fails_is_a_harness_error():
    obj = SimpleNamespace(type=SimpleNamespace(), object_id=CALC_BONUS)
    result = run_oracle(_OracleClash(), obj, FIXTURE_CASE)
    assert result.error.code == "HARNESS"
    assert "fixture or setup step failed" in result.error.message and "ORA-00001" in result.error.message
    assert is_harness_error("oracle", result.error)


class _OracleObjectFails:
    """Setup succeeds (no fixture rows); the object's own query then fails with ORA-01476."""

    def cursor(self):
        return self

    def execute(self, statement, *args, **kwargs):
        raise oracledb.DatabaseError(SimpleNamespace(full_code="ORA-01476", message="ORA-01476: divisor is equal to zero"))

    def rollback(self):
        pass


def test_oracle_an_error_from_the_object_itself_keeps_its_own_code():
    from app.contracts import ObjectType

    view = SimpleNamespace(type=ObjectType.VIEW, object_id="view:legacy.v", name="v")
    case = TestCase(test_id="v1", object_id="view:legacy.v", description="d", origin="golden")
    result = run_oracle(_OracleObjectFails(), view, case)
    assert result.error.code == "ORA-01476" and not is_harness_error("oracle", result.error)


def test_the_same_clash_on_both_engines_is_not_judged_where_before_it_passed():
    oracle = _result("oracle", _err("ORA-00001"))
    postgres = _result("postgres", _err("23505"))
    assert compare(CASE, oracle, postgres).status is TestStatus.PASSED     # the old silent pass
    from app.validation.harness_errors import setup_failed
    outcome = compare(CASE, _result("oracle", setup_failed(_err("ORA-00001"))),
                      _result("postgres", setup_failed(_err("23505"))))
    assert outcome.status is TestStatus.ERROR


# --- decision 5 (F12): the stability check masks the caller's columns ---------------------------

def _inserted(run_id: int) -> ExecutionResult:
    row = {"audit_id": 1, "emp_id": 101, "run_id": run_id, "note": "x"}
    return _result("oracle", table_diffs=[TableDiff(table="salary_audit", inserted=[row])])


def test_two_recordings_that_differ_only_in_a_masked_column_are_stable():
    case = CASE.model_copy(update={"test_id": "t1"})
    first, second = {"t1": _inserted(706)}, {"t1": _inserted(707)}
    assert triage.unstable_cases([case], first, second) == ["t1"]          # golden masks only
    noise = {"salary_audit": {"run_id"}}
    assert triage.unstable_cases([case], first, second, masked_columns=noise) == []
    assert triage.unstable_cases([case], first, second, masked_columns={"salary_audit": {"note"}}) == ["t1"]


# --- decision 11: row order -----------------------------------------------------------------------

BEFORE = [{"id": i, "v": "a"} for i in range(1, 4)]
AFTER = BEFORE[:1] + [{"id": i, "v": "b"} for i in (2, 3)] + [{"id": i, "v": "new"} for i in (10, 11, 12, 13)]


@pytest.mark.parametrize("keys", [["id"], []])
def test_a_table_diff_is_stored_in_one_order_whatever_order_the_rows_came_in(keys):
    expected = diff_snapshots("t", keys, BEFORE, AFTER)
    for seed in range(20):
        shuffled_before, shuffled_after = BEFORE[:], AFTER[:]
        random.Random(seed).shuffle(shuffled_before)
        random.Random(seed + 100).shuffle(shuffled_after)
        assert diff_snapshots("t", keys, shuffled_before, shuffled_after) == expected
    if keys:
        assert [r["id"] for r in expected.inserted] == [10, 11, 12, 13]     # numeric, not text, order


def test_the_order_does_not_depend_on_pythons_hash_seed():
    script = ("from app.validation.table_diff import diff_snapshots\n"
              f"d = diff_snapshots('t', ['id'], {BEFORE!r}, {AFTER!r})\n"
              "print([r['id'] for r in d.inserted], [u['key']['id'] for u in d.updated])")
    outputs = {subprocess.run([sys.executable, "-c", script], cwd=BACKEND, capture_output=True, text=True, check=True,
                              env={**os.environ, "PYTHONHASHSEED": str(seed)}).stdout for seed in (1, 2, 3, 4)}
    assert outputs == {"[10, 11, 12, 13] [2, 3]\n"}


def test_numbers_sort_numerically_and_text_that_looks_like_nan_sorts_as_text():
    rows = [{"id": "NaN"}, {"id": "b"}, {"id": "10"}, {"id": "2"}, {"id": "Infinity"}]
    diff = diff_snapshots("t", ["id"], [], rows)
    assert [r["id"] for r in diff.inserted] == ["2", "10", "Infinity", "NaN", "b"]


# --- decision 6 (F13): PV_REQUIRE_DB=1 ------------------------------------------------------------

def _run_inner(tmp_path: Path, require: bool) -> str:
    (tmp_path / "conftest.py").write_text(
        "from tests.require_db import pytest_make_collect_report, pytest_runtest_makereport  # noqa: F401\n")
    (tmp_path / "test_inner.py").write_text(textwrap.dedent("""
        import pytest

        def test_needs_postgres():
            pytest.skip("PostgreSQL for target tests not reachable (OperationalError)")

        def test_other_skip():
            pytest.skip("edge_corpus.json is not recorded yet")

        def test_plain():
            pass
    """))
    env = {k: v for k, v in os.environ.items() if k != "PV_REQUIRE_DB"}
    if require:
        env["PV_REQUIRE_DB"] = "1"
    env["PYTHONPATH"] = str(BACKEND)
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfs", str(tmp_path)],
                          cwd=tmp_path, capture_output=True, text=True, env=env)
    return done.stdout


def test_without_pv_require_db_a_database_skip_stays_a_skip(tmp_path):
    out = _run_inner(tmp_path, require=False)
    assert "1 passed, 2 skipped" in out


def test_with_pv_require_db_a_database_skip_fails_and_other_skips_stay(tmp_path):
    out = _run_inner(tmp_path, require=True)
    assert "1 failed, 1 passed, 1 skipped" in out
    assert "PV_REQUIRE_DB=1: this database test would have skipped" in out
