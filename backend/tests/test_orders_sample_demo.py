"""The Orders & Inventory sample (samples/oracle_orders) through the demo engine, object by object.

What runs is the demo worker's own code, unchanged: ``demo_engine.run_demo_migration`` (the parser,
readiness, the prepared-target check, the rules converter with Gemini off, the restricted deployer,
the repair loop, PostgreSQL validation as pv_runner, judged by ``answer_key.judge``) on a throwaway
database on the test server. Two inputs are lent to it for the length of one run, and given back:

* the target's tables and rows: samples/oracle_orders/postgres_target/ instead of the payroll
  sample's (``demo_engine.SAMPLE_TARGET``), because schema migration (M3) does not create them yet;
* the golden tests and Oracle's answers: tests/orders_sample_answers.py, added next to the payroll
  sample's entries in golden_tests.py. Those answers are HAND-WRITTEN from Oracle semantics, not
  recorded on Oracle.

The sample itself is not_run today (ORD-F1: a column's DEFAULT SYSDATE). What the other tests run is a
labelled variant of it (MOVED_ON_VARIANT, and VARIANT on top of that), made in memory.

What these tests prove: that the sample is not_run, how PixelVyne routes, stops, blocks, converts and
judges each of the 19 objects of the variants today, and that no object of this sample is reported passed without its golden tests
passing. What they do not prove: that Oracle returns these answers (no live Oracle ran), or that any
converted object behaves like the Oracle original beyond the cases listed. The sample's README.md says which
object ends how and why; EXPECTED_OUTCOMES below holds the same table, so any change of outcome (a
new pass above all) fails here and has to be explained there.

Findings the sample exposes are not fixed here. Each has an id (ORD-F1 ...) in README.md; where a
test shows one, it is a strict xfail, so a fix turns it into a failure that asks for the xfail to go.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from pathlib import Path

import pytest

from app.contracts import (
    MigrationRun,
    ObjectStatus,
    RunStatus,
    SchemaObjectStatus,
    SourceFile,
    TestStatus,
)
from tests import orders_sample_answers as answers

psycopg = pytest.importorskip("psycopg")

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "samples" / "oracle_orders"
TARGET = SAMPLE / "postgres_target"
ADMIN_URL = os.getenv("PV_TEST_ADMIN_URL", "postgresql://sandbox:sandbox@localhost:5433/postgres")

pytestmark = pytest.mark.skipif(not SAMPLE.is_dir(), reason="samples/ not in this checkout")

A = answers
NEEDS_GEMINI = "Needs the Gemini fallback."
#: The names of the throwaway databases this module's runs created (test_db_no_database_is_left_behind).
CREATED: list[str] = []


def changed(text: str, *replacements: tuple[str, str]) -> str:
    """``text`` with each (old, new) replaced. Every replacement must really change it: a wrong version that is
    silently the right one would prove nothing."""
    for old, new in replacements:
        assert old in text, f"nothing to replace: {old!r}"
        after = text.replace(old, new)
        assert after != text, f"the replacement changes nothing: {old!r}"
        text = after
    return text


#: What ends the original sample's run today (ORD-F1): the moved_on column's DEFAULT SYSDATE.
SYSDATE_PROBLEM = ("moved_on: the default SYSDATE is not a literal, so the prepared-target check cannot compare it "
                   "(M3 creates such defaults)")

#: Every object's outcome in the "moved_on" variant today, and a phrase its reason must contain (README.md,
#: "Outcome of every object"). The original sample's outcome is not_run: ORIGINAL_OUTCOMES.
EXPECTED_OUTCOMES: dict[str, tuple[ObjectStatus, str]] = {
    **{t: (ObjectStatus.PASSED, "prepared before the run, not migrated by it") for t in A.TABLE_IDS},
    A.SEQUENCE: (ObjectStatus.PASSED, "prepared before the run, not migrated by it"),
    A.PRICE_TRIGGER: (ObjectStatus.PASSED, "All tests pass on attempt 1."),
    A.PRODUCT_LABEL: (ObjectStatus.NEEDS_HUMAN, "LENGTH of CHAR(10) value v_sku"),
    A.ORDER_STATUS_LABEL: (ObjectStatus.NEEDS_HUMAN, "Oracle-only function. " + NEEDS_GEMINI),
    A.ORDERS_FOR_CUSTOMER: (ObjectStatus.NEEDS_HUMAN, "explicit or REF cursor. " + NEEDS_GEMINI),
    A.SYNC_INVENTORY_COUNT: (ObjectStatus.NEEDS_HUMAN, "CHAR(3) value warehouse_code compared with a VARCHAR2 value"),
    A.RESERVE_ORDER: (ObjectStatus.NEEDS_HUMAN,
                      "explicit or REF cursor; collections / bulk operations; RAISE_APPLICATION_ERROR. " + NEEDS_GEMINI),
    A.CATEGORY_TREE: (ObjectStatus.NEEDS_HUMAN, "hierarchical query (CONNECT BY)"),
    A.LINE_AMOUNTS: (ObjectStatus.NEEDS_HUMAN, "Oracle-only function. " + NEEDS_GEMINI),
    A.ORDER_TOTALS: (ObjectStatus.NOT_CONVERTED, f"depends on {A.LINE_AMOUNTS} (needs_human)"),
    A.CUSTOMER_SALES: (ObjectStatus.NOT_CONVERTED, f"depends on {A.LINE_AMOUNTS} (needs_human)"),
}

#: The original sample, as committed on 9 Dec (ebb6abf): one table cannot be compared, so nothing
#: is converted. The other tables and the sequence pass the schema check only.
STOPPED_TABLE = A.TABLE_IDS[A.TABLES.index("stock_movements")]
ORIGINAL_OUTCOMES: dict[str, ObjectStatus] = {
    k: ObjectStatus.NEEDS_HUMAN if k == STOPPED_TABLE
    else ObjectStatus.PASSED if k in A.TABLE_IDS or k == A.SEQUENCE else ObjectStatus.NOT_CONVERTED
    for k in EXPECTED_OUTCOMES}

#: The "moved_on" variant (README.md, "Two variants"): NOT the sample. The column loses its DEFAULT SYSDATE and
#: becomes NOT NULL, and reserve_order inserts SYSDATE itself, so the run gets past the prepared-target check
#: (ORD-F1). Everything below that says what an object ends as runs this variant.
MOVED_ON_VARIANT = (
    ("01_schema.sql", "  moved_on        DATE          DEFAULT SYSDATE\n", "  moved_on        DATE          NOT NULL\n"),
    ("04_procedures.sql", "qty_delta, reason, order_id)\n", "qty_delta, reason, order_id, moved_on)\n"),
    ("04_procedures.sql", "'RESERVE', p_order_id);", "'RESERVE', p_order_id, SYSDATE);"),
)
#: ... and the same edit of the hand-written target.
MOVED_ON_TARGET = ("  moved_on        timestamp(0) DEFAULT date_trunc('second', LOCALTIMESTAMP)\n",
                   "  moved_on        timestamp(0) NOT NULL\n")

#: The "NVL2" variant (README.md, "Two variants"): the moved_on variant, with NVL2 written as CASE by hand and
#: sync_inventory_count's parameter declared CHAR, so the stacked views and the MERGE are reached. Labelled a
#: variant: it is not the sample, and its passes say nothing about NVL2.
VARIANT = (
    *MOVED_ON_VARIANT,
    ("06_views.sql", "NVL2(l.discount_pct, 'Y', 'N')", "CASE WHEN l.discount_pct IS NOT NULL THEN 'Y' ELSE 'N' END"),
    ("06_views.sql", "NVL2(l.discount_pct, l.discount_pct / 100, 0)",
     "CASE WHEN l.discount_pct IS NOT NULL THEN l.discount_pct / 100 ELSE 0 END"),
    ("04_procedures.sql", "sync_inventory_count (p_warehouse IN VARCHAR2)", "sync_inventory_count (p_warehouse IN CHAR)"),
)


def sources(substitutions=()) -> list[SourceFile]:
    """The sample's files as committed, or a variant of them; every substitution must find its file and change it."""
    files = []
    assert {name for name, _, _ in substitutions} <= {p.name for p in SAMPLE.glob("*.sql")}
    for path in sorted(SAMPLE.glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        for name, old, new in substitutions:
            if name == path.name:
                text = changed(text, (old, new))
        files.append(SourceFile.of(path.name, text))
    return files


def _server_or_skip():
    from app.orchestration.demo_engine import with_database

    try:
        return psycopg.connect(with_database(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")


@contextlib.contextmanager
def tracked_targets():
    """Record the name of every throwaway database demo_engine.sample_target creates meanwhile."""
    from app.orchestration import demo_engine

    original = demo_engine.sample_target

    @contextlib.contextmanager
    def recording(admin_url):
        with original(admin_url) as env:
            CREATED.append(env.database_name)
            yield env

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(demo_engine, "sample_target", recording)
        yield


@contextlib.contextmanager
def orders_answer_key(target: Path = TARGET):
    """Lend the demo engine this sample's target files, golden tests and hand-written answers; give
    everything back afterwards (the payroll sample's entries are never replaced: ids must not clash)."""
    from app.orchestration import demo_engine
    from app.validation import actions, golden_tests

    try:
        with pytest.MonkeyPatch.context() as patch, tracked_targets():
            for book, ours in ((golden_tests.GOLDEN_TESTS, A.GOLDEN_TESTS),
                               (golden_tests.ORACLE_EXPECTED, A.ORACLE_EXPECTED),
                               (golden_tests.MASKED_COLUMNS, A.MASKED_COLUMNS)):
                assert not set(book) & set(ours), "the orders sample would replace payroll entries"
                for key, value in ours.items():
                    patch.setitem(book, key, value)
            patch.setattr(demo_engine, "SAMPLE_TARGET", target)
            actions.trusted_actions.cache_clear()      # the trigger tests' INSERTs become trusted
            yield
    finally:
        actions.trusted_actions.cache_clear()          # and stop being trusted


def demo_run(substitutions=(), *, run_id: str, lend: bool = True, target: Path = TARGET) -> MigrationRun:
    """One run of the demo worker's engine on the sample (or a variant of it)."""
    from app.orchestration.demo_engine import run_demo_migration

    _server_or_skip().close()
    with orders_answer_key(target) if lend else tracked_targets():
        return run_demo_migration(sources(substitutions), admin_url=ADMIN_URL, pv_env="development", run_id=run_id)


def write_target(folder: Path, *replacements: tuple[str, str]) -> Path:
    """The hand-written target in ``folder``, its schema edited."""
    schema = (TARGET / "01_schema.sql").read_text(encoding="utf-8")
    (folder / "01_schema.sql").write_text(changed(schema, *replacements), encoding="utf-8")
    shutil.copy(TARGET / "02_seed_data.sql", folder / "02_seed_data.sql")
    return folder


@pytest.fixture(scope="module")
def original_run() -> MigrationRun:
    """The sample exactly as committed, on the target that matches it."""
    return demo_run(run_id="pv-orders-original")


@pytest.fixture(scope="module")
def moved_on_target(tmp_path_factory) -> Path:
    return write_target(tmp_path_factory.mktemp("orders-target"), MOVED_ON_TARGET)


@pytest.fixture(scope="module")
def run(moved_on_target) -> MigrationRun:
    """The moved_on variant."""
    return demo_run(MOVED_ON_VARIANT, run_id="pv-orders-moved-on", target=moved_on_target)


@pytest.fixture(scope="module")
def variant_run(moved_on_target) -> MigrationRun:
    """The NVL2 variant."""
    return demo_run(VARIANT, run_id="pv-orders-variant", target=moved_on_target)


def _tests(run: MigrationRun, object_id: str) -> list:
    repair = run.outcome(object_id).repair
    return repair.final_validation.tests if repair and repair.final_validation else []


# ------------------------------------------------------------------ without a database

def test_the_answer_key_is_hand_written_complete_and_apart_from_the_payroll_samples():
    from app.validation import golden_tests

    assert "HAND-WRITTEN, NOT RECORDED" in (A.__doc__ or "")
    case_ids = [c.test_id for cases in A.GOLDEN_TESTS.values() for c in cases]
    assert len(case_ids) == len(set(case_ids)) == 29
    assert set(case_ids) == set(A.ORACLE_EXPECTED)                       # every case has an answer
    assert all(c.origin == "golden" for cases in A.GOLDEN_TESTS.values() for c in cases)
    assert not set(case_ids) & set(golden_tests.ORACLE_EXPECTED)         # no payroll id reused (oc-01)
    assert not set(A.GOLDEN_TESTS) & set(golden_tests.GOLDEN_TESTS)
    payroll = dict(golden_tests.ORACLE_EXPECTED)
    with orders_answer_key():
        assert set(case_ids) <= set(golden_tests.ORACLE_EXPECTED)
    assert golden_tests.ORACLE_EXPECTED == payroll and not set(A.GOLDEN_TESTS) & set(golden_tests.GOLDEN_TESTS)
    from app.validation.actions import trusted_actions

    assert not any("order_lines" in a for a in trusted_actions())        # trusted only while lent


def _inserts(path: Path) -> list[str]:
    """The INSERT statements of a seed file, comments and spacing removed."""
    lines = [re.sub(r"--.*$", "", line).strip() for line in path.read_text(encoding="utf-8").splitlines()]
    return [re.sub(r"\s+", " ", line) for line in lines if line.upper().startswith("INSERT")]


def test_the_postgresql_seed_holds_the_same_rows_as_the_oracle_seed():
    """postgres_target/02_seed_data.sql stands in for data copied out of Oracle: the same INSERTs in the
    same order, except order 5003's promo code, which Oracle stored as NULL for the seed's ''."""
    oracle, target = _inserts(SAMPLE / "02_seed_data.sql"), _inserts(TARGET / "02_seed_data.sql")
    assert len(oracle) == len(target) == 48
    differ = [(o, p) for o, p in zip(oracle, target, strict=True) if o != p]
    assert differ == [("INSERT INTO orders VALUES (5003, 302, DATE '2026-10-07', 'NEW', 'DEL', '');",
                       "INSERT INTO orders VALUES (5003, 302, DATE '2026-10-07', 'NEW', 'DEL', NULL);")]


@pytest.mark.parametrize("substitutions", [(), MOVED_ON_VARIANT], ids=["original", "moved_on variant"])
def test_the_routes_before_any_database_is_touched(substitutions):
    from app.contracts import Route
    from app.orchestration.oracle_dialect import ORACLE
    from app.orchestration.pipeline import analyse

    analysis = analyse(sources(substitutions), ORACLE)
    assert len(analysis.objects) == 19 and all(e.can_proceed for e in analysis.readiness.objects)
    routes = {k: v for k, v in analysis.routes.items() if not k.startswith(("table:", "sequence:"))}
    assert routes == {
        A.PRODUCT_LABEL: Route.REVIEW, A.SYNC_INVENTORY_COUNT: Route.REVIEW,
        A.ORDER_STATUS_LABEL: Route.GEMINI, A.ORDERS_FOR_CUSTOMER: Route.GEMINI, A.RESERVE_ORDER: Route.GEMINI,
        A.CATEGORY_TREE: Route.GEMINI, A.LINE_AMOUNTS: Route.GEMINI,
        A.PRICE_TRIGGER: Route.RULES, A.ORDER_TOTALS: Route.RULES, A.CUSTOMER_SALES: Route.RULES}


def test_the_original_keeps_its_default_and_the_variant_changes_only_that():
    """The sample is the 9 Dec one: moved_on has DEFAULT SYSDATE and reserve_order leaves it to the default. The
    variant differs from it in those lines only."""
    original, variant = ({f.name: f.text.splitlines() for f in sources(s)} for s in ((), MOVED_ON_VARIANT))
    differ = {name: [(a.split(), b.split()) for a, b in zip(original[name], variant[name], strict=True) if a != b]
              for name in original}
    assert differ.pop("01_schema.sql") == [(["moved_on", "DATE", "DEFAULT", "SYSDATE"], ["moved_on", "DATE", "NOT", "NULL"])]
    insert, values = differ.pop("04_procedures.sql")
    assert "moved_on)" in insert[1] and "moved_on)" not in insert[0]
    assert values[1][-2:] == ["p_order_id,", "SYSDATE);"] and values[0][-1] == "p_order_id);"
    assert not any(differ.values())


def test_a_replacement_that_changes_nothing_is_an_error():
    assert changed("a b a", ("a", "c")) == "c b c"
    for replacements in ([("x", "y")], [("a", "a")], [("a", "b"), ("a", "c")]):
        with pytest.raises(AssertionError):
            changed("a", *replacements)
    with pytest.raises(AssertionError):
        sources((("99_no_such_file.sql", "a", "b"),))


# ------------------------------------------------------------------ the original sample: not_run (ORD-F1)

def test_db_ord_f1_the_original_sample_is_not_run(original_run):
    """ORD-F1: one table's DEFAULT SYSDATE cannot be compared by the prepared-target check, although the target has
    the matching default, so the whole run is not_run and no object is converted (by design today)."""
    assert original_run.status is RunStatus.NOT_RUN
    assert original_run.problems == [f"{STOPPED_TABLE} is mismatch: {SYSDATE_PROBLEM}"]
    assert {o.object_id: o.status for o in original_run.objects} == ORIGINAL_OUTCOMES
    for object_id, status in ORIGINAL_OUTCOMES.items():
        if status is ObjectStatus.PASSED:
            assert "prepared before the run, not migrated by it" in original_run.outcome(object_id).reason
    assert original_run.metrics.deployed == original_run.metrics.validated == 0


# ------------------------------------------------------------------ the moved_on variant through the demo engine

def test_db_the_run_completes_with_hand_written_answers_and_gemini_off(run):
    assert run.status is RunStatus.COMPLETED and run.problems == []
    assert run.oracle_answers == "recorded"                     # the contract's word for "not live Oracle"
    assert run.metrics.gemini_requests == 0 and run.metrics.source_objects == run.metrics.reported_objects == 19


def test_db_every_object_ends_as_the_readme_says(run):
    got = {o.object_id: o.status for o in run.objects}
    assert got == {k: status for k, (status, _) in EXPECTED_OUTCOMES.items()}
    for object_id, (_, phrase) in EXPECTED_OUTCOMES.items():
        assert phrase in run.outcome(object_id).reason, (object_id, run.outcome(object_id).reason)


def test_db_nothing_of_this_sample_passes_without_all_its_golden_tests(run):
    """The false-pass guard: a converted object reported passed must have run every golden test of
    EXPECTED.md, and every one must have passed."""
    for o in run.objects:
        if o.status is ObjectStatus.PASSED and o.object_id in A.GOLDEN_TESTS:
            tests = _tests(run, o.object_id)
            assert [t.test_id for t in tests] == [c.test_id for c in A.GOLDEN_TESTS[o.object_id]], o.object_id
            assert all(t.status is TestStatus.PASSED for t in tests), o.object_id
    assert {o.object_id for o in run.objects if o.status is ObjectStatus.PASSED} - set(A.GOLDEN_TESTS) == \
        {*A.TABLE_IDS, A.SEQUENCE}                                       # the rest passed only a schema check


def test_db_the_trigger_passes_on_its_four_cases_with_strict(run):
    tests = {t.test_id: t for t in _tests(run, A.PRICE_TRIGGER)}
    assert set(tests) == {"tp-01", "tp-02", "tp-03", "tp-04"}
    assert tests["tp-03"].target.error.code == "P0002"         # no-data-found from the trigger, not the FK's 23503
    code = run.outcome(A.PRICE_TRIGGER).repair.final_conversion.target_code
    assert "INTO STRICT new.unit_price" in code and "WHEN (NEW.unit_price IS NULL)" in code
    assert run.outcome(A.PRICE_TRIGGER).repair.final_conversion.tool == "sqlglot"


def test_db_the_traps_stop_objects_before_any_code_is_deployed(run):
    for object_id, (status, _) in EXPECTED_OUTCOMES.items():
        if status is ObjectStatus.NEEDS_HUMAN:
            repair = run.outcome(object_id).repair
            assert repair is not None and len(repair.attempts) == 1 and not repair.attempts[0].compiled_ok, object_id
            assert _tests(run, object_id) == [], object_id      # stopped: no test ran, nothing claimed
    assert run.metrics.deployed == 1 and run.metrics.validated == 1   # the trigger only


def test_db_the_stacked_views_wait_for_the_view_they_read(run):
    assert run.outcome(A.ORDER_TOTALS).blocked_by == [A.LINE_AMOUNTS]
    assert run.outcome(A.CUSTOMER_SALES).blocked_by == [A.LINE_AMOUNTS]
    assert f"through {A.ORDER_TOTALS}" in run.outcome(A.CUSTOMER_SALES).reason
    assert run.outcome(A.ORDER_TOTALS).repair is None and run.outcome(A.CUSTOMER_SALES).repair is None


def test_db_tables_and_sequence_are_checked_against_the_oracle_ddl_not_migrated(run):
    by_id = {o.object_id: o for o in run.schema_result.objects}
    assert set(by_id) == {*A.TABLE_IDS, A.SEQUENCE}
    assert all(o.status is SchemaObjectStatus.PRESENT for o in by_id.values())
    assert [c.name for c in by_id[A.TABLE_IDS[A.TABLES.index("products")]].definition.columns] == [
        "product_id", "sku", "category_id", "product_name", "unit_price", "status"]
    assert run.metrics.schema_parity == "not_checked"


def test_db_every_stopped_object_gets_a_ticket_and_the_report_renders(run):
    from app.reporting.run_report import render_run_report

    stopped = sorted(k for k, (s, _) in EXPECTED_OUTCOMES.items() if s is ObjectStatus.NEEDS_HUMAN)
    assert sorted(t.object_id for t in run.tickets) == stopped
    page = render_run_report(run)
    assert page.count("<footer>") == 1 and page.count(">needs human</span>") == len(stopped)
    assert page.count(">blocked</span>") == 2


# ------------------------------------------------------------------ the NVL2 variant: the views and the MERGE reached

def test_db_variant_the_stacked_views_pass_on_every_row_through_the_rules(variant_run):
    for object_id in (A.LINE_AMOUNTS, A.ORDER_TOTALS, A.CUSTOMER_SALES):
        outcome = variant_run.outcome(object_id)
        assert outcome.status is ObjectStatus.PASSED, (object_id, outcome.reason)
        tests = _tests(variant_run, object_id)
        assert [t.test_id for t in tests] == [c.test_id for c in A.GOLDEN_TESTS[object_id]]
        assert all(t.status is TestStatus.PASSED for t in tests)
        assert len(tests[0].target.rows) == len(A.ORACLE_EXPECTED[tests[0].test_id]["rows"])
    sales = variant_run.outcome(A.CUSTOMER_SALES).repair.final_conversion.target_code
    assert "WHEN c.tier IS NULL THEN 'Unassigned'" in sales           # DECODE's NULL branch, not CASE c.tier WHEN NULL
    rows = {r["customer_id"]: r for r in _tests(variant_run, A.CUSTOMER_SALES)[0].target.rows}
    assert rows[303]["tier_label"] == "Unassigned" and rows[304]["order_count"] == 0


def test_db_variant_the_merge_is_stopped_not_converted(variant_run):
    outcome = variant_run.outcome(A.SYNC_INVENTORY_COUNT)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and "No deterministic rule for: MERGE" in outcome.reason
    others = {k: v for k, v in EXPECTED_OUTCOMES.items()
              if k not in (A.LINE_AMOUNTS, A.ORDER_TOTALS, A.CUSTOMER_SALES, A.SYNC_INVENTORY_COUNT)}
    assert {k: variant_run.outcome(k).status for k in others} == {k: s for k, (s, _) in others.items()}


# ------------------------------------------------------------------ what else stops the whole run

def test_db_the_demo_as_it_ships_refuses_this_sample_on_the_payroll_target():
    """Uploaded to the demo unchanged (the payroll sample's target, no answers lent), the run is not_run:
    none of the eight tables or the sequence is there. Nothing is converted, nothing passes."""
    run = demo_run(run_id="pv-orders-unlent", lend=False)
    assert run.status is RunStatus.NOT_RUN
    assert any(p.startswith("missing table(s) in public: customers, inventory") for p in run.problems)
    assert not any(o.status is ObjectStatus.PASSED for o in run.objects)
    assert "scripts/seed_target.py" in run.problems[0]   # ORD-F6: the hint names the payroll sample's script


@pytest.mark.parametrize("old, new, reason", [
    ("CONSTRAINT order_lines_pk PRIMARY KEY (order_id, line_no)", "CONSTRAINT order_lines_pk PRIMARY KEY (line_no, order_id)",
     "primary key is (line_no, order_id), but the Oracle DDL has (order_id, line_no)"),
    ("INCREMENT BY -1", "INCREMENT BY 1", "INCREMENT BY is 1, but the Oracle DDL gives -1"),
    ("MAXVALUE 900000", "MAXVALUE 9000000", "MAXVALUE is 9000000, but the Oracle DDL gives 900000"),
    ("sku            char(10)", "sku            varchar(10)", "sku is character varying(10), but CHAR(10) converts to char(10)"),
    ("DEFAULT 'A' NOT NULL", "NOT NULL", "status has default none, but the Oracle DDL has 'A'"),
], ids=["composite-key-order", "ascending-sequence", "sequence-maxvalue", "char-as-varchar", "lost-default"])
def test_db_a_target_that_drifts_from_the_oracle_ddl_is_refused(tmp_path, old, new, reason):
    """On the moved_on variant, whose undrifted target is accepted, so the drift is the only reason."""
    from app.migration.prepared_target import PreparedTargetSchema
    from app.orchestration import demo_engine
    from app.orchestration.oracle_dialect import ORACLE
    from app.orchestration.pipeline import analyse

    _server_or_skip().close()
    write_target(tmp_path, MOVED_ON_TARGET, (old, new))
    files = sources(MOVED_ON_VARIANT)
    objects = analyse(files, ORACLE).objects
    with orders_answer_key(tmp_path), demo_engine.sample_target(ADMIN_URL) as env:
        result = PreparedTargetSchema().migrate(
            files, env, expected_tables=[o.object_id for o in objects if o.type.value == "table"],
            expected_sequences=[o.object_id for o in objects if o.type.value == "sequence"])
    assert not result.ok
    assert [o.reason for o in result.objects if not o.ready] == [reason]


# ------------------------------------------------------------------ the answer key itself, on PostgreSQL

#: Hand-written PostgreSQL versions, test-only: CORRECT ones must pass every case of the answer key (so
#: its hand-written values are consistent with a faithful translation), LITERAL ones carry the traps of
#: EXPECTED.md and must fail exactly the cases it names. Neither is PixelVyne's output.
CORRECT = {
    A.PRODUCT_LABEL: """
CREATE FUNCTION product_label(p_product_id numeric) RETURNS varchar LANGUAGE plpgsql AS $$
DECLARE v_sku text; v_name products.product_name%TYPE;
BEGIN
  SELECT rpad(sku, 10), product_name INTO STRICT v_sku, v_name FROM products WHERE product_id = p_product_id;
  RETURN v_sku || '|' || v_name || '|' || length(v_sku);
EXCEPTION WHEN no_data_found THEN RETURN NULL;
END $$""",
    A.ORDER_STATUS_LABEL: """
CREATE FUNCTION order_status_label(p_order_id numeric) RETURNS varchar LANGUAGE plpgsql AS $$
DECLARE v_label varchar(60); v_promo orders.promo_code%TYPE;
BEGIN
  SELECT CASE WHEN status IS NULL THEN 'Draft' WHEN status = 'NEW' THEN 'Awaiting stock'
              WHEN status = 'RESERVED' THEN 'Reserved' WHEN status = 'SHIPPED' THEN 'Shipped' ELSE 'Unknown' END,
         promo_code
    INTO STRICT v_label, v_promo FROM orders WHERE order_id = p_order_id;
  RETURN v_label || CASE WHEN v_promo IS NOT NULL THEN ' (promo ' || v_promo || ')' ELSE '' END;
EXCEPTION WHEN no_data_found THEN RETURN NULL;
END $$""",
    A.SYNC_INVENTORY_COUNT: """
CREATE PROCEDURE sync_inventory_count(p_warehouse varchar) LANGUAGE plpgsql AS $$
BEGIN
  MERGE INTO inventory i
  USING (SELECT warehouse_code, product_id, counted_qty, counted_on FROM inventory_counts
          WHERE warehouse_code = p_warehouse) c
     ON i.warehouse_code = c.warehouse_code AND i.product_id = c.product_id
  WHEN MATCHED AND c.counted_qty = 0 THEN DELETE
  WHEN MATCHED THEN UPDATE SET qty_on_hand = c.counted_qty, last_counted = c.counted_on
  WHEN NOT MATCHED AND c.counted_qty > 0 THEN
    INSERT (warehouse_code, product_id, qty_on_hand, reorder_level, last_counted)
    VALUES (c.warehouse_code, c.product_id, c.counted_qty, 0, c.counted_on);
END $$""",
    A.RESERVE_ORDER: """
CREATE PROCEDURE reserve_order(p_order_id numeric, OUT p_lines numeric) LANGUAGE plpgsql AS $$
DECLARE v_warehouse orders.ship_warehouse%TYPE; v_status orders.status%TYPE; v_have numeric; r record;
BEGIN
  SELECT ship_warehouse, status INTO STRICT v_warehouse, v_status FROM orders WHERE order_id = p_order_id FOR UPDATE;
  IF v_status IS NULL OR v_status <> 'NEW' THEN
    RAISE EXCEPTION 'Order % is not NEW', p_order_id;
  END IF;
  FOR r IN SELECT product_id, qty FROM order_lines WHERE order_id = p_order_id ORDER BY line_no LOOP
    SELECT qty_on_hand INTO v_have FROM inventory
     WHERE warehouse_code = v_warehouse AND product_id = r.product_id FOR UPDATE;
    IF NOT FOUND THEN v_have := 0; END IF;
    IF v_have < r.qty THEN RAISE EXCEPTION 'Not enough stock for product %', r.product_id; END IF;
  END LOOP;
  p_lines := 0;
  FOR r IN SELECT product_id, qty FROM order_lines WHERE order_id = p_order_id ORDER BY line_no LOOP
    UPDATE inventory SET qty_on_hand = qty_on_hand - r.qty
     WHERE warehouse_code = v_warehouse AND product_id = r.product_id;
    INSERT INTO stock_movements (movement_id, warehouse_code, product_id, qty_delta, reason, order_id)
    VALUES (nextval('movement_seq'), v_warehouse, r.product_id, -r.qty, 'RESERVE', p_order_id);
    p_lines := p_lines + 1;
  END LOOP;
  UPDATE orders SET status = 'RESERVED' WHERE order_id = p_order_id;
END $$""",
    A.CATEGORY_TREE: """
CREATE VIEW category_tree AS
WITH RECURSIVE t AS (
  SELECT category_id, parent_id, category_name, 1 AS depth, ('/' || category_name)::text AS category_path,
         category_name AS root_name, ARRAY[category_name::text] AS sort_key
    FROM product_categories WHERE parent_id IS NULL
  UNION ALL
  SELECT c.category_id, c.parent_id, c.category_name, t.depth + 1, t.category_path || '/' || c.category_name,
         t.root_name, t.sort_key || c.category_name::text
    FROM product_categories c JOIN t ON c.parent_id = t.category_id)
SELECT category_id, parent_id, category_name, depth, category_path, root_name,
       CASE WHEN EXISTS (SELECT 1 FROM product_categories k WHERE k.parent_id = t.category_id) THEN 0 ELSE 1 END
         AS is_leaf
  FROM t ORDER BY sort_key""",
}

LITERAL = {
    A.PRODUCT_LABEL: changed(CORRECT[A.PRODUCT_LABEL],
                             ("DECLARE v_sku text;", "DECLARE v_sku products.sku%TYPE;"),
                             ("SELECT rpad(sku, 10),", "SELECT sku,")),
    A.ORDER_STATUS_LABEL: changed(CORRECT[A.ORDER_STATUS_LABEL],
                                  ("CASE WHEN status IS NULL THEN 'Draft' WHEN status = 'NEW'",
                                   "CASE status WHEN NULL THEN 'Draft' WHEN 'NEW'"),
                                  ("WHEN status = 'RESERVED'", "WHEN 'RESERVED'"),
                                  ("WHEN status = 'SHIPPED'", "WHEN 'SHIPPED'"),
                                  ("INTO STRICT", "INTO")),
    A.SYNC_INVENTORY_COUNT: changed(CORRECT[A.SYNC_INVENTORY_COUNT],
                                    ("  WHEN MATCHED AND c.counted_qty = 0 THEN DELETE\n", ""),
                                    ("WHEN NOT MATCHED AND c.counted_qty > 0 THEN", "WHEN NOT MATCHED THEN")),
    A.RESERVE_ORDER: changed(CORRECT[A.RESERVE_ORDER], ("INTO STRICT v_warehouse", "INTO v_warehouse")),
}

#: The cases each literal version must fail (EXPECTED.md, "What a literal conversion gets wrong").
LITERAL_FAILS = {
    A.PRODUCT_LABEL: {"pl-01", "pl-02"},
    A.ORDER_STATUS_LABEL: {"os-04"},               # os-06 still returns NULL without STRICT
    A.SYNC_INVENTORY_COUNT: {"si-01"},
    A.RESERVE_ORDER: {"ro-05"},
}

_MERGE, _RESERVE = CORRECT[A.SYNC_INVENTORY_COUNT], CORRECT[A.RESERVE_ORDER]

#: Versions that are wrong, yet the answer key judges every listed case passed today: (object, the cases
#: judged, None for all of the object's cases, the code). ORD-F2: no updated or deleted row is checked,
#: so a wrong post-state of a table that is only updated or deleted goes unseen. ORD-F3: an application
#: error's message is not compared. ORD-F4: a function's rows are never fetched.
WRONG_BUT_PASSED: dict[str, tuple[str, set[str] | None, str]] = {
    "ORD-F2 merge keeps the zero row (DELETE WHERE lost)": (
        A.SYNC_INVENTORY_COUNT, None, changed(_MERGE, ("  WHEN MATCHED AND c.counted_qty = 0 THEN DELETE\n", ""))),
    "ORD-F2 merge adds the count to the stock": (
        A.SYNC_INVENTORY_COUNT, None, changed(_MERGE, ("UPDATE SET qty_on_hand = c.counted_qty,",
                                                     "UPDATE SET qty_on_hand = i.qty_on_hand + c.counted_qty,"))),
    "ORD-F2 reserve marks the order SHIPPED": (
        A.RESERVE_ORDER, None, changed(_RESERVE, ("SET status = 'RESERVED'", "SET status = 'SHIPPED'"))),
    "ORD-F2 reserve takes twice the stock": (
        A.RESERVE_ORDER, None, changed(_RESERVE, ("SET qty_on_hand = qty_on_hand - r.qty", "SET qty_on_hand = qty_on_hand - 2 * r.qty"))),
    "ORD-F3 reserve raises the wrong application error": (
        A.RESERVE_ORDER, None, changed(_RESERVE, ("RAISE EXCEPTION 'Not enough stock for product %', r.product_id",
                                                "RAISE EXCEPTION 'Order % is not NEW', p_order_id"))),
    "ORD-F4 cursor over every order": (A.ORDERS_FOR_CUSTOMER, {"rc-04"}, """
CREATE FUNCTION orders_for_customer(p_customer_id numeric) RETURNS refcursor LANGUAGE plpgsql AS $$
DECLARE v_rc refcursor;
BEGIN
  OPEN v_rc FOR SELECT order_id, order_date, status FROM orders ORDER BY order_date DESC, order_id;
  RETURN v_rc;
END $$"""),
}

def judged(code_by_object: dict[str, str], only: dict[str, set[str]] | None = None) -> dict[str, TestStatus]:
    """Deploy ``code_by_object`` as pv_deployer on a fresh sample target, run each object's golden cases as
    pv_runner with the harness's runner, and judge them as the demo engine does; test id -> status."""
    from app.orchestration import demo_engine
    from app.orchestration.oracle_dialect import ORACLE
    from app.orchestration.pipeline import analyse
    from app.validation.answer_key import judge
    from app.validation.golden_tests import MASKED_COLUMNS
    from app.validation.postgres_runner import run_postgres

    _server_or_skip().close()
    objects = {o.object_id: o for o in analyse(sources(), ORACLE).objects}
    statuses: dict[str, TestStatus] = {}
    with orders_answer_key(), demo_engine.sample_target(ADMIN_URL) as env:
        with psycopg.connect(env.deployer_url.get_secret_value(), autocommit=True) as deployer:
            for code in code_by_object.values():
                deployer.execute(code)
        with psycopg.connect(env.runner_url.get_secret_value()) as runner:
            for object_id in code_by_object:
                for case in A.GOLDEN_TESTS[object_id]:
                    if only is None or case.test_id in only.get(object_id, ()):
                        result = run_postgres(runner, objects[object_id], case, A.TABLES, objects)
                        statuses[case.test_id] = judge(case, result, MASKED_COLUMNS).status
    return statuses


def test_db_a_faithful_postgresql_version_passes_every_hand_written_answer():
    statuses = judged(CORRECT)
    expected = {c.test_id for o in CORRECT for c in A.GOLDEN_TESTS[o]}
    assert set(statuses) == expected and len(expected) == 18
    assert {t for t, s in statuses.items() if s is not TestStatus.PASSED} == set()


def test_db_a_literal_postgresql_version_fails_exactly_the_trap_cases():
    statuses = judged(LITERAL)
    assert {t for t, s in statuses.items() if s is TestStatus.FAILED} == set().union(*LITERAL_FAILS.values())
    assert not any(s is TestStatus.ERROR for s in statuses.values())


CONSTANT_PRICE_TRIGGER = """
CREATE FUNCTION order_lines_price_trg_fn() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.unit_price := 1299.00;
  RETURN NEW;
END $$;
CREATE TRIGGER order_lines_price_trg BEFORE INSERT ON order_lines FOR EACH ROW
WHEN (NEW.unit_price IS NULL) EXECUTE FUNCTION order_lines_price_trg_fn()"""


def test_db_a_trigger_that_fills_one_constant_price_fails_the_second_product():
    statuses = judged({A.PRICE_TRIGGER: CONSTANT_PRICE_TRIGGER})
    assert statuses == {"tp-01": TestStatus.PASSED, "tp-02": TestStatus.PASSED, "tp-03": TestStatus.FAILED,
                        "tp-04": TestStatus.FAILED}


def _judge_wrong(finding: str) -> dict[str, TestStatus]:
    object_id, cases, code = WRONG_BUT_PASSED[finding]
    statuses = judged({object_id: code}, {object_id: cases or {c.test_id for c in A.GOLDEN_TESTS[object_id]}})
    assert set(statuses) == (cases or {c.test_id for c in A.GOLDEN_TESTS[object_id]})
    return statuses


@pytest.mark.parametrize("finding", sorted(WRONG_BUT_PASSED))
@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="ORD-F2/F3/F4 (samples/oracle_orders/README.md): the answer key judges this wrong version passed")
def test_db_a_wrong_version_fails_at_least_one_case(finding):
    assert TestStatus.FAILED in _judge_wrong(finding).values()


@pytest.mark.parametrize("finding", sorted(WRONG_BUT_PASSED))
def test_db_ord_f2_f3_f4_today_the_wrong_version_passes_every_case(finding):
    """The same versions, stated as today's outcome, so the findings stay visible in a green run."""
    assert set(_judge_wrong(finding).values()) == {TestStatus.PASSED}


def test_db_no_database_is_left_behind():
    """Every throwaway database this module's runs created (and only those) is gone, including one made
    by a run of this test's own, so the check never depends on which other tests ran."""
    before = len(CREATED)
    demo_run(run_id="pv-orders-cleanup")
    assert len(CREATED) == before + 1 and len(set(CREATED)) == len(CREATED)
    with _server_or_skip() as server:
        left = server.execute("SELECT datname FROM pg_database WHERE datname = ANY(%s)", (CREATED,)).fetchall()
    assert left == []
