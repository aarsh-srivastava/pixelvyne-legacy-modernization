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


def test_db_postgres_contexts_for_a_missing_table_are_classed_by_where_it_was_raised():
    """Real PostgreSQL contexts, captured live: standalone function (dynamic SQL), nested call, a
    procedure (how a package member is deployed), an anonymous DO block, and a missing view at the call."""
    from app.contracts.models import ExecutionError
    from app.validation.errors import HARNESS, categorize
    from tests.target_pg import _admin_connect

    try:
        conn = _admin_connect()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    with conn as c:
        c.autocommit = True
        c.execute("DROP SCHEMA IF EXISTS pv_ctx CASCADE; CREATE SCHEMA pv_ctx")
        try:
            c.execute("CREATE FUNCTION pv_ctx.standalone() RETURNS int LANGUAGE plpgsql AS $$ DECLARE n int; "
                      "BEGIN EXECUTE 'SELECT count(*) FROM pv_ctx.gone' INTO n; RETURN n; END $$")
            c.execute("CREATE FUNCTION pv_ctx.outer_fn() RETURNS int LANGUAGE plpgsql AS $$ "
                      "BEGIN RETURN pv_ctx.standalone(); END $$")
            c.execute("CREATE PROCEDURE pv_ctx.member() LANGUAGE plpgsql AS $$ "
                      "BEGIN EXECUTE 'DELETE FROM pv_ctx.gone'; END $$")
            cases = {"SELECT pv_ctx.standalone()": "undefined_table", "SELECT pv_ctx.outer_fn()": "undefined_table",
                     "CALL pv_ctx.member()": "undefined_table",
                     "DO $$ BEGIN EXECUTE 'SELECT 1 FROM pv_ctx.gone'; END $$": HARNESS,
                     "SELECT * FROM pv_ctx.no_view": HARNESS}
            for statement, expected in cases.items():
                with pytest.raises(psycopg.Error) as raised:
                    c.execute(statement)
                error = ExecutionError(code=raised.value.sqlstate, message="m", context=raised.value.diag.context)
                assert (statement, categorize("postgres", error)) == (statement, expected)
        finally:
            c.execute("DROP SCHEMA pv_ctx CASCADE")
