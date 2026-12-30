"""A table whose unique key can hold NULLs beside values never ends plain ``passed`` (decision C3, 30 Dec).

UNIQUE (a, b) with the rows (1, NULL) and (1, NULL): Oracle refuses the second one, because the values that are not
NULL are the same. PostgreSQL takes it, because one NULL never equals another. The target is as close to the Oracle
table as it can be and still accepts more, so the table, and what depends on it, ends ``passed_needs_review`` at best
(app/migration/null_uniqueness.py, on the sign-off of test_unread_statement_sign_off.py).

Oracle's side is its documented rule for composite keys; no Oracle ran here. Database tests need PV_TEST_ADMIN_URL.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.contracts.pipeline import TRIGGER_NOTE
from app.contracts.readiness import TicketStatus
from app.contracts.statuses import SIGN_OFF
from app.orchestration.human_fix import verify_fix
from app.reporting.run_report import render_run_report
from tests import test_human_fix as human_fix
from tests.test_foreign_key_isolation import on_postgres as on_target
from tests.test_human_fix import target  # noqa: F401 - a fixture
from tests.test_lost_constraints import target as pg_target
from tests.test_pipeline_engine import FakeStages, run, statuses
from tests.test_unread_statement_sign_off import CNT, CODE, HUMAN, LONE, OTHER, PASSED, REVIEW, T, reason, result_of

LONE_DDL = "CREATE TABLE lone (id NUMBER(4) PRIMARY KEY);\n"


def table(items: str, after: str = "") -> str:
    return f"CREATE TABLE t (id NUMBER(4) PRIMARY KEY, a NUMBER(4) NOT NULL, b NUMBER(4), c VARCHAR2(9), {items});\n{LONE_DDL}{after}"


PLAIN = table("d DATE")


@pytest.mark.parametrize("ddl, key, nullable", [
    (table("UNIQUE (a, b)"), "(a, b)", "b"),
    (table("CONSTRAINT u UNIQUE (b, c)"), "(b, c)", "b, c"),
    (table("CONSTRAINT u UNIQUE (a, b, c) USING INDEX ENABLE"), "(a, b, c)", "b, c"),
    (table("UNIQUE (id, b)"), "(id, b)", "b"),
    (PLAIN + "ALTER TABLE t ADD CONSTRAINT u UNIQUE (a, b);\n", "(a, b)", "b"),
    (PLAIN + 'ALTER TABLE legacy."T" ADD UNIQUE ("B", a);\n', "(b, a)", "b"),
    (PLAIN + "CREATE UNIQUE INDEX u ON t (a, b DESC);\n", "(a, b)", "b"),
    (table("UNIQUE (a, b), CHECK (b > 0)"), "(a, b)", "b"),                        # a CHECK lets NULL pass
])
def test_a_key_with_a_nullable_column_needs_a_sign_off_that_names_it(ddl, key, nullable):
    result = result_of(ddl)
    assert statuses(result) == {T: REVIEW, CNT: REVIEW, LONE: PASSED, OTHER: PASSED}
    said = reason(result, T)
    assert said.startswith(SIGN_OFF) and f"unique key {key} can hold NULL in {nullable}: " in said
    assert "Oracle refuses" in said and "PostgreSQL accepts" in said and "did not read" not in said
    assert T in reason(result, CNT) and f"unique key {key}" in reason(result, CNT) and "did not read" not in reason(result, CNT)


@pytest.mark.parametrize("ddl", [
    table("UNIQUE (b)"),                                                           # one column: both allow many NULLs
    table("UNIQUE (id, a)"),
    table("UNIQUE (a, b)", "ALTER TABLE t MODIFY (b NOT NULL);\n"),
    table("UNIQUE (a, b), CHECK (b IS NOT NULL)"),
    PLAIN + "CREATE INDEX i ON t (a, b);\n",                                       # not unique
    PLAIN + "CREATE UNIQUE INDEX i ON t (b);\n",
    f"CREATE TABLE t (a NUMBER(4), b NUMBER(4), PRIMARY KEY (a, b));\n{LONE_DDL}",  # a primary key allows no NULL
    f"CREATE TABLE t (a NUMBER(4), b NUMBER(4), PRIMARY KEY (a, b), UNIQUE (b, a));\n{LONE_DDL}",
])
def test_a_key_that_both_databases_check_alike_asks_for_nothing(ddl):
    assert set(statuses(result_of(ddl)).values()) == {PASSED}


def test_every_such_key_is_named():
    said = reason(result_of(table("UNIQUE (a, b), UNIQUE (c, a)")), T)
    assert "unique key (a, b) can hold NULL in b" in said and "unique key (c, a) can hold NULL in c" in said


def test_a_table_that_references_it_is_named_as_a_dependant():
    result = result_of(table("UNIQUE (a, b)") + "CREATE TABLE kid (id NUMBER(4) PRIMARY KEY, t_id NUMBER(4) REFERENCES t (id));\n")
    assert statuses(result)["table:legacy.kid"] == REVIEW and f"{T}, " in reason(result, "table:legacy.kid")


def test_an_unread_statement_is_named_as_well():
    result = result_of(table("UNIQUE (a, b)", "ALTER TABLE t DROP COLUMN note;\n"))
    for object_id in (T, CNT):
        said = reason(result, object_id)
        assert "ALTER TABLE (1.sql line 3)" in said and "unique key (a, b)" in said and said.count(SIGN_OFF) == 1


# ================================================================== with columns and key states that ALTER TABLE gives (#86, #88)

@pytest.mark.parametrize("after, status", [
    ("ALTER TABLE t ADD (e NUMBER(4));\nALTER TABLE t ADD UNIQUE (a, e);\n", REVIEW),
    ("ALTER TABLE t ADD (e NUMBER(4) NOT NULL);\nALTER TABLE t ADD UNIQUE (a, e);\n", PASSED),
    ("ALTER TABLE t ADD (e NUMBER(4));\nALTER TABLE t MODIFY (e NOT NULL);\nALTER TABLE t ADD UNIQUE (a, e);\n", PASSED),
    ("ALTER TABLE t ADD UNIQUE (a, b);\nALTER TABLE t ADD FOREIGN KEY (b) REFERENCES lone (id) NOVALIDATE;\n", REVIEW),
    ("ALTER TABLE t ADD UNIQUE (a, b);\nALTER TABLE t ADD FOREIGN KEY (b) REFERENCES lone (id) DEFERRABLE;\n", REVIEW),
    ("ALTER TABLE t ADD UNIQUE (a, b);\nALTER TABLE t ADD CONSTRAINT k FOREIGN KEY (b) REFERENCES lone (id) NOVALIDATE;\n"
     "ALTER TABLE t ENABLE CONSTRAINT k;\n", HUMAN),
    ("ALTER TABLE t ADD UNIQUE (a, b) DEFERRABLE;\n", HUMAN),
    ("ALTER TABLE t ADD UNIQUE (a, b) NOVALIDATE;\n", HUMAN),
    ("ALTER TABLE t ADD UNIQUE (a, b);\nALTER TABLE t MODIFY (b NULL);\n", HUMAN),
    ("ALTER TABLE t ADD (e NUMBER(4));\nALTER TABLE t ADD (e NUMBER(5));\nALTER TABLE t ADD UNIQUE (a, e);\n", HUMAN),
])
def test_later_columns_and_key_states_count_and_a_blocker_stays(after, status):
    ends = statuses(result_of(PLAIN + after))
    assert (ends[T], ends[CNT]) == (status, "not_converted" if status == HUMAN else status)


# ================================================================== it never lifts what stops an object

@pytest.mark.parametrize("more", ["body XMLTYPE", "CONSTRAINT k CHECK (a > 0) DISABLE", "FOREIGN KEY (b) REFERENCES nowhere (id)"])
def test_a_table_that_needs_a_person_still_does(more):
    result = result_of(table(f"UNIQUE (a, b), {more}"))
    assert statuses(result) == {T: HUMAN, CNT: "not_converted", LONE: PASSED, OTHER: PASSED}


def test_a_routine_that_fails_still_needs_a_person():
    assert statuses(result_of(table("UNIQUE (a, b)"), fail={CNT}))[CNT] == HUMAN


def test_an_untested_object_keeps_the_reason_in_the_report():
    result = run({"1.sql": table("UNIQUE (a, b)"), "2.sql": CODE}, stages=FakeStages(), tests_for=lambda *a: [])
    assert render_run_report(result).count("unique key (a, b) can hold NULL in b") >= 2


# ================================================================== against PostgreSQL

def test_db_a_target_with_the_same_key_is_ready_and_still_needs_a_sign_off():
    from tests.test_foreign_key_isolation import CNT_EMP, CNT_LONE, DEPT, EMP
    from tests.test_foreign_key_isolation import LONE as LONE_TABLE
    from tests.test_lost_constraints import with_item

    good = on_target(DEPT + LONE_TABLE + with_item("UNIQUE (d, v)"), pg_target("UNIQUE (d, v)"))
    assert [good.outcome(i).status.value for i in (EMP, CNT_EMP, CNT_LONE)] == [REVIEW, REVIEW, PASSED]
    assert "as the Oracle DDL defines it" in good.outcome(EMP).reason and "unique key (d, v)" in good.outcome(EMP).reason
    for other in ("", "UNIQUE NULLS NOT DISTINCT (d, v)"):                         # that one refuses (NULL, NULL) twice
        bad = on_target(DEPT + LONE_TABLE + with_item("UNIQUE (d, v)"), pg_target(*filter(None, [other])))
        assert bad.outcome(EMP).status.value == HUMAN


def test_db_postgresql_accepts_the_second_row():
    import psycopg

    from tests.target_pg import _admin_connect
    try:
        server = _admin_connect()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    with server:
        server.execute("CREATE TEMP TABLE t (a int NOT NULL, b int, UNIQUE (a, b))")
        server.execute("INSERT INTO t VALUES (1, NULL), (1, NULL)")
        with pytest.raises(psycopg.errors.UniqueViolation):
            server.execute("INSERT INTO t VALUES (1, 2), (1, 2)")


def test_db_a_fix_verified_against_such_a_table_is_not_plainly_verified(target):  # noqa: F811
    from app.contracts import MigrationOptions, SourceFile
    from app.migration.prepared_target import PreparedTargetSchema
    from app.orchestration.pipeline import PipelineEngine

    with _admin(target) as admin:
        admin.execute("ALTER TABLE employees ADD UNIQUE (emp_id, perf_rating)")
    files = [SourceFile.of(n, t) for n, t in
             (human_fix.SAMPLE | {"99.sql": "ALTER TABLE employees ADD UNIQUE (emp_id, perf_rating);\n"}).items()]
    broken = PipelineEngine(human_fix.broken_stages, oracle_answers="recorded").run_migration(
        files, MigrationOptions(max_repair_attempts=1), target, schema=PreparedTargetSchema(), run_id="nulls")
    (ticket,) = [t for t in broken.tickets if t.object_id == human_fix.TRIGGER]
    result = verify_fix(broken, ticket.ticket_id, human_fix.GOOD, sources=files, env=target, engine=human_fix._engine())
    assert result.status is TicketStatus.VERIFIED_IMPACT_INCOMPLETE
    assert "unique key (emp_id, perf_rating) can hold NULL in perf_rating" in result.reason


def _admin(env):
    import psycopg
    return psycopg.connect(human_fix.ADMIN_URL.rsplit("/", 1)[0] + "/" + env.database_name, autocommit=True)


# ================================================================== texts that the backend writes and the web app looks for

@pytest.mark.parametrize("name, text", [("TRIGGER_NOTE", TRIGGER_NOTE), ("SIGN_OFF", SIGN_OFF)])
def test_the_web_app_looks_for_the_text_the_backend_writes(name, text):
    """A stored reason carries no other mark, so a change on one side only would silently hide the sign-off or trigger."""
    source = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "status.ts").read_text(encoding="utf-8")
    assert re.findall(rf"^export const {name} = '([^'\n]*)'$", source, re.M) == [text]
    assert source.count(text) == 1 and len(re.findall(rf"\b{name}\b", source)) > 1      # used, and never written again
