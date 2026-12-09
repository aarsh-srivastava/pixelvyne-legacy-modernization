"""Decision 23: the generated-test report never carries sampled customer data."""

from __future__ import annotations

import json

from app.contracts import ObjectStatus
from app.contracts.models import ExecutionResult
from app.validation import generic
from app.validation.generic_run import MASKED, masked_inputs, run_generated, sampled_values
from tests.test_review_24nov import CALC_BONUS, CASES, OBJECTS, SEED_SAMPLE, _Ora


def test_every_value_of_the_data_sample_is_known_as_sampled():
    sampled = sampled_values(SEED_SAMPLE)
    for values in SEED_SAMPLE.values.values():
        assert {v for v in values if v not in (None, "")} <= sampled
    for row in SEED_SAMPLE.rows.values():
        assert {v for v in row.values() if v not in (None, "")} <= sampled


def test_sampled_inputs_are_masked_and_synthetic_ones_kept():
    sampled = frozenset({101, "Ann Smith"})
    assert masked_inputs({"p_emp_id": 101, "p_name": "Ann Smith", "p_x": None, "p_y": "", "p_z": 999999},
                         sampled) == {"p_emp_id": MASKED, "p_name": MASKED, "p_x": None, "p_y": "", "p_z": 999999}


def test_a_reported_difference_shows_no_sampled_value_and_no_result_value(monkeypatch):
    """Every calc_bonus case differs on PostgreSQL by a recognisable result; the report (as
    written to generated_tests.json) must show neither the sampled inputs nor the results."""
    bonus = [c for c in CASES if c.object_id == CALC_BONUS]
    sampled = sampled_values(SEED_SAMPLE)
    keyed = [c for c in bonus if any(v in sampled for v in c.inputs.values() if v is not None)]
    assert keyed, "some cases must use sampled keys, or this test proves nothing"

    def oracle(conn, obj, case, tables, objs):
        return ExecutionResult(engine="oracle", test_id=case.test_id, out_params={"p_bonus": 7777.77})

    def postgres(conn, obj, case, tables, objs):
        return ExecutionResult(engine="postgres", test_id=case.test_id, out_params={"p_bonus": 8888.88})

    class _Pg:
        def rollback(self):
            pass

    monkeypatch.setattr(generic, "sample_data", lambda *a, **k: SEED_SAMPLE)
    report = run_generated(OBJECTS, {CALC_BONUS: ObjectStatus.PASSED}, oracle_connect=_Ora, postgres_runner=_Pg(),
                           run_oracle=oracle, run_postgres=postgres, exists=lambda t, c, v: False)
    assert report.differences
    written = json.dumps(report.as_json(), default=str)
    assert "7777.77" not in written and "8888.88" not in written
    for case in keyed:
        diff = next(d for d in report.differences if d.test_id == case.test_id)
        for name, value in case.inputs.items():
            if value is not None and value in sampled:
                assert diff.inputs[name] == MASKED
    assert all("values masked" in d.reason for d in report.differences if d.failure_class == "translation_defect")


# --- review of 30 Nov (Aarsh): other forms of a sampled value, and messages ---------------------------

def test_a_sampled_value_in_another_type_case_or_spacing_is_masked():
    import datetime as dt
    from decimal import Decimal

    sampled = frozenset({101, Decimal("2500.50"), "Ann Smith", dt.date(2024, 3, 31)})
    got = masked_inputs({"a": "101", "b": Decimal("101.0"), "c": 2500.5, "d": " ANN SMITH ", "e": "ann smith-x",
                         "f": dt.datetime(2024, 3, 31), "g": ["x", "Ann Smith"], "h": {"k": 101},
                         "keep_key": 101 + 1000, "keep_text": "Ann", "keep_none": None, "keep_bool": True}, sampled)
    assert [k for k, v in got.items() if v == MASKED] == ["a", "b", "c", "d", "e", "f", "g", "h"]
    assert got["keep_key"] == 1101 and got["keep_text"] == "Ann" and got["keep_none"] is None


def test_scrub_masks_sampled_values_quoted_in_a_message_and_keeps_the_rest():
    import datetime as dt

    from app.validation.generic_run import MASKED_IN_TEXT, scrub

    sampled = frozenset({1017, "Ann Smith", dt.date(2024, 3, 31), "ab"})
    text = 'Key (emp_id)=(1017) already exists; value "ANN SMITH" on 2024-03-31; 10170 and ab stay'
    out = scrub(text, sampled)
    assert "1017)" not in out and "ANN SMITH" not in out and "2024-03-31" not in out
    assert out.count(MASKED_IN_TEXT) == 3 and "10170" in out and " ab stay" in out


def test_every_message_in_the_report_is_scrubbed(monkeypatch):
    """A difference of any class, and the "could not run" messages, quote error text that can
    carry a sampled value: none of it reaches the written report."""
    bonus = [c for c in CASES if c.object_id == CALC_BONUS]
    sampled = sampled_values(SEED_SAMPLE)
    texts = sorted(v for v in sampled if isinstance(v, str) and len(v) >= 4)
    numbers = sorted(v for v in sampled if isinstance(v, int) and not isinstance(v, bool) and v >= 100)
    assert texts or numbers, "the seed sample must hold a value to plant"
    planted = texts[0] if texts else str(numbers[0])
    from app.contracts.models import ExecutionError

    def oracle(conn, obj, case, tables, objs):
        return ExecutionResult(engine="oracle", test_id=case.test_id, out_params={"p_bonus": 1})

    def postgres(conn, obj, case, tables, objs):
        if case.test_id == bonus[0].test_id:   # the object fails on the target, quoting a customer value
            return ExecutionResult(engine="postgres", test_id=case.test_id, error=ExecutionError(
                code="42883", message=f"function calc_bonus(text) does not exist near '{planted.upper()}'"))
        return ExecutionResult(engine="postgres", test_id=case.test_id, out_params={"p_bonus": 2})

    class _Pg:
        def rollback(self):
            pass

    monkeypatch.setattr(generic, "sample_data", lambda *a, **k: SEED_SAMPLE)
    report = run_generated(OBJECTS, {CALC_BONUS: ObjectStatus.PASSED}, oracle_connect=_Ora, postgres_runner=_Pg(),
                           run_oracle=oracle, run_postgres=postgres, exists=lambda t, c, v: False)
    assert report.could_not_run, "the planted error must be reported, or this test proves nothing"
    written = json.dumps(report.as_json(), default=str)
    assert planted.lower() not in written.lower()
