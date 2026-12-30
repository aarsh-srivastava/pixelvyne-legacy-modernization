"""Rule R14 (Option A, milestone M1): one shape of CONNECT BY becomes a recursive CTE.

Plan: Option_A_plan_CONNECT_BY_org_chart_v3 (8 Dec 2026). D2 option (a): every R14 view carries the
CYCLE clause and the PV002 loop guard. M1 adds the rule, the platform's loop helper and the error
mapping; ROUTING IS UNCHANGED (org_chart still goes to Gemini, DEF-7c-1 stays a known non-pass).
The route switch, the fixture regeneration and the KNOWN_NON_PASSES change are milestone M2.

The R14 view is judged by the same evidence as the 7d design: golden test oc-01, the four recorded
generated org_chart cases (Oracle 23.26.3, 16 Nov, including DEF-7c-1's ORA-30004) and the eight H3
scenarios. ORA-01436 has not been recorded live yet; the loop tests follow Oracle's documentation.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.contracts.models import ExecutionError, TestStatus
from app.migration.compat import (
    COMPAT_SCHEMA,
    CYCLE_CHECK_FUNCTION,
    CYCLE_MESSAGE,
    CYCLE_SQLSTATE,
    PATH_CHECK_FUNCTION,
    compat_report,
)
from app.migration.features import CONNECT_BY_PATH_HINT, Handling, detect_features
from app.migration.sql_translator import POSTGRES_RESERVED, connect_by_rule_applies, translate_sql
from app.validation.errors import ORACLE_CATEGORIES, POSTGRES_CATEGORIES, categorize
from app.validation.golden_tests import MASKED_COLUMNS, ORG_CHART, golden_tests_for

ROOT = Path(__file__).resolve().parents[2]
VIEW_SOURCE = re.search(r"(CREATE OR REPLACE VIEW org_chart AS.*?;)",
                        (ROOT / "samples" / "oracle" / "07_views.sql").read_text(encoding="utf-8"), re.S).group(1)
QUERY = VIEW_SOURCE.split(" AS", 1)[1].strip().rstrip(";")
LOOP = "connect_by_loop"


def r14(sql: str, **ctx) -> str:
    result = translate_sql(sql, **ctx)
    assert result.successful, result.unsupported_features
    return result.target_sql


# --- 1. the rule, without a database ----------------------------------------------------------

def test_org_chart_becomes_the_planned_recursive_cte():
    sql = r14(QUERY)
    assert sql.startswith("WITH RECURSIVE pv_tree AS (SELECT emp_id, full_name, manager_id, 1 AS pv_depth, ")
    assert "FROM employees WHERE manager_id IS NULL UNION ALL" in sql                      # START WITH
    assert "JOIN pv_tree AS pv_p ON pv_c.manager_id = pv_p.emp_id" in sql                  # PRIOR emp_id = manager_id
    assert "CYCLE emp_id SET pv_is_cycle USING pv_cycle_path" in sql                        # D2 option (a)
    assert "BOOL_OR(pv_is_cycle) OVER () AS pv_any_cycle" in sql
    assert sql.endswith("WHERE pv_compat.connect_by_no_cycle(pv_any_cycle) AND NOT pv_is_cycle")
    assert ("pv_compat.connect_by_path_checked(pv_path, BOOL_OR(pv_has_sep) OVER ()) AS reporting_line" in sql)
    assert "pv_depth AS depth" in sql
    assert not re.search(r"\b(PRIOR|LEVEL|SYS_CONNECT_BY_PATH|START\s+WITH|CONNECT\s+BY)\b", sql, re.I)


def test_the_path_keeps_oracles_null_and_separator_semantics():
    sql = r14(QUERY)
    # The path starts with the separator; a NULL adds the separator alone (Oracle: NULL is '').
    assert "CAST(' > ' || COALESCE(CAST(full_name AS TEXT), '') AS TEXT) AS pv_path" in sql
    assert "pv_p.pv_path || ' > ' || COALESCE(CAST(pv_c.full_name AS TEXT), '')" in sql
    assert "COALESCE(STRPOS(CAST(full_name AS TEXT), ' > ') > 0, FALSE) AS pv_has_sep" in sql


def test_a_query_without_the_path_still_gets_the_loop_guard():
    sql = r14("SELECT emp_id, LEVEL AS lvl FROM employees START WITH manager_id IS NULL "
              "CONNECT BY PRIOR emp_id = manager_id")
    assert "pv_path" not in sql and PATH_CHECK_FUNCTION not in sql
    assert "CYCLE emp_id SET pv_is_cycle" in sql and CYCLE_CHECK_FUNCTION in sql


def test_either_side_of_prior_qualified_columns_and_aliases():
    sql = r14("SELECT e.emp_id AS id, e.full_name, LEVEL AS lvl, SYS_CONNECT_BY_PATH(e.full_name, '/') AS p "
              "FROM legacy.employees e START WITH e.emp_id = 101 CONNECT BY e.manager_id = PRIOR e.emp_id")
    assert "FROM public.employees WHERE emp_id = 101 UNION ALL" in sql   # the schema map: legacy -> public
    assert "ON pv_c.manager_id = pv_p.emp_id" in sql and "emp_id AS id, full_name, pv_depth AS lvl" in sql
    assert "'/'" in sql


def test_start_with_goes_through_the_sql_rules():
    sql = r14("SELECT emp_id FROM employees START WITH NVL(manager_id, 0) = 0 AND hire_date < SYSDATE "
              "CONNECT BY PRIOR emp_id = manager_id", date_names={"hire_date"})
    assert "COALESCE(manager_id, 0) = 0" in sql and "STATEMENT_TIMESTAMP()" in sql


def test_a_separator_with_a_quote_is_escaped():
    sql = r14("SELECT emp_id, SYS_CONNECT_BY_PATH(full_name, ' '' ') AS p FROM employees "
              "START WITH manager_id IS NULL CONNECT BY PRIOR emp_id = manager_id")
    assert "' '' '" in sql


OUTSIDE_R14 = {
    "nocycle": "SELECT emp_id FROM employees START WITH manager_id IS NULL CONNECT BY NOCYCLE PRIOR emp_id = manager_id",
    "connect_by_root": "SELECT emp_id, CONNECT_BY_ROOT full_name AS r FROM employees START WITH manager_id IS NULL "
                       "CONNECT BY PRIOR emp_id = manager_id",
    "connect_by_isleaf": "SELECT emp_id, CONNECT_BY_ISLEAF AS leaf FROM employees START WITH manager_id IS NULL "
                         "CONNECT BY PRIOR emp_id = manager_id",
    "connect_by_iscycle": "SELECT emp_id, CONNECT_BY_ISCYCLE FROM employees START WITH manager_id IS NULL "
                          "CONNECT BY PRIOR emp_id = manager_id",
    "rownum_column": "SELECT emp_id, ROWNUM AS rn FROM employees START WITH manager_id IS NULL "
                     "CONNECT BY PRIOR emp_id = manager_id",
    "rowid_key": "SELECT emp_id FROM employees START WITH manager_id IS NULL CONNECT BY PRIOR ROWID = manager_id",
    "level_in_start_with": "SELECT emp_id FROM employees START WITH LEVEL = 1 CONNECT BY PRIOR emp_id = manager_id",
    "order_siblings": "SELECT emp_id FROM employees START WITH manager_id IS NULL "
                      "CONNECT BY PRIOR emp_id = manager_id ORDER SIBLINGS BY emp_id",
    "order_by": "SELECT emp_id FROM employees START WITH manager_id IS NULL "
                "CONNECT BY PRIOR emp_id = manager_id ORDER BY emp_id",
    "where_beside": "SELECT emp_id FROM employees WHERE dept_id = 10 START WITH manager_id IS NULL "
                    "CONNECT BY PRIOR emp_id = manager_id",
    "join": "SELECT e.emp_id FROM employees e JOIN departments d ON d.dept_id = e.dept_id "
            "START WITH e.manager_id IS NULL CONNECT BY PRIOR e.emp_id = e.manager_id",
    "two_tables": "SELECT e.emp_id FROM employees e, departments d START WITH e.manager_id IS NULL "
                  "CONNECT BY PRIOR e.emp_id = e.manager_id",
    "two_conditions": "SELECT emp_id FROM employees START WITH manager_id IS NULL "
                      "CONNECT BY PRIOR emp_id = manager_id AND LEVEL <= 3",
    "no_start_with": "SELECT emp_id FROM employees CONNECT BY PRIOR emp_id = manager_id",
    "column_separator": "SELECT SYS_CONNECT_BY_PATH(full_name, email) AS p FROM employees "
                        "START WITH manager_id IS NULL CONNECT BY PRIOR emp_id = manager_id",
    "empty_separator": "SELECT SYS_CONNECT_BY_PATH(full_name, '') AS p FROM employees "
                       "START WITH manager_id IS NULL CONNECT BY PRIOR emp_id = manager_id",
    "two_paths": "SELECT SYS_CONNECT_BY_PATH(full_name, '/') AS a, SYS_CONNECT_BY_PATH(email, '/') AS b "
                 "FROM employees START WITH manager_id IS NULL CONNECT BY PRIOR emp_id = manager_id",
    "level_without_alias": "SELECT emp_id, LEVEL FROM employees START WITH manager_id IS NULL "
                           "CONNECT BY PRIOR emp_id = manager_id",
    "path_without_alias": "SELECT SYS_CONNECT_BY_PATH(full_name, '/') FROM employees "
                          "START WITH manager_id IS NULL CONNECT BY PRIOR emp_id = manager_id",
    "level_expression": "SELECT emp_id, LEVEL - 1 AS d FROM employees START WITH manager_id IS NULL "
                        "CONNECT BY PRIOR emp_id = manager_id",
    "star": "SELECT * FROM employees START WITH manager_id IS NULL CONNECT BY PRIOR emp_id = manager_id",
    "distinct": "SELECT DISTINCT emp_id FROM employees START WITH manager_id IS NULL "
                "CONNECT BY PRIOR emp_id = manager_id",
    "start_with_subquery": "SELECT emp_id FROM employees START WITH emp_id IN (SELECT 101 FROM dual) "
                           "CONNECT BY PRIOR emp_id = manager_id",
    "quoted_name": 'SELECT "emp_id" FROM employees START WITH manager_id IS NULL CONNECT BY PRIOR emp_id = manager_id',
    "duplicate_output": "SELECT emp_id, manager_id AS emp_id FROM employees START WITH manager_id IS NULL "
                        "CONNECT BY PRIOR emp_id = manager_id",
    # Names R14 cannot write unquoted in PostgreSQL (# is legal in Oracle only), and R14's own pv_ prefix:
    # outside R14, reported as before, never a crash or SQL that cannot deploy (self-review of PR #20).
    "hash_in_keys": "SELECT emp#, LEVEL AS d FROM employees START WITH mgr# IS NULL CONNECT BY PRIOR emp# = mgr#",
    "hash_in_select_list": "SELECT emp#, LEVEL AS d FROM employees START WITH manager_id IS NULL "
                           "CONNECT BY PRIOR emp_id = manager_id",
    "hash_in_table": "SELECT emp_id FROM emp#s START WITH manager_id IS NULL CONNECT BY PRIOR emp_id = manager_id",
    "hash_in_alias": "SELECT emp_id AS id#, LEVEL AS d FROM employees START WITH manager_id IS NULL "
                     "CONNECT BY PRIOR emp_id = manager_id",
    "pv_prefixed_column": "SELECT pv_depth, LEVEL AS d FROM employees START WITH manager_id IS NULL "
                          "CONNECT BY PRIOR emp_id = manager_id",
    "pv_prefixed_alias": "SELECT emp_id, LEVEL AS pv_path FROM employees START WITH manager_id IS NULL "
                         "CONNECT BY PRIOR emp_id = manager_id",
    "pv_prefixed_table_alias": "SELECT pv_c.emp_id FROM employees pv_c START WITH pv_c.manager_id IS NULL "
                               "CONNECT BY PRIOR pv_c.emp_id = pv_c.manager_id",
}


@pytest.mark.parametrize("shape", sorted(OUTSIDE_R14))
def test_every_other_shape_is_still_reported_not_converted(shape):
    result = translate_sql(OUTSIDE_R14[shape])
    assert not result.successful
    assert any("CONNECT BY" in problem for problem in result.unsupported_features), result.unsupported_features
    assert not connect_by_rule_applies(f"CREATE OR REPLACE VIEW v AS {OUTSIDE_R14[shape]};")


#: Every place R14 takes a name from the source ({w}: the name under test). Cross-check of PR #20.
NAME_POSITIONS = {
    "column": "SELECT {w}, LEVEL AS d FROM emp START WITH mgr IS NULL CONNECT BY PRIOR id = mgr",
    "alias": "SELECT id AS {w}, LEVEL AS d FROM emp START WITH mgr IS NULL CONNECT BY PRIOR id = mgr",
    "key": "SELECT id, LEVEL AS d FROM emp START WITH {w} IS NULL CONNECT BY PRIOR id = {w}",
    "start_column": "SELECT id, LEVEL AS d FROM emp START WITH {w} = 1 CONNECT BY PRIOR id = mgr",
    "table": "SELECT id, LEVEL AS d FROM {w} START WITH mgr IS NULL CONNECT BY PRIOR id = mgr",
    "table_alias": "SELECT {w}.id, LEVEL AS d FROM emp {w} START WITH {w}.mgr IS NULL CONNECT BY PRIOR {w}.id = {w}.mgr",
    "path_column": "SELECT id, SYS_CONNECT_BY_PATH({w}, '/') AS p FROM emp START WITH mgr IS NULL "
                   "CONNECT BY PRIOR id = mgr",
}
#: Value key words R14 reads as values, not names (START WITH hire_date < SYSDATE): not refused there.
VALUE_WORDS = {"current_date", "current_time", "current_timestamp", "current_user", "false", "localtime",
               "localtimestamp", "null", "session_user", "true", "user", "current_role", "current_catalog",
               "current_schema", "system_user"}


#: "SELECT all, x" and "SELECT as, x" are not valid Oracle (both words are reserved there too); SQLGlot reads
#: them as "SELECT x", on main as here (a parser leniency outside R14, reported separately), so no name is
#: accepted: the word is dropped before R14 sees the query.
SWALLOWED = {"all", "as"}


@pytest.mark.parametrize("position", sorted(NAME_POSITIONS))
@pytest.mark.parametrize("word", ["limit", "order", "window", "analyze", "offset", "table", "both", "verbose"])
def test_a_postgresql_reserved_word_as_a_name_stays_outside_r14(position, word):
    """Unquoted, a reserved word cannot name a table or column in PostgreSQL: R14 must not claim it."""
    query = NAME_POSITIONS[position].format(w=word)
    result = translate_sql(query)
    assert not result.successful, result.target_sql
    assert not connect_by_rule_applies(f"CREATE OR REPLACE VIEW v AS {query};")


@pytest.mark.parametrize("word", ["prior", "dual", "sysdate", "rownum", "nvl"])
def test_an_oracle_only_word_as_a_name_stays_outside_r14(word):
    for position in ("alias", "table", "column"):
        query = NAME_POSITIONS[position].format(w=word)
        assert not translate_sql(query).successful
        assert not connect_by_rule_applies(f"CREATE OR REPLACE VIEW v AS {query};")


def test_the_view_check_and_the_translator_agree_on_every_reserved_word_in_every_position():
    """connect_by_rule_applies() says yes exactly when translate_sql() produces SQL (no type context)."""
    disagree = []
    for word in sorted(POSTGRES_RESERVED | {"prior", "dual"}):
        for position, template in NAME_POSITIONS.items():
            query = template.format(w=word)
            if connect_by_rule_applies(f"CREATE OR REPLACE VIEW v AS {query};") != translate_sql(query).successful:
                disagree.append((word, position))
            elif word not in VALUE_WORDS and translate_sql(query).successful:
                if position == "column" and word in SWALLOWED:
                    continue
                disagree.append((word, position, "reserved name accepted"))
    assert disagree == []


def test_a_path_over_a_number_or_date_column_is_a_translator_gap():
    for names in ({"number_names": {"emp_id"}}, {"date_names": {"emp_id"}}):
        result = translate_sql("SELECT SYS_CONNECT_BY_PATH(emp_id, '/') AS p FROM employees "
                               "START WITH manager_id IS NULL CONNECT BY PRIOR emp_id = manager_id", **names)
        assert not result.successful and "date or number" in result.unsupported_features[0]


def test_the_view_check_recognises_the_sample_view():
    assert connect_by_rule_applies(VIEW_SOURCE)
    assert connect_by_rule_applies(VIEW_SOURCE.replace("CREATE OR REPLACE VIEW", "CREATE FORCE VIEW"))
    assert not connect_by_rule_applies("CREATE OR REPLACE VIEW v AS SELECT 1 FROM dual;")
    assert not connect_by_rule_applies("not sql at all")


def test_m1_leaves_routing_unchanged():
    """M1 only: org_chart still goes to Gemini with the 7d hint. The switch is milestone M2."""
    report = detect_features(VIEW_SOURCE)
    assert report.handling is Handling.LLM
    assert [f.prompt_text for f in report.findings] == [f"hierarchical query (CONNECT BY); {CONNECT_BY_PATH_HINT}"]


def test_ora_01436_and_pv002_are_one_exact_pair():
    assert ORACLE_CATEGORIES["ORA-01436"] == POSTGRES_CATEGORIES[CYCLE_SQLSTATE] == LOOP
    assert [c for c, v in ORACLE_CATEGORIES.items() if v == LOOP] == ["ORA-01436"]
    assert [c for c, v in POSTGRES_CATEGORIES.items() if v == LOOP] == ["PV002"]
    assert categorize("oracle", ExecutionError(code="ORA-01436", message="x")) == \
        categorize("postgres", ExecutionError(code="PV002", message="x")) == LOOP
    assert categorize("postgres", ExecutionError(code="PV001", message="x")) != LOOP


def test_the_loop_helper_reads_no_table():
    from app.migration import compat

    body = compat._CYCLE_FUNCTION_SQL.split("$fn$")[1].upper()
    assert not any(word in body for word in (" FROM ", "SELECT", "INSERT", "UPDATE", "DELETE", "EXECUTE "))


# --- 2. PostgreSQL: the R14 view, deployed by the real deployer as pv_deployer ----------------

psycopg = pytest.importorskip("psycopg")
from app.migration.postgres_deployer import DeployTarget, PostgresDeployer  # noqa: E402
from app.migration.target_roles import DEPLOYER_ROLE, RUNNER_ROLE, ensure_roles  # noqa: E402
from tests.target_pg import DEPLOYER_PASSWORD, RUNNER_PASSWORD, _admin_connect  # noqa: E402
from tests.test_compat_7d import (  # noqa: E402
    CATEGORY,
    NO_PATH,
    REFERENCE_VIEW,
    SAMPLE,
    INSERT_914,
    SCENARIOS,
    _sample_database,
    run_h3,
)

TEAM_102 = ("SELECT emp_id, full_name, LEVEL AS depth, SYS_CONNECT_BY_PATH(full_name, ' > ') AS reporting_line "
            "FROM employees START WITH emp_id = 102 CONNECT BY PRIOR emp_id = manager_id")
#: 102 reports to 101; 104 reports to 102. Making 102 report to 104 closes the loop 102 -> 104 -> 102.
MAKE_LOOP = "UPDATE employees SET manager_id = 104 WHERE emp_id = 102"


def _deploy(deployer, name, view, oracle_query):
    sql = f"CREATE OR REPLACE VIEW {view} AS {r14(oracle_query)};\n"   # as converter._translate_view writes it
    result = deployer.deploy(sql, DeployTarget("view", view))
    assert result.ok, result.error


@pytest.fixture(scope="module")
def db():
    with _sample_database() as (name, deployer_conn, runner_conn):
        deployer = PostgresDeployer(deployer_conn, database=name)
        _deploy(deployer, name, "org_chart", QUERY)
        _deploy(deployer, name, "team_102", TEAM_102)
        yield {"name": name, "deployer": deployer_conn, "runner": runner_conn}


def _query(runner, sql, *setup):
    """Run ``setup`` then ``sql`` as pv_runner; ('rows', rows) or ('error', sqlstate); always roll back."""
    try:
        for statement in setup:
            runner.execute(statement)
        return "rows", runner.execute(sql).fetchall()
    except psycopg.Error as exc:
        return "error", exc.sqlstate
    finally:
        runner.rollback()


def test_db_golden_test_oc_01_passes(db):
    from app.validation.postgres_runner import run_postgres
    from tests.test_validation_7b import WATCH, judge

    for case in golden_tests_for(ORG_CHART):
        outcome = judge(case, run_postgres(db["runner"], SAMPLE[ORG_CHART], case, WATCH, SAMPLE))
        assert outcome.status is TestStatus.PASSED, outcome.diffs


def test_db_every_recorded_org_chart_case_passes_strictly_including_def_7c_1(db):
    """The four recorded generated cases (Oracle 23.26.3), DEF-7c-1's ORA-30004 among them."""
    from app.validation.comparator import compare
    from app.validation.postgres_runner import run_postgres
    from tests.test_edge_cases_7c import BY_ID, CORPUS, CORPUS_STALE
    from tests.test_validation_7b import WATCH

    assert CORPUS is not None and CORPUS_STALE is None, CORPUS_STALE
    cases = [t for t in BY_ID if t.startswith("gen-oc-")]
    assert len(cases) == 4 and "gen-oc-hierarchy-cef703cf" in cases
    for test_id in cases:
        case = BY_ID[test_id]
        pg = run_postgres(db["runner"], SAMPLE[ORG_CHART], case, WATCH, SAMPLE)
        outcome = compare(case, CORPUS.results[test_id], pg, ordered_rows=bool(case.order_by),
                          masked_columns=MASKED_COLUMNS)
        assert outcome.status is TestStatus.PASSED, (test_id, outcome.diffs)


@pytest.mark.parametrize("sid", list(SCENARIOS))
def test_db_the_r14_view_gives_oracles_h3_outcome(db, sid):
    scenario = SCENARIOS[sid]
    oracle = scenario["oracle"]
    kind, value = run_h3(db["runner"], scenario)
    if "error" in oracle:
        assert kind == "error", f"{sid}: Oracle raised {oracle['error']}, PostgreSQL returned {value}"
        assert categorize("postgres", ExecutionError(code=value, message="")) == \
            categorize("oracle", ExecutionError(code=oracle["error"], message="")) == CATEGORY
        return
    assert kind == "rows", f"{sid}: Oracle returned rows, PostgreSQL raised {value}"
    assert len(value) == oracle["rows"]
    if "row_914" in oracle:
        assert [r[:len(oracle["row_914"])] for r in value if r[0] == 914] == [tuple(oracle["row_914"])]
    if "values" in oracle:
        assert value == [tuple(v) for v in oracle["values"]]


@pytest.mark.parametrize("sid", NO_PATH)
def test_db_the_planner_still_prunes_the_unrequested_path(db, sid):
    plan = "\n".join(r[0] for r in db["runner"].execute("EXPLAIN (VERBOSE, COSTS OFF) " + SCENARIOS[sid]["query"]))
    db["runner"].rollback()
    assert PATH_CHECK_FUNCTION not in plan, plan
    assert CYCLE_CHECK_FUNCTION in plan   # the loop guard is a condition: always evaluated


def test_db_without_a_loop_the_rows_equal_the_7d_reference_design(db):
    reference = REFERENCE_VIEW.split(" AS\n", 1)[1].rstrip().rstrip(";")
    kind, expected = _query(db["runner"], f"SELECT * FROM ({reference}) r ORDER BY emp_id")
    assert kind == "rows" and len(expected) == 11
    assert _query(db["runner"], "SELECT * FROM org_chart ORDER BY emp_id") == ("rows", expected)


@pytest.mark.parametrize("query", [
    "SELECT emp_id FROM team_102",
    "SELECT count(*) FROM team_102",
    "SELECT * FROM team_102 WHERE emp_id = 102",
    "SELECT depth FROM team_102 WHERE depth = 1",
    "SELECT emp_id FROM team_102 WHERE emp_id = 999999",
], ids=["one-column", "count", "filtered", "no-path", "filtered-to-no-row"])
def test_db_a_reachable_loop_refuses_every_query_with_pv002(db, query):
    assert _query(db["runner"], query)[0] == "rows"                         # control: no loop, rows
    assert _query(db["runner"], query, MAKE_LOOP) == ("error", CYCLE_SQLSTATE)


def test_db_a_separator_refuses_a_path_query_even_when_the_filter_keeps_no_row(db):
    """Self-review of PR #20: the PV001 check sits in the select list, so a filter that keeps no row could
    in principle skip it. PostgreSQL computes the window over the whole hierarchy first, so it still raises.
    Oracle's zero-row case was not recorded; H3.3 and H3.8 (filtered to one row) refuse for the whole
    hierarchy, and this keeps PostgreSQL on that side. A query without the path still answers (no rows)."""
    scenario = SCENARIOS["H3.1"]
    insert = (INSERT_914, (scenario["name"], scenario["manager_id"]))
    for sql, expected in (("SELECT reporting_line FROM org_chart WHERE emp_id = 999999", ("error", "PV001")),
                          ("SELECT emp_id FROM org_chart WHERE emp_id = 999999", ("rows", []))):
        try:
            db["runner"].execute(*insert)
            got = ("rows", db["runner"].execute(sql).fetchall())
        except psycopg.Error as exc:
            got = ("error", exc.sqlstate)
        finally:
            db["runner"].rollback()
        assert got == expected, (sql, got)


def test_a_name_the_translator_cannot_parse_never_crashes_it():
    """Before the self-review fix, '#' in START WITH raised sqlglot's ParseError out of translate_sql."""
    for sql in (OUTSIDE_R14["hash_in_keys"], "SELECT a#, LEVEL AS d FROM t START WITH b# = 'x#' CONNECT BY PRIOR a# = b#"):
        result = translate_sql(sql)
        assert not result.successful and any("CONNECT BY" in p for p in result.unsupported_features)


def test_db_the_reserved_list_is_the_servers_own(db):
    """POSTGRES_RESERVED must equal this server's reserved key words (categories R and T), so a PostgreSQL
    version that adds one fails here instead of producing views that cannot deploy."""
    rows = db["runner"].execute("SELECT word FROM pg_get_keywords() WHERE catcode IN ('R', 'T')").fetchall()
    db["runner"].rollback()
    assert {r[0] for r in rows} == POSTGRES_RESERVED


def test_db_a_loop_the_start_rows_cannot_reach_raises_nothing(db):
    """org_chart starts at manager_id IS NULL: the loop 102 <-> 104 is cut off from the root (101),
    so neither Oracle nor PostgreSQL ever visits it; the rows outside it are returned."""
    kind, rows = _query(db["runner"], "SELECT emp_id FROM org_chart ORDER BY emp_id", MAKE_LOOP)
    assert kind == "rows"
    assert [r[0] for r in rows] == [101, 103, 106, 107, 110, 111]


def test_db_the_loop_error_says_what_oracle_says(db):
    try:
        db["runner"].execute(MAKE_LOOP)
        with pytest.raises(psycopg.Error) as raised:
            db["runner"].execute("SELECT * FROM team_102").fetchall()
    finally:
        db["runner"].rollback()
    assert raised.value.sqlstate == CYCLE_SQLSTATE and raised.value.diag.message_primary == CYCLE_MESSAGE


def test_db_the_loop_helper_is_admin_owned_stable_invoker_and_pinned(db):
    with _admin_connect(db["name"]) as admin:
        facts = compat_report(admin, CYCLE_CHECK_FUNCTION)
        admin_user = admin.execute("SELECT current_user").fetchone()[0]
    assert facts["owner"] == facts["schema_owner"] == admin_user
    assert facts["volatility"] == "s" and facts["security_definer"] is False and facts["language"] == "plpgsql"
    assert facts["config"] == ["search_path=pg_catalog, pg_temp"]


def test_db_only_the_two_roles_may_execute_the_loop_helper(db):
    from app.migration.compat import privilege_entries

    with _admin_connect(db["name"]) as admin, admin.cursor() as cur:
        assert set(privilege_entries(cur, "cycle_function")) == {
            (DEPLOYER_ROLE, "EXECUTE", False), (RUNNER_ROLE, "EXECUTE", False)}
        assert not admin.execute("SELECT has_function_privilege('public', %s, 'EXECUTE')",
                                 (f"{COMPAT_SCHEMA}.{CYCLE_CHECK_FUNCTION}(boolean)",)).fetchone()[0]


@pytest.mark.parametrize("role", [DEPLOYER_ROLE, RUNNER_ROLE])
@pytest.mark.parametrize("statement", [
    ("CREATE OR REPLACE FUNCTION pv_compat.connect_by_no_cycle(p_any_cycle boolean) "
     "RETURNS boolean LANGUAGE sql STABLE AS $$ SELECT true $$"),
    "ALTER FUNCTION pv_compat.connect_by_no_cycle(boolean) VOLATILE",
    "DROP FUNCTION pv_compat.connect_by_no_cycle(boolean)",
], ids=["replace", "make-volatile", "drop"])
def test_db_neither_role_can_replace_or_change_the_loop_helper(db, role, statement):
    conn = db["deployer"] if role == DEPLOYER_ROLE else db["runner"]
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement)
    finally:
        conn.rollback()


def test_db_setup_restores_the_loop_helpers_exact_privileges(db):
    from app.migration.compat import privilege_entries

    signature = f"{COMPAT_SCHEMA}.{CYCLE_CHECK_FUNCTION}(boolean)"
    with _admin_connect(db["name"]) as admin:
        before = compat_report(admin, CYCLE_CHECK_FUNCTION)
        admin.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO PUBLIC")
        admin.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {RUNNER_ROLE} WITH GRANT OPTION")
        admin.autocommit = False
        ensure_roles(admin, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
        admin.commit()
        with admin.cursor() as cur:
            assert set(privilege_entries(cur, "cycle_function")) == {
                (DEPLOYER_ROLE, "EXECUTE", False), (RUNNER_ROLE, "EXECUTE", False)}
        assert compat_report(admin, CYCLE_CHECK_FUNCTION)["volatility"] == before["volatility"] == "s"


def test_db_the_preflight_does_not_count_the_loop_helper_as_a_foreign_routine(db):
    from app.migration.prepared_target import foreign_routines

    with _admin_connect(db["name"]) as admin:
        found = foreign_routines(admin)
    assert not any(COMPAT_SCHEMA in r for r in found), found
