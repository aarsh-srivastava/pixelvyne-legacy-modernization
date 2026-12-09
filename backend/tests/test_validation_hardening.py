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


# --- Review of 25 Nov (ChatGPT for Aarsh): more 06512 forms, and F2 in each direction ---------------

# Oracle 23 as recorded on Tarun's PC on 25 Nov (generic_corpus_v4.json), and Oracle's documented
# forms for a package member, a nested call and a trigger (not yet seen live: no such case was recorded).
ORACLE_STANDALONE = 'ORA-06512: at "LEGACY.CALC_BONUS", line 15\nORA-06512: at line 1'          # recorded
ORACLE_PACKAGED = 'ORA-06512: at "LEGACY.PAYROLL_PKG", line 40\nORA-06512: at line 1'           # documented
ORACLE_NESTED = ('ORA-06512: at "LEGACY.GET_EMP_GRADE", line 7\nORA-06512: at "LEGACY.CALC_BONUS", line 9\n'
                 'ORA-06512: at line 1')                                                          # documented
ORACLE_TRIGGER = 'ORA-06512: at "LEGACY.EMP_SALARY_AUDIT_TRG", line 5'                            # documented
ORACLE_ANONYMOUS = "ORA-06512: at line 1"                                                         # recorded
# PostgreSQL 16.15, recorded 25 Nov (test_validation_hardening_db.py captures them live again).
PG_STANDALONE = "PL/pgSQL function ctxprobe.standalone() line 2 at EXECUTE"
PG_PACKAGED = "PL/pgSQL function payroll_pkg.close_month(integer) line 6 at EXECUTE"
PG_NESTED = ("PL/pgSQL function ctxprobe.standalone() line 2 at EXECUTE\n"
             "PL/pgSQL function ctxprobe.outer_fn() line 2 at RETURN")
PG_ANONYMOUS = "PL/pgSQL function inline_code_block line 1 at EXECUTE"


@pytest.mark.parametrize(("engine", "code", "context", "expected"), [
    ("oracle", "ORA-00942", ORACLE_STANDALONE, "undefined_table"),     # standalone procedure, dynamic SQL
    ("oracle", "ORA-00942", ORACLE_PACKAGED, "undefined_table"),       # packaged procedure
    ("oracle", "ORA-00942", ORACLE_NESTED, "undefined_table"),         # nested call
    ("oracle", "ORA-00942", ORACLE_TRIGGER, "undefined_table"),        # in a trigger
    ("oracle", "ORA-00942", ORACLE_ANONYMOUS, HARNESS),                # anonymous block only: the call
    ("postgres", "42P01", PG_STANDALONE, "undefined_table"),
    ("postgres", "42P01", PG_PACKAGED, "undefined_table"),
    ("postgres", "42P01", PG_NESTED, "undefined_table"),
    ("postgres", "42P01", PG_ANONYMOUS, HARNESS),                      # a DO block is not a stored object
])
def test_06512_forms(engine, code, context, expected):
    assert categorize(engine, _err(code, context)) == expected


@pytest.mark.parametrize("failing_side", ["oracle", "postgres"])
def test_f2_a_setup_that_fails_on_one_engine_only_is_not_judged(failing_side):
    """The other engine set up fine and ran the object: still not a behavioural difference, because
    the two sides did not run the same test. Either direction ends ERROR (not judged), never FAILED."""
    from app.validation.harness_errors import setup_failed

    ran = {"oracle": _result("oracle", return_value=Decimal("7")),
           "postgres": _result("postgres", return_value=Decimal("7"))}
    codes = {"oracle": "ORA-01403", "postgres": "P0002"}
    ran[failing_side] = _result(failing_side, setup_failed(_err(codes[failing_side])))
    outcome = compare(CASE, ran["oracle"], ran["postgres"])
    assert outcome.status is TestStatus.ERROR
    assert is_harness_error(failing_side, ran[failing_side].error)


def test_f2_oracle_runner_setup_failure_against_a_postgres_side_that_ran():
    """End to end on the Oracle runner: its fixture row fails, PostgreSQL's side ran normally."""
    oracle = run_oracle(_OracleClash(), SimpleNamespace(type=SimpleNamespace(), object_id=CALC_BONUS), FIXTURE_CASE)
    postgres = _result("postgres", out_params={"p_bonus": Decimal("500")})
    assert compare(FIXTURE_CASE, oracle, postgres).status is TestStatus.ERROR


def test_pv_require_db_recognises_every_database_skip_written_in_the_tests():
    """The hook matches skip messages by text (documented in require_db.py). This guard reads every
    pytest.skip and importorskip in tests/ that is about PostgreSQL, and checks the pattern matches it,
    so a reworded skip fails here instead of silently escaping PV_REQUIRE_DB."""
    import re as _re

    from tests.require_db import DATABASE_SKIP

    tests_dir = Path(__file__).parent
    skips = []
    for path in sorted(tests_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        skips += [(path.name, m) for m in _re.findall(r'pytest\.skip\(f?"([^"]*PostgreSQL[^"]*)"', text)]
        skips += [(path.name, "could not import 'psycopg'") for _ in _re.findall(r'importorskip\("psycopg"\)', text)]
    assert len(skips) >= 12                                   # the database skips that exist on 25 Nov
    unmatched = [(name, s) for name, s in skips if not DATABASE_SKIP.search(s.replace("{type(exc).__name__}", "X"))]
    assert unmatched == []


# --- Review of 25 Nov, v3: table snapshots are harness steps; numeric-looking text ties ---------------

class _Cursor:
    def __init__(self):
        self.statements = []

    def execute(self, statement, *args, **kwargs):
        self.statements.append(statement)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Conn:
    def __init__(self):
        self.cur = _Cursor()

    def cursor(self, **kwargs):
        return self.cur

    def rollback(self):
        pass


PROC_CASE = TestCase(test_id="ap1", object_id="procedure:legacy.apply_raise", description="d", origin="golden",
                     inputs={"p_emp_id": 101})
PROC = SimpleNamespace(type=None, object_id="procedure:legacy.apply_raise", name="apply_raise")


def _oracle_error(code):
    return oracledb.DatabaseError(SimpleNamespace(full_code=code, message=f"{code}: snapshot query failed"))


def _pg_error(code):
    import psycopg

    exc = psycopg.errors.lookup(code)("snapshot query failed")
    return exc


@pytest.mark.parametrize("engine", ["oracle", "postgres"])
@pytest.mark.parametrize("failing", ["before", "after"])
def test_a_table_snapshot_that_fails_is_a_harness_error_not_the_objects_behaviour(monkeypatch, engine, failing):
    """The snapshot before the object runs and the one after are the harness looking at a table, not
    the object running. Before, a failure in either was recorded as the object's own error."""
    from app.contracts import ObjectType
    from app.validation import oracle_runner, postgres_runner

    runner = oracle_runner if engine == "oracle" else postgres_runner
    error = _oracle_error("ORA-00942") if engine == "oracle" else _pg_error("42P01")
    calls = {"snapshots": 0}

    def snapshot(cur, table):
        calls["snapshots"] += 1
        if (failing == "before") == (calls["snapshots"] == 1):
            raise error
        return (["emp_id"], [{"emp_id": 101}])

    monkeypatch.setattr(runner, "_snapshot", snapshot)
    monkeypatch.setattr(runner, "_call", lambda cur, obj, inputs: (None, {}))
    if engine == "postgres":
        monkeypatch.setattr(runner, "_require_runner", lambda *a, **k: None, raising=False)
    proc = SimpleNamespace(**{**PROC.__dict__, "type": ObjectType.PROCEDURE})
    run = runner.run_oracle if engine == "oracle" else runner.run_postgres
    result = run(_Conn(), proc, PROC_CASE, ["employees"])
    assert result.error.code == "HARNESS", result.error
    step = "table snapshot before the object ran" if failing == "before" else "table snapshot after the object ran"
    assert result.error.message.startswith(f"{step} failed, the case was not judged: ")
    assert is_harness_error(engine, result.error)


def test_an_error_from_the_object_between_the_snapshots_is_still_its_own(monkeypatch):
    from app.contracts import ObjectType
    from app.validation import oracle_runner

    monkeypatch.setattr(oracle_runner, "_snapshot", lambda cur, table: (["emp_id"], []))

    def call(cur, obj, inputs):
        raise _oracle_error("ORA-01403")

    monkeypatch.setattr(oracle_runner, "_call", call)
    proc = SimpleNamespace(**{**PROC.__dict__, "type": ObjectType.PROCEDURE})
    result = oracle_runner.run_oracle(_Conn(), proc, PROC_CASE, ["employees"])
    assert result.error.code == "ORA-01403"


def test_numeric_looking_text_that_ties_as_a_number_is_ordered_by_its_text():
    """'01' and '1' are the same number; v2 kept their database order (a stable sort on a tie). Now
    the text breaks the tie, so the stored order no longer depends on the database."""
    rows = [{"code": "1", "n": "b"}, {"code": "01", "n": "a"}, {"code": "1.0", "n": "c"}, {"code": "2", "n": "d"}]
    expected = diff_snapshots("t", ["code"], [], rows)
    assert [r["code"] for r in expected.inserted] == ["01", "1", "1.0", "2"]
    for seed in range(10):
        shuffled = rows[:]
        random.Random(seed).shuffle(shuffled)
        assert diff_snapshots("t", ["code"], [], shuffled) == expected
        assert diff_snapshots("t", [], [], shuffled).inserted == diff_snapshots("t", [], [], rows).inserted


def test_updated_rows_are_stored_in_one_order_whatever_order_the_rows_came_in():
    """The updated branch, explicitly (review of 25 Nov, v3 round): each update is keyed, and the
    list is sorted by that key, numbers numerically and numeric-looking text by its text on a tie."""
    before = [{"id": i, "code": c, "v": "old"} for i, c in ((10, "1"), (2, "01"), (7, "x"), (1, "2"))]
    after = [{**r, "v": "new"} for r in before]
    expected = diff_snapshots("t", ["id"], before, after)
    assert [u["key"]["id"] for u in expected.updated] == [1, 2, 7, 10]
    by_code = diff_snapshots("t", ["code"], before, after)
    assert [u["key"]["code"] for u in by_code.updated] == ["01", "1", "2", "x"]
    for seed in range(20):
        b, a = before[:], after[:]
        random.Random(seed).shuffle(b)
        random.Random(seed + 50).shuffle(a)
        assert diff_snapshots("t", ["id"], b, a) == expected
        assert diff_snapshots("t", ["code"], b, a) == by_code
