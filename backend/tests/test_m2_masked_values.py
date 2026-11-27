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
