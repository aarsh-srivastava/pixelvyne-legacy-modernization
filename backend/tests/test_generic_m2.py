"""M2 prototype (DRAFT, step A): generated tests for any function or procedure.

Section 1 needs no database: deterministic generation, keys from the code and the DDL, values per
type, the ADD_MONTHS date rule, the recording header. Section 2 deploys the real converter's
output into a throwaway PostgreSQL database (the 7b ``target`` fixture), samples the seeded data
from it and checks M2-2 against PostgreSQL: each known careless conversion gives a different
result from the real conversion on at least one generated case. Section 3 replays the Oracle
recording (scripts/record_generic.py), when there is one: M2-3 (the real conversion passes)
and M2-2 against Oracle itself (each careless conversion fails a generated case).
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from app.contracts.models import ParamMode
from app.parsers.oracle_parser import parse_sources
from app.validation import generic
from tests.test_pipeline_engine import SAMPLE


@pytest.fixture(autouse=True)
def _oracle_is_a_non_production_copy(monkeypatch):
    """migrate.py refuses live runs without this confirmation (P0); these tests are not about it."""
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")


ROOT = Path(__file__).resolve().parents[2]
OBJECTS = parse_sources(SAMPLE)
BY_ID = {o.object_id: o for o in OBJECTS}
COLUMNS = generic.columns_of(OBJECTS)
#: what sample_data reads from the seeded sample (02_seed_data.sql), so section 1 needs no database
SEED_SAMPLE = generic.DataSample({
    "employees.emp_id": tuple(range(101, 112)),
    "employees.dept_id": (10, 20, 30),
    "employees.hire_date": tuple(dt.datetime.fromisoformat(d) for d in (
        "2015-01-12", "2017-08-08", "2018-06-01", "2019-03-15", "2020-10-05", "2021-07-19", "2022-11-30",
        "2023-01-31", "2024-02-29", "2026-03-31", "2026-09-17")),
}, {"employees": {"emp_id": 101, "full_name": "Asha Verma", "email": "asha@pv.test", "dept_id": 10, "manager_id": None,
                  "hire_date": dt.datetime(2015, 1, 12), "base_salary": 240000, "perf_rating": "A", "status": "ACTIVE"}})
GENERATED = generic.generate(OBJECTS, COLUMNS, SEED_SAMPLE)
CASES = generic.all_cases(GENERATED)
ROUTINES = sorted(o.object_id for o in OBJECTS if o.type in generic.ROUTINES)

GET_EMP_GRADE, TOP_EARNERS, NET_PAY = ("function:legacy.get_emp_grade", "function:legacy.top_earners",
                                       "function:legacy.payroll_pkg.net_pay")
CALC_BONUS, APPLY_RAISE, MONTHLY_PAYROLL = ("procedure:legacy.calc_bonus", "procedure:legacy.apply_raise",
                                            "procedure:legacy.monthly_payroll")
CLOSE_MONTH = "procedure:legacy.payroll_pkg.close_month"
ORG_CHART = "view:legacy.org_chart"


# --- 1. generation, no database ------------------------------------------------------------------

def test_every_function_and_procedure_gets_at_least_ten_cases_views_get_theirs_and_nothing_else_any():
    assert sorted(GENERATED) == sorted([*ROUTINES, ORG_CHART])   # no trigger, table or package
    counts = {k: len(v) for k, v in GENERATED.items() if k in ROUTINES}
    assert min(counts.values()) >= 10, counts


def test_generating_twice_gives_identical_cases():
    again = generic.all_cases(generic.generate(parse_sources(SAMPLE), COLUMNS, SEED_SAMPLE))
    assert [c.model_dump() for c in again] == [c.model_dump() for c in CASES]


def test_another_process_with_another_hash_seed_gives_the_same_set():
    code = ("from tests.test_generic_m2 import CASES; from app.validation.generic import case_set_hash; "
            "print(case_set_hash(CASES))")
    out = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT / "backend", capture_output=True, text=True,
                         env={**os.environ, "PYTHONHASHSEED": "12345"}, check=True)
    assert out.stdout.strip().splitlines()[-1] == generic.case_set_hash(CASES)


def test_the_upload_order_does_not_change_the_cases():
    reordered = parse_sources(dict(reversed(list(SAMPLE.items()))))
    assert generic.case_set_hash(generic.all_cases(generic.generate(reordered, COLUMNS, SEED_SAMPLE))) == \
        generic.case_set_hash(CASES)


def test_seeded_pairs_fill_two_parameter_objects_and_only_they_depend_on_the_seed():
    for object_id, cases in GENERATED.items():
        two = len([p for p in BY_ID[object_id].params if p.mode is not ParamMode.OUT]) >= 2
        combos = [c for c in cases if c.generation.category == "combination"]
        assert len(cases) >= generic.DEFAULT_PER_OBJECT or not two, object_id
        assert len(combos) >= generic.MIN_PAIRS if two else not combos, object_id
        assert all(sum(c.inputs[k] != cases[0].inputs[k] for k in c.inputs) == 2 for c in combos)
    other = generic.all_cases(generic.generate(OBJECTS, COLUMNS, SEED_SAMPLE, seed=1))
    singles = {c.test_id for c in CASES if c.generation.category != "combination"}
    assert singles == {c.test_id for c in other if c.generation.category != "combination"}
    assert {c.test_id for c in CASES} != {c.test_id for c in other}


def test_ids_are_unique_stable_and_say_what_the_case_is():
    ids = [c.test_id for c in CASES]
    assert len(ids) == len(set(ids))
    for case in CASES:
        name = BY_ID[case.object_id].name.lower()
        assert case.test_id.startswith(f"m2-{name}-{case.generation.category}-")


def test_every_case_is_a_rule_case_with_its_generation_recorded():
    for case in CASES:
        assert case.origin == "rule" and not case.setup_calls and case.action is None
        assert not case.fixture_rows or case.generation.category == "month_end" or case.object_id == ORG_CHART
        g = case.generation
        assert (g.generator_version, g.seed) == (generic.GENERATOR_VERSION, generic.DEFAULT_SEED)
        assert set(case.inputs) == {p.name for p in BY_ID[case.object_id].params if p.mode is not ParamMode.OUT}


def test_keys_are_found_from_the_code_and_the_tables_columns():
    keys = {oid: generic.key_columns(BY_ID[oid], COLUMNS) for oid in ROUTINES}
    assert keys[CALC_BONUS] == keys[APPLY_RAISE] == keys[GET_EMP_GRADE] == {"p_emp_id": ("employees", "emp_id")}
    assert keys[TOP_EARNERS] == {"p_dept_id": ("employees", "dept_id")}
    assert keys[NET_PAY] == keys[MONTHLY_PAYROLL] == keys[CLOSE_MONTH] == {}   # no column compared to them


def test_a_parameter_compared_to_a_local_variable_or_a_foreign_column_is_not_a_key():
    source = {**SAMPLE, "x.sql": ("CREATE OR REPLACE PROCEDURE x (p_a NUMBER, p_b NUMBER) IS\n  v NUMBER;\nBEGIN\n"
                                  "  IF v = p_a THEN NULL; END IF;\n"
                                  "  SELECT COUNT(*) INTO v FROM departments WHERE emp_id = p_b;\nEND x;\n/\n")}
    obj = {o.object_id: o for o in parse_sources(source)}["procedure:legacy.x"]
    assert generic.key_columns(obj, COLUMNS) == {}   # departments has no emp_id; v is not a column


def test_a_key_is_tried_with_existing_rows_a_missing_one_and_null():
    cases = GENERATED[GET_EMP_GRADE]
    ids = [c.inputs["p_emp_id"] for c in cases]
    assert ids[0] == 101 and 111 in ids and 1111 in ids and None in ids
    assert len([i for i in ids if i is not None and 101 <= i <= 111]) == generic.KEY_SPREAD
    assert {c.generation.category for c in cases} == {"valid", "missing_key", "null"}


def test_every_parameter_is_tried_with_null_and_text_with_the_empty_string():
    for object_id, cases in GENERATED.items():
        for param in [p for p in BY_ID[object_id].params if p.mode is not ParamMode.OUT]:
            assert any(c.inputs[param.name] is None for c in cases), (object_id, param.name)
            if param.oracle_type.upper().startswith("VARCHAR2"):
                assert any(c.inputs[param.name] == "" for c in cases), (object_id, param.name)


def test_fractional_numbers_go_only_to_non_integer_parameters():
    raise_pcts = {c.inputs["p_pct"] for c in GENERATED[APPLY_RAISE]}             # INTEGER: ints, never Decimal
    assert all(v is None or type(v) is int for v in raise_pcts) and 1000000 in raise_pcts
    assert Decimal("2.5") in {c.inputs["p_n"] for c in GENERATED[TOP_EARNERS]}    # NUMBER


def test_limit_values_are_out_of_contract():
    out = [c for c in CASES if not c.generation.in_contract]
    assert any(Decimal("99999999999999999999") in c.inputs.values() for c in out)
    assert any("Y" * 4000 in c.inputs.values() for c in out)
    assert out and all(any(v == "Y" * 4000 or v == Decimal("99999999999999999999") for v in c.inputs.values())
                       for c in out)


def test_the_clock_is_frozen_only_for_objects_that_read_it():
    frozen = {c.object_id for c in CASES if c.frozen_now}
    assert frozen == {MONTHLY_PAYROLL}   # DEFAULT SYSDATE


def test_add_months_puts_the_data_dates_on_the_month_arithmetic():
    """hire 2026-03-31 and ADD_MONTHS(v_month_end, -6): the run in September 2026 (month end 30 Sep)."""
    runs = {c.inputs["p_run_date"] for c in GENERATED[MONTHLY_PAYROLL]}
    assert dt.datetime(2026, 9, 30) in runs and dt.datetime(2024, 8, 31) in runs   # from 108 and 107
    assert generic.date_columns(BY_ID[MONTHLY_PAYROLL], COLUMNS) == [("employees", "hire_date")]
    assert generic.date_columns(BY_ID[CLOSE_MONTH], COLUMNS) == []   # no ADD_MONTHS: nothing sampled


def test_sampling_asks_only_for_what_the_generator_uses():
    assert generic.sample_columns(OBJECTS) == [("employees", "dept_id"), ("employees", "emp_id"),
                                               ("employees", "hire_date")]
    assert generic.templates_for(OBJECTS) == {"employees": (("emp_id",), [
        "emp_id", "full_name", "email", "dept_id", "manager_id", "hire_date", "base_salary", "perf_rating", "status"])}


# --- 1b. fixture rows for month-end arithmetic (step B1) -------------------------------------------

def _fixture_cases(object_id):
    return [c for c in GENERATED[object_id] if c.fixture_rows]


def test_add_months_gets_a_fixture_row_where_a_short_months_last_day_lands():
    """ADD_MONTHS(v_month_end, -6): run on 28 Feb 2026 -> a copy of employee 101 hired 31 Aug 2025."""
    cases = _fixture_cases(MONTHLY_PAYROLL)
    got = [(c.inputs["p_run_date"], c.fixture_rows["employees"][0]["emp_id"],
            c.fixture_rows["employees"][0]["hire_date"]) for c in cases]
    assert got == [(dt.datetime(2026, 2, 28), 2111, dt.datetime(2025, 8, 31)),
                   (dt.datetime(2028, 2, 29), 2112, dt.datetime(2027, 8, 31)),
                   (dt.datetime(2026, 4, 30), 2113, dt.datetime(2025, 10, 31)),
                   (dt.datetime(2026, 9, 30), 2114, dt.datetime(2026, 3, 31))]


def test_a_fixture_row_is_the_template_row_with_a_new_key_and_the_boundary_date():
    template = SEED_SAMPLE.rows["employees"]
    for case in _fixture_cases(MONTHLY_PAYROLL):
        (row,) = case.fixture_rows["employees"]
        assert list(row) == list(template)                       # every column, in DDL order
        assert {k: v for k, v in row.items() if k not in ("emp_id", "hire_date")} == \
            {k: v for k, v in template.items() if k not in ("emp_id", "hire_date")}
        assert row["emp_id"] not in SEED_SAMPLE.of("employees", "emp_id") and row["emp_id"] != 1111
        assert case.generation.category == "month_end" and case.generation.rule == "ADD_MONTHS"
        assert case.generation.in_contract and case.origin == "rule" and case.frozen_now


# --- 1c. views (step B2) and noise columns (step B3) ------------------------------------------------

def test_a_view_is_run_as_it_stands_then_with_one_added_row_per_data_edge():
    cases = GENERATED[ORG_CHART]
    assert cases[0].generation.category == "valid" and not cases[0].fixture_rows and not cases[0].order_by
    template = SEED_SAMPLE.rows["employees"]
    changed = []
    for case in cases[1:]:
        (row,) = case.fixture_rows["employees"]
        assert row["emp_id"] >= 2111 and list(row) == list(template)
        changed.append((case.generation.category,
                        {k: v for k, v in row.items()
                         if k != "emp_id" and v != template[k] or (k != "emp_id" and v is None and template[k] is not None)}))
    assert changed == [
        ("null", {"email": None}), ("null", {"dept_id": None}), ("null", {"perf_rating": None}),   # manager_id: NULL already
        ("boundary", {"full_name": "O'Brien"}), ("boundary", {"email": "O'Brien"}), ("boundary", {"status": "O'Brien"}),
        ("separator", {"full_name": "Fixture > Name"})]      # perf_rating VARCHAR2(1): no quote, it would not fit
    assert [c.generation.rule for c in cases if c.generation.category == "separator"] == ["SYS_CONNECT_BY_PATH"]
    assert all(not c.inputs and not c.frozen_now for c in cases)


def test_a_view_without_a_template_row_is_only_run_as_it_stands():
    bare = generic.generate(OBJECTS, COLUMNS, generic.DataSample(SEED_SAMPLE.values))[ORG_CHART]
    assert [c.generation.category for c in bare] == ["valid"]


def test_a_view_over_its_own_table_samples_that_tables_key_and_template_row():
    source = {**SAMPLE, "v.sql": "CREATE OR REPLACE VIEW dept_names AS SELECT dept_id, dept_name FROM departments;\n"}
    objects = parse_sources(source)
    assert ("departments", "dept_id") in generic.sample_columns(objects)
    assert generic.templates_for(objects)["departments"] == (("dept_id",), ["dept_id", "dept_name"])


def test_a_view_table_with_other_unique_columns_gets_no_added_rows():
    keys = {**generic.table_keys(OBJECTS), "employees": (("emp_id",), {("email",)})}
    cases = generic.view_cases(BY_ID[ORG_CHART], SEED_SAMPLE, seed=1, details=generic.column_details(OBJECTS),
                               table_keys=keys)
    assert [c.generation.category for c in cases] == ["valid"]


def test_noise_columns_come_from_the_code_and_equal_the_golden_tests_hand_list():
    from app.validation.golden_tests import MASKED_COLUMNS

    assert generic.noise_columns(OBJECTS) == MASKED_COLUMNS


def test_noise_columns_from_update_set_and_from_a_default():
    source = {**SAMPLE,
              "t.sql": "CREATE TABLE stamps (id NUMBER PRIMARY KEY, at DATE DEFAULT SYSDATE, n NUMBER);\n",
              "p.sql": ("CREATE OR REPLACE PROCEDURE touch (p_id NUMBER) IS\nBEGIN\n"
                        "  UPDATE stamps SET n = stamp_seq.NEXTVAL, id = p_id WHERE id = p_id;\n"
                        "  INSERT INTO stamps (id, n) VALUES (NVL(p_id, 0), GREATEST(1, 2));\nEND touch;\n/\n")}
    noise = generic.noise_columns(parse_sources(source))
    assert noise["stamps"] == {"at", "n"}   # id: a parameter; NVL(...) and GREATEST(...) are not noise
    nested = {**SAMPLE, "t.sql": "CREATE TABLE logs (id NUMBER PRIMARY KEY, a NUMBER, b NUMBER);\n",
              "p.sql": ("CREATE OR REPLACE PROCEDURE log_it (p_id NUMBER) IS\nBEGIN\n"
                        "  INSERT INTO logs (a, b) VALUES (NVL(p_id, 0), log_seq.NEXTVAL);\nEND log_it;\n/\n")}
    assert generic.noise_columns(parse_sources(nested))["logs"] == {"b"}   # the comma inside NVL(...) is not a column break


def test_fixture_rows_pass_the_7c_safety_checks():
    from app.validation.fixtures import checked_fixtures

    cases = [c for c in CASES if c.fixture_rows]
    assert cases
    for case in cases:
        ((table, columns, values),) = checked_fixtures(case)
        assert table == "employees" and len(columns) == len(values) == 9   # routines and the view


def test_only_objects_with_add_months_and_a_date_parameter_get_fixture_rows():
    routines = {c.object_id for c in CASES if c.fixture_rows and c.object_id in ROUTINES}
    assert routines == {MONTHLY_PAYROLL}   # close_month: no ADD_MONTHS


def test_no_template_row_or_a_composite_key_means_no_fixture_rows():
    bare = generic.DataSample(SEED_SAMPLE.values)
    assert not [c for c in generic.generate(OBJECTS, COLUMNS, bare)[MONTHLY_PAYROLL] if c.fixture_rows]
    obj, keys = BY_ID[MONTHLY_PAYROLL], generic.table_keys(OBJECTS)
    composite = {**keys, "employees": (("emp_id", "dept_id"), set())}
    unique = {**keys, "employees": (("emp_id",), {("email",)})}
    for other in (composite, unique):
        assert generic.date_fixture_cases(obj, COLUMNS, other, SEED_SAMPLE, [-6], {"p_run_date": None}) == []


def test_fixture_cases_have_their_own_ids_even_with_the_same_inputs():
    plain = {c.test_id for c in GENERATED[MONTHLY_PAYROLL] if not c.fixture_rows
             and c.inputs["p_run_date"] == dt.datetime(2026, 9, 30)}
    fixture = {c.test_id for c in _fixture_cases(MONTHLY_PAYROLL) if c.inputs["p_run_date"] == dt.datetime(2026, 9, 30)}
    assert len(plain) == len(fixture) == 1 and plain != fixture
    case = _fixture_cases(MONTHLY_PAYROLL)[0]
    obj = BY_ID[MONTHLY_PAYROLL]
    assert generic._case_id(obj, "month_end", case.inputs, case.fixture_rows) == case.test_id
    assert generic._case_id(obj, "month_end", case.inputs) != case.test_id   # the row is part of the case


def test_sampling_refuses_a_name_that_is_not_a_plain_identifier():
    with pytest.raises(ValueError, match="Unsafe"):
        generic.sample_data(object(), [("employees; DROP TABLE x", "emp_id")])


def test_sampled_numbers_and_dates_are_normalised_like_the_golden_tests():
    assert generic.plain(Decimal("101")) == 101 and isinstance(generic.plain(Decimal("101")), int)
    # the same text either way, so the recording header is the same whichever engine was sampled
    assert str(generic.plain(Decimal("85000.50"))) == str(generic.plain(Decimal("85000.5"))) == "85000.5"
    assert generic.plain(dt.date(2026, 3, 31)) == dt.datetime(2026, 3, 31)


def test_the_recording_header_pins_generator_sources_and_data():
    from app.contracts.models import ExecutionResult
    from app.validation.edge_corpus import results_digest

    results = {c.test_id: ExecutionResult(engine="oracle", test_id=c.test_id) for c in CASES}
    header = generic.expected_header(CASES, seed=generic.DEFAULT_SEED, per_object=generic.DEFAULT_PER_OBJECT,
                                     sources=SAMPLE, data=SEED_SAMPLE)
    header["results_sha256"] = results_digest(results)
    assert generic.stale_reason(header, results, header) is None
    assert generic.decode_sample(header["data_sample"]) == SEED_SAMPLE
    crlf = {k: v.replace("\n", "\r\n") for k, v in SAMPLE.items()}
    assert generic.source_hashes(crlf) == header["sources"]
    for change in ({"seed": 1}, {"generator_version": "x"}, {"per_object": 99},
                   {"data_sample": {**header["data_sample"], "values": {"employees.emp_id": [101]}}},
                   {"data_sample": {**header["data_sample"], "rows": {}}},
                   {"sources": {**header["sources"], "05_procedures.sql": "0" * 64}}):
        key = next(iter(change))
        assert key in generic.stale_reason(header, results, {**header, **change})
    edited = dict(results)
    edited[CASES[0].test_id] = ExecutionResult(engine="oracle", test_id=CASES[0].test_id, return_value="X")
    assert "checksum" in generic.stale_reason(header, edited, header)


# --- 2. real PostgreSQL: the careless conversions are caught (M2-2 against PostgreSQL) -----------

psycopg = pytest.importorskip("psycopg")
from app.validation.postgres_runner import run_postgres  # noqa: E402
from tests.test_edge_cases_7c import _float_net_pay, _month_end_by_day, _no_floor, _same_postgres_result  # noqa: E402
from tests.test_validation_7b import ORG_SQL, WATCH, _careless_payroll  # noqa: E402
from tests.test_validation_7b import sample as _sample_fixture  # noqa: E402
from tests.test_validation_7b import target as _target_fixture  # noqa: E402

sample = _sample_fixture
target = _target_fixture


def _literal(object_id: str):
    """The hand-written literal conversion in samples/postgres (README: the careless tool's output)."""
    name = BY_ID[object_id].name.lower()
    text = "\n".join((ROOT / "samples" / "postgres" / f).read_text() for f in ("04_functions.sql", "05_procedures.sql"))
    starts = [i for i in range(len(text)) if text.startswith("CREATE OR REPLACE ", i)] + [len(text)]
    (code,) = [text[a:b] for a, b in zip(starts, starts[1:], strict=False)
               if text[a:b].split("(")[0].split()[-1].lower() == name]
    return lambda _good: code.rstrip()


#: careless conversion: (how to make it, caught by the generated cases on data alone?)
CARELESS = {
    "top_earners: ROWNUM without FLOOR (7c)": (TOP_EARNERS, _no_floor, True),
    "net_pay: double precision rounding (7c)": (NET_PAY, _float_net_pay, True),
    "monthly_payroll: ADD_MONTHS as an interval (7b)": (MONTHLY_PAYROLL, _careless_payroll, True),
    # needs a hire on 29-31 Aug and a February run: the seed has none, the B1 fixture rows add one
    "monthly_payroll: month end by day >= 30 (7c)": (MONTHLY_PAYROLL, _month_end_by_day, True),
    "calc_bonus: literal ('' vs NULL, no STRICT)": (CALC_BONUS, _literal(CALC_BONUS), True),
    "get_emp_grade: literal (no STRICT)": (GET_EMP_GRADE, _literal(GET_EMP_GRADE), True),
    "top_earners: literal (NULL || text)": (TOP_EARNERS, _literal(TOP_EARNERS), True),
    "apply_raise: literal (integer division, no STRICT)": (APPLY_RAISE, _literal(APPLY_RAISE), True),
    "org_chart: LEVEL off by one (7b)": (ORG_CHART, lambda _good: ORG_SQL.replace("1 AS depth", "0 AS depth"), True),
}


@pytest.fixture(scope="module")
def live(target, sample):
    """The cases generated from the data sampled from the target (seeded like Oracle), and their
    results on the real conversion."""
    data = generic.sample_data(target["runner"].cursor(), generic.sample_columns(OBJECTS),
                               templates=generic.templates_for(OBJECTS))
    target["runner"].rollback()
    generated = generic.generate(OBJECTS, COLUMNS, data)
    cases = generic.all_cases(generated)
    results = {c.test_id: run_postgres(target["runner"], sample[c.object_id], c, WATCH, sample) for c in cases}
    return data, generated, cases, results


def test_db_the_target_data_gives_the_same_cases_as_the_seed_sample(live):
    data, _, cases, _ = live
    assert data == SEED_SAMPLE
    assert generic.case_set_hash(cases) == generic.case_set_hash(CASES)


def test_db_every_generated_case_runs_without_a_harness_error(live):
    from app.validation.errors import is_harness_error

    _, _, _, results = live
    assert not [k for k, r in results.items() if is_harness_error("postgres", r.error)]


@pytest.fixture(scope="module")
def careless(target, sample, live):
    """{control: {test_id: its PostgreSQL result with the careless conversion deployed}}."""
    _, generated, _, _ = live
    found = {}
    for control, (object_id, make, _caught) in CARELESS.items():
        deploy_target, _ = target["converter"]._target_for(sample[object_id])
        good = target["first"][object_id].target_code
        assert make(good) != good
        _drop(target, sample[object_id])   # a literal version may have another signature: no overload
        assert target["deployer"].deploy(make(good), deploy_target).ok
        try:
            found[control] = {c.test_id: run_postgres(target["runner"], sample[object_id], c, WATCH, sample)
                              for c in generated[object_id]}
        finally:
            _drop(target, sample[object_id])
            assert target["deployer"].deploy(good, deploy_target).ok
    return found


def _drop(target, obj) -> None:
    """Drop every routine with the object's name, whatever its signature (as the test admin)."""
    from tests.target_pg import _admin_connect

    schema = (obj.package or "public").lower()
    with _admin_connect(target["name"]) as admin:
        rows = admin.execute("SELECT pg_get_function_identity_arguments(p.oid) FROM pg_proc p JOIN pg_namespace n "
                             "ON n.oid = p.pronamespace WHERE n.nspname = %s AND p.proname = %s",
                             (schema, obj.name.lower())).fetchall()
        for (arguments,) in rows:
            admin.execute(f"DROP ROUTINE {schema}.{obj.name.lower()}({arguments})")


def test_db_every_careless_version_really_ran(careless, live):
    """A careless version that is not called (another signature: 42883 or 42725) proves nothing.
    Out of contract, the literal apply_raise (p_pct integer) can't take 1e20: that is not called, rightly."""
    _, _, cases, _ = live
    in_contract = {c.test_id for c in cases if c.generation.in_contract}
    not_called = {k: r.error.code for results in careless.values() for k, r in results.items()
                  if r.error and r.error.code in ("42883", "42725")}
    assert not_called and set(not_called).isdisjoint(in_contract), not_called


@pytest.mark.parametrize("control", list(CARELESS))
def test_db_careless_conversions_change_a_generated_result(live, careless, control):
    object_id, _make, caught = CARELESS[control]
    _, generated, _, good_results = live
    by_id = {c.test_id: c for c in generated[object_id]}
    changed = sorted(k for k, r in careless[control].items()
                     if not _same_postgres_result(by_id[k], good_results[k], r))
    assert bool(changed) is caught, changed


# --- 3. against Oracle's recording (M2-3 and M2-2), when there is one ----------------------------

CORPUS_PATH = Path(os.getenv("PV_GENERIC_CORPUS", ROOT / "backend" / "app" / "validation" / "generic_corpus.json"))
needs_recording = pytest.mark.skipif(not CORPUS_PATH.exists(), reason="no Oracle recording of the generated cases yet")
#: generated cases where the real conversion is known to differ from Oracle: {test_id: why}. Empty
#: until the first recording is reviewed; every entry needs a reason (and an owner) before merge.
KNOWN_DIFFERENCES: dict[str, tuple[str, str]] = {
    # p_override longer than one character: Oracle ORA-06502 at CALC_BONUS line 15, PostgreSQL 22001 at
    # the same assignment. The same root cause as 7c's gen-cb-text_domain-d9209f20 (D-7c.5, Aarsh's call).
    **{test_id: ("error_map_gap", "candidate equivalence value_error/value_too_long; D-7c.5")
       for test_id in ("m2-calc_bonus-boundary-f69b8a2d", "m2-calc_bonus-boundary-720cb11e",
                       "m2-calc_bonus-boundary-8ff929be", "m2-calc_bonus-combination-f2643ad5")},
    # p_n = 1e20 (beyond BIGINT, out of contract): Oracle's ROWNUM <= p_n returns every row, the
    # conversion's CAST(FLOOR(p_n) AS BIGINT) overflows (22003). New in M2; reported, not fixed here.
    **{test_id: ("translation_defect", "M2 finding: top_earners p_n beyond BIGINT overflows")
       for test_id in ("m2-top_earners-boundary-d441af4c", "m2-top_earners-combination-799c0092")},
    # a name containing the SYS_CONNECT_BY_PATH separator: Oracle ORA-30004, the recorded Gemini view returns
    # rows. The same defect as 7c's gen-oc-hierarchy-cef703cf (DEF-7c-1), found again by the B2 view rule.
    "m2-org_chart-separator-265bcb43": ("translation_defect", "DEF-7c-1: org_chart separator in a name (ORA-30004)"),
}


@pytest.fixture(scope="module")
def recording():
    from app.validation import edge_corpus

    return edge_corpus.load(CORPUS_PATH)


def _judge(case, oracle, postgres):
    from app.validation.comparator import compare
    # B3: the noise columns derived from the code (equal to the golden list on the sample, tested above)
    return compare(case, oracle, postgres, ordered_rows=bool(case.order_by),
                   masked_columns=generic.noise_columns(OBJECTS))


@needs_recording
def test_db_the_recording_matches_the_generator_the_sources_and_the_data(live, recording):
    data, _, cases, _ = live
    expected = generic.expected_header(cases, seed=generic.DEFAULT_SEED, per_object=generic.DEFAULT_PER_OBJECT,
                                       sources=SAMPLE, data=data)
    assert generic.stale_reason(recording.header, recording.results, expected) is None
    assert set(recording.results) == {c.test_id for c in cases}
    assert recording.header["oracle_version"].startswith("23.")


@needs_recording
def test_db_m2_3_the_real_conversion_passes_every_generated_case(live, recording):
    from app.validation import triage

    _, _, cases, results = live
    routing = triage.routing_reasons(BY_ID.values())
    found = {}
    for case in cases:
        outcome = _judge(case, recording.results[case.test_id], results[case.test_id])
        result = triage.classify(case, outcome, object_name=BY_ID[case.object_id].name, routing=routing)
        if result is not None:
            found[case.test_id] = (result.failure_class.value, result.reason)
    assert {k: v[0] for k, v in found.items()} == {k: v[0] for k, v in KNOWN_DIFFERENCES.items()}, found
    out_of_contract = {c.test_id for c in cases if not c.generation.in_contract}
    new_defects = {k for k, v in KNOWN_DIFFERENCES.items() if v[0] == "translation_defect" and "DEF-7c" not in v[1]}
    assert new_defects <= out_of_contract   # anything new and in contract would need a decision first


@needs_recording
@pytest.mark.parametrize("control", [k for k, v in CARELESS.items() if v[2]])
def test_db_m2_2_each_careless_conversion_fails_a_generated_case_against_oracle(live, careless, recording, control):
    from app.validation import triage

    _, generated, _, _ = live
    object_id = CARELESS[control][0]
    by_id = {c.test_id: c for c in generated[object_id]}
    caught = []
    for k, r in careless[control].items():
        result = triage.classify(by_id[k], _judge(by_id[k], recording.results[k], r),
                                 object_name=BY_ID[object_id].name, routing=triage.routing_reasons(BY_ID.values()))
        if k not in KNOWN_DIFFERENCES and result and result.in_contract \
                and result.failure_class.value == "translation_defect":
            caught.append(k)
    assert caught, control   # an in-contract case Oracle disagrees with, classed as a translation defect


# --- 4. migrate.py --with-generated: advisory, after the run ---------------------------------------

def _pg_exists(conn):
    def exists(table, column, value):
        return conn.execute(f"SELECT 1 FROM {table} WHERE {column} = %s", (value,)).fetchone() is not None
    return exists


class _OracleStandIn:
    """Oracle for run_generated: data sampled from the target (seeded like Oracle), answers replayed."""

    opened = 0

    def __init__(self, conn):
        self.conn = conn
        _OracleStandIn.opened += 1

    def cursor(self):
        return self.conn.cursor()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        pass


@needs_recording
def test_db_generated_tests_in_a_run_report_exactly_the_known_differences(target, recording):
    from app.contracts import ObjectStatus
    from app.validation.generic_run import run_generated

    runner = target["runner"]
    statuses = {o.object_id: ObjectStatus.PASSED for o in OBJECTS}
    statuses[CALC_BONUS] = ObjectStatus.NEEDS_HUMAN            # not run: its conversion did not stand up
    _OracleStandIn.opened = 0
    report = run_generated(OBJECTS, statuses, oracle_connect=lambda: _OracleStandIn(runner), postgres_runner=runner,
                           run_oracle=lambda conn, obj, case, tables, objs: recording.results[case.test_id],
                           exists=_pg_exists(runner))
    assert report.not_judged == {} and report.coverage_gaps == {}
    expected = {k: v[0] for k, v in KNOWN_DIFFERENCES.items() if not k.startswith("m2-calc_bonus")}
    assert {d.test_id: d.failure_class for d in report.differences} == expected
    assert report.skipped == {CALC_BONUS: "not run: needs_human"}
    assert report.cases == len([c for c in recording.results if not c.startswith("m2-calc_bonus")])
    errors = sum(1 for k, r in recording.results.items() if r.error and not k.startswith("m2-calc_bonus"))
    assert _OracleStandIn.opened == 1 + errors                  # a fresh Oracle session after each error
    assert report.as_json()["advisory"] is True


def test_with_generated_runs_after_the_run_and_never_changes_the_exit_code(monkeypatch, tmp_path, capsys):
    from tests.test_migrate_cli import SAMPLE as FILES
    from tests.test_migrate_cli import SECRETS, _load, folder

    from app.contracts import MigrationRun
    from app.orchestration.pipeline import PipelineEngine
    from tests.contract_fakes import FakeSchemaMigrator
    from tests.test_pipeline_engine import FakeStages, one_test

    def module():
        m = _load()
        monkeypatch.setattr(m, "PipelineEngine", lambda *a, **k: PipelineEngine(
            FakeStages(), oracle_answers="recorded", tests_for=one_test, redis_check=lambda url: None,
            gemini_configured=lambda: True))
        monkeypatch.setattr(m, "schema_migrator", lambda *_: FakeSchemaMigrator())
        return m

    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    src = folder(tmp_path, *FILES)
    plain = module().main([str(src), "-o", str(tmp_path / "a")])
    capsys.readouterr()

    seen = []
    m = module()
    monkeypatch.setattr(m, "run_generated_tests", lambda sources, run, env, out: seen.append(
        (len(sources), isinstance(run, MigrationRun), out)) or out / "generated_tests.json")
    assert m.main([str(src), "-o", str(tmp_path / "b"), "--with-generated"]) == plain
    assert seen == [(len(FILES), True, tmp_path / "b")]
    assert f"Wrote {tmp_path / 'b' / 'generated_tests.json'}" in capsys.readouterr().out

    m = module()

    def boom(*_args):
        raise RuntimeError(f"cannot reach {SECRETS['TARGET_RUNNER_URL']}")
    monkeypatch.setattr(m, "run_generated_tests", boom)
    assert m.main([str(src), "-o", str(tmp_path / "c"), "--with-generated"]) == plain
    out = capsys.readouterr().out
    assert "Generated tests not run (RuntimeError); the run above is unaffected." in out
    assert not [s for s in SECRETS.values() if s in out]
