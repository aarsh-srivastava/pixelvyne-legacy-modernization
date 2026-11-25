"""F2 on a real PostgreSQL target (decision 2 of 25 Nov): a fixture row that clashes with an
existing key is a harness error, so the case is not judged, and nothing is left behind."""

from __future__ import annotations

import pytest

from app.validation.errors import is_harness_error
from tests.test_validation_hardening import FIXTURE_CASE

psycopg = pytest.importorskip("psycopg")

from app.validation.golden_tests import CALC_BONUS  # noqa: E402
from app.validation.postgres_runner import run_postgres  # noqa: E402
from tests.test_validation_7b import WATCH  # noqa: E402
from tests.test_validation_7b import sample as _sample_fixture  # noqa: E402
from tests.test_validation_7b import target as _target_fixture  # noqa: E402

sample = _sample_fixture
target = _target_fixture


def test_db_a_fixture_row_that_clashes_is_a_harness_error_and_is_rolled_back(target, sample):
    runner = target["runner"]
    taken = runner.execute("SELECT min(emp_id) FROM employees").fetchone()[0]
    total = runner.execute("SELECT count(*) FROM employees").fetchone()[0]
    runner.rollback()
    row = {**FIXTURE_CASE.fixture_rows["employees"][0], "emp_id": taken}
    case = FIXTURE_CASE.model_copy(update={"fixture_rows": {"employees": [row]}})
    result = run_postgres(runner, sample[CALC_BONUS], case, WATCH, sample)
    assert result.error.code == "HARNESS" and "23505" in result.error.message
    assert is_harness_error("postgres", result.error)
    assert runner.execute("SELECT count(*) FROM employees").fetchone()[0] == total
    runner.rollback()
