"""Stricter cross-engine comparison (H2, audit of 10 Dec; approved by Aarsh).

Before, the comparator could call different results equal:
* S1 kinds: a number equalled the same digits as text (5 == '5'); True equalled 1.
* S2 time zones: the zone was dropped, so different instants with the same clock time were
  equal and the same instant in two zones was not.
* S3 application errors: RAISE_APPLICATION_ERROR on Oracle and RAISE on PostgreSQL were both
  "user_raised" whatever their messages said.
Each section below fails on the old comparator. The guards hold what must not change: numbers by
value, a date vs the same day at midnight, other errors by category only, update-diff labels.
"""

import datetime as dt
from decimal import Decimal

import pytest

from app.contracts.models import ExecutionError, ExecutionResult, TableDiff, TestCase, TestStatus
from app.validation.answer_key import answer_key_diffs
from app.validation.comparator import application_message, compare, values_equal

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
UTC = dt.timezone.utc
CASE = TestCase(test_id="h2-01", object_id="function:legacy.f", description="h2")


def result(engine, **fields):
    return ExecutionResult(engine=engine, test_id=CASE.test_id, **fields)


def outcome(src, tgt):
    return compare(CASE, result("oracle", **src), result("postgres", **tgt))


# ------------------------------------------------------------------ S1: kinds


@pytest.mark.parametrize("a, b", [
    (5, "5"), (Decimal("5"), "5.00"), ("007", 7), (True, 1), (False, 0), (Decimal("1"), True),
    (dt.date(2026, 1, 1), "2026-01-01"),
], ids=["int-text", "decimal-text", "text-int", "true-1", "false-0", "1-true", "date-text"])
def test_values_of_different_kinds_are_never_equal(a, b):
    assert not values_equal(a, b)
    assert not values_equal(b, a)


def test_a_function_returning_text_instead_of_a_number_fails():
    out = outcome({"return_value": Decimal("24000")}, {"return_value": "24000"})
    assert out.status is TestStatus.FAILED
    assert [d.path for d in out.diffs] == ["return_value"]


def test_rows_with_text_instead_of_numbers_fail():
    out = outcome({"rows": [{"emp_id": 101, "grade": "G1"}]}, {"rows": [{"emp_id": "101", "grade": "G1"}]})
    assert out.status is TestStatus.FAILED
    assert {d.kind for d in out.diffs} == {"missing", "extra"}


def test_the_recorded_answer_path_is_strict_too():
    case = TestCase(test_id="cb-01", object_id="procedure:legacy.calc_bonus", description="Happy path, rating A",
                    inputs={"p_emp_id": 102, "p_override": None})
    text = result("postgres", out_params={"p_bonus": "24000"})   # equal before H2: canon(24000.00) == "24000"
    number = result("postgres", out_params={"p_bonus": Decimal("24000")})
    assert [d.path for d in answer_key_diffs(case, text)] == ["out_params.p_bonus"]
    assert answer_key_diffs(case, number) == []


@pytest.mark.parametrize("a, b", [
    (24000, Decimal("24000.00")), (5, 5.0), (Decimal("0.10"), 0.1), (True, True), ("G1", "G1"), (None, None),
    (dt.date(2026, 1, 1), dt.datetime(2026, 1, 1)),
], ids=["int-decimal", "int-float", "decimal-float", "bools", "texts", "nulls", "date-midnight"])
def test_same_kind_values_compare_as_before(a, b):
    assert values_equal(a, b) and values_equal(b, a)


def test_null_is_not_empty_text():
    assert not values_equal(None, "")


# ------------------------------------------------------------------ S2: time zones


def test_the_same_instant_in_two_zones_is_equal():
    assert values_equal(dt.datetime(2026, 1, 1, 15, 30, tzinfo=IST), dt.datetime(2026, 1, 1, 10, 0, tzinfo=UTC))


def test_the_same_clock_time_in_two_zones_is_not_equal():
    assert not values_equal(dt.datetime(2026, 1, 1, 10, 0, tzinfo=IST), dt.datetime(2026, 1, 1, 10, 0, tzinfo=UTC))


def test_an_aware_and_a_naive_timestamp_are_never_equal():
    assert not values_equal(dt.datetime(2026, 1, 1, 10, 0, tzinfo=UTC), dt.datetime(2026, 1, 1, 10, 0))


def test_rows_compare_aware_timestamps_as_instants():
    same = outcome({"rows": [{"at": dt.datetime(2026, 1, 1, 15, 30, tzinfo=IST)}]},
                   {"rows": [{"at": dt.datetime(2026, 1, 1, 10, 0, tzinfo=UTC)}]})
    shifted = outcome({"rows": [{"at": dt.datetime(2026, 1, 1, 10, 0, tzinfo=IST)}]},
                      {"rows": [{"at": dt.datetime(2026, 1, 1, 10, 0, tzinfo=UTC)}]})
    assert same.status is TestStatus.PASSED
    assert shifted.status is TestStatus.FAILED


# ------------------------------------------------------------------ S3: application error messages


def app_error(engine, code, message):
    return {"error": ExecutionError(code=code, message=message)}


def test_the_same_application_message_passes():
    out = outcome(app_error("oracle", "ORA-20010", "ORA-20010: Order 5001 is not NEW"),
                  app_error("postgres", "P0001", "Order 5001 is not NEW"))
    assert out.status is TestStatus.PASSED


def test_a_different_application_message_fails_with_both_texts():
    out = outcome(app_error("oracle", "ORA-20010", "ORA-20010: Order 5001 is not NEW"),
                  app_error("postgres", "P0001", "Not enough stock for product 202"))
    assert out.status is TestStatus.FAILED
    [diff] = out.diffs
    assert (diff.path, diff.source_value, diff.target_value) == (
        "error.message", "Order 5001 is not NEW", "Not enough stock for product 202")


def test_an_oracle_style_prefix_on_postgresql_is_ignored_too():
    out = outcome(app_error("oracle", "ORA-20011", "ORA-20011: Not enough stock for product 202"),
                  app_error("postgres", "P0001", "ORA-20011: Not enough stock for product 202"))
    assert out.status is TestStatus.PASSED


def test_other_errors_still_compare_by_category_only():
    out = outcome(app_error("oracle", "ORA-01403", "ORA-01403: no data found"),
                  app_error("postgres", "P0002", 'query returned no rows'))
    assert out.status is TestStatus.PASSED


def test_a_category_mismatch_is_reported_as_before():
    out = outcome(app_error("oracle", "ORA-20010", "ORA-20010: Order 5001 is not NEW"),
                  app_error("postgres", "P0002", "query returned no rows"))
    assert [(d.path, d.source_value, d.target_value) for d in out.diffs] == [("error", "user_raised", "no_data_found")]


def test_application_message_strips_only_a_leading_application_error_code():
    assert application_message(ExecutionError(code="ORA-20010", message="ORA-20010: Order is not NEW")) == "Order is not NEW"
    assert application_message(ExecutionError(code="P0001", message="see ORA-20010: later")) == "see ORA-20010: later"
    assert application_message(ExecutionError(code="ORA-01403", message="ORA-01403: no data found")) == \
        "ORA-01403: no data found"                     # not an application error: left as it is
    assert application_message(ExecutionError(code="ORA-20010", message="ORA-20010:  two spaces")) == " two spaces"
    assert application_message(None) == ""


def test_messages_differing_only_in_whitespace_are_different():
    out = outcome(app_error("oracle", "ORA-20010", "ORA-20010: Order 5001 is not NEW"),
                  app_error("postgres", "P0001", "Order 5001 is not NEW "))
    assert out.status is TestStatus.FAILED


# ------------------------------------------------------------------ guard: update-diff labels unchanged


def test_update_diff_labels_keep_their_format():
    def diff(value):
        return [TableDiff(table="employees", updated=[{"key": {"emp_id": 108}, "before": {"emp_id": 108, "base_salary": 1},
                                                       "after": {"emp_id": 108, "base_salary": value}}])]
    out = outcome({"table_diffs": diff(Decimal("2"))}, {"table_diffs": diff(Decimal("3"))})
    assert [d.path for d in out.diffs] == ["table_diffs.employees.updated[emp_id=108].base_salary"]
