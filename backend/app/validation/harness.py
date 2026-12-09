"""Validate one converted object: run every test on both engines and compare.

This is the entry point the LangGraph workflow will call. Connections are passed in,
so the same code runs from a laptop script, a test, or the Celery worker.

ValidationResult.status:
  passed           every test passed
  requires_repair  at least one behavioural failure: send FailureReport to the converter
  needs_human      no behavioural failure, but the harness could not judge some tests
`failed` counts behavioural failures only; harness errors show as TestStatus.ERROR.

``objects`` (step 7b) maps object_id -> IRObject for the routines a test's setup calls,
e.g. monthly_payroll before close_month. Rows are compared in order when the test names
``order_by`` (a view test), as a multiset otherwise.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Iterable, Mapping

from app.contracts.models import (
    ExecutionError,
    ExecutionResult,
    IRObject,
    TestCase,
    TestOutcome,
    TestStatus,
    ValidationResult,
    ValidationStatus,
)
from app.validation.comparator import compare
from app.validation.oracle_runner import run_oracle
from app.validation.postgres_runner import run_postgres


def _guarded(engine: str, runner, conn, obj, case, watch_tables, objects=None) -> ExecutionResult:
    """A runner that crashes (unsupported object, bad connection, refused action) is a harness error."""
    try:
        return runner(conn, obj, case, watch_tables, objects)
    except Exception as exc:  # noqa: BLE001 - anything here means "could not judge"
        return ExecutionResult(
            engine=engine,
            test_id=case.test_id,
            error=ExecutionError(code="HARNESS", message=f"{type(exc).__name__}: {exc}"),
        )


def run_case(
    oracle_conn,
    pg_conn,
    obj: IRObject,
    case: TestCase,
    watch_tables: Iterable[str] = (),
    masked_columns: dict[str, set[str]] | None = None,
    objects: Mapping[str, IRObject] | None = None,
) -> TestOutcome:
    return run_case_with(lambda o, c, t, objs: run_oracle(oracle_conn, o, c, t, objs), pg_conn, obj, case,
                         watch_tables, masked_columns, objects)


def run_case_with(
    run_source: Callable,
    pg_conn,
    obj: IRObject,
    case: TestCase,
    watch_tables: Iterable[str] = (),
    masked_columns: dict[str, set[str]] | None = None,
    objects: Mapping[str, IRObject] | None = None,
    categorize_source: Callable | None = None,
) -> TestOutcome:
    """run_case with the source side given as a function (the dialect's source_session,
    decision 14) and its error classifier (None: Oracle's)."""
    tables = list(watch_tables)
    source = _guarded("oracle", lambda _conn, *args: run_source(*args), None, obj, case, tables, objects)
    target = _guarded("postgres", run_postgres, pg_conn, obj, case, tables, objects)
    return compare(case, source, target, ordered_rows=bool(case.order_by), masked_columns=masked_columns,
                   categorize_source=categorize_source)


def validate_object(
    oracle_conn,
    pg_conn,
    obj: IRObject,
    cases: list[TestCase],
    conversion_version: int = 1,
    watch_tables: Iterable[str] = (),
    masked_columns: dict[str, set[str]] | None = None,
    objects: Mapping[str, IRObject] | None = None,
) -> ValidationResult:
    return validate_with(lambda o, c, t, objs: run_oracle(oracle_conn, o, c, t, objs), pg_conn, obj, cases,
                         conversion_version, watch_tables, masked_columns, objects)


def validate_with(
    run_source: Callable,
    pg_conn,
    obj: IRObject,
    cases: list[TestCase],
    conversion_version: int = 1,
    watch_tables: Iterable[str] = (),
    masked_columns: dict[str, set[str]] | None = None,
    objects: Mapping[str, IRObject] | None = None,
    categorize_source: Callable | None = None,
) -> ValidationResult:
    """validate_object with the source side given as a function (decision 14)."""
    tables = list(watch_tables)
    outcomes = [run_case_with(run_source, pg_conn, obj, c, tables, masked_columns, objects, categorize_source)
                for c in cases]
    passed = sum(o.status == TestStatus.PASSED for o in outcomes)
    failed = sum(o.status == TestStatus.FAILED for o in outcomes)
    errors = sum(o.status == TestStatus.ERROR for o in outcomes)
    if failed:
        status = ValidationStatus.REQUIRES_REPAIR
    elif errors:
        status = ValidationStatus.NEEDS_HUMAN
    else:
        status = ValidationStatus.PASSED
    return ValidationResult(
        object_id=obj.object_id,
        conversion_version=conversion_version,
        tests=outcomes,
        passed=passed,
        failed=failed,
        status=status,
    )
