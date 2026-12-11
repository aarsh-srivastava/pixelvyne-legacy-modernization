"""Plain column names that PostgreSQL reserves (general translator, outside R14).

Found by sweeping all 101 PostgreSQL 16 reserved words as an unquoted column name through
translate_sql and running the output on PostgreSQL (9 Dec 2026): 60 failed only at deploy time,
and 6 returned PostgreSQL's own value instead of the column, without an error: LOCALTIME (the
clock), CURRENT_ROLE, CURRENT_SCHEMA, CURRENT_CATALOG, SESSION_USER and SYSTEM_USER. Those are
ordinary column names in Oracle; so is CURRENT_USER (Oracle has USER). CURRENT_TIME (no such Oracle
function) came out as CURRENT_TIME().
The translator now reports such a column instead of emitting it.
"""

from __future__ import annotations

import pytest

from app.migration.sql_translator import POSTGRES_RESERVED, translate_sql

#: Returned PostgreSQL's own value instead of the column, silently, before this change.
SILENT = ["localtime", "current_role", "current_schema", "current_catalog", "session_user", "system_user",
          "current_user"]


def _reported(sql: str, name: str) -> bool:
    result = translate_sql(sql)
    return not result.successful and any(f"Column {name}:" in p for p in result.unsupported_features)


@pytest.mark.parametrize("name", SILENT)
def test_a_column_postgresql_would_read_as_its_own_value_is_reported(name):
    assert _reported(f"SELECT {name} FROM emp", name)
    assert _reported(f"SELECT emp_id FROM emp WHERE {name} = 1", name)


def test_current_time_is_a_column_in_oracle_and_is_reported_not_emitted_as_a_call():
    """Oracle has no CURRENT_TIME function; SQLGlot read it as one and emitted CURRENT_TIME()."""
    assert _reported("SELECT 1 FROM emp WHERE current_time IS NOT NULL", "current_time")
    assert _reported("SELECT current_time FROM emp", "current_time")


@pytest.mark.parametrize("name", ["limit", "order", "window", "analyze", "offset", "both", "verbose", "collation"])
def test_a_reserved_column_that_would_fail_at_deploy_is_reported_up_front(name):
    assert _reported(f"SELECT {name} FROM emp", name)


@pytest.mark.parametrize("sql", ["SELECT CURRENT_DATE FROM dual", "SELECT CURRENT_TIMESTAMP FROM dual",
                                 "SELECT LOCALTIMESTAMP FROM dual", "SELECT USER FROM dual"])
def test_a_value_key_word_oracle_reads_the_same_way_still_translates(sql):
    assert translate_sql(sql).successful


def test_a_reserved_name_after_a_dot_is_valid_postgresql_and_still_translates():
    result = translate_sql("SELECT e.limit, e.order FROM emp e")
    assert result.successful and "e.limit" in result.target_sql


def test_ordinary_columns_are_unaffected():
    assert translate_sql("SELECT emp_id, status, hire_date FROM emp WHERE dept_id = 10").successful


def test_every_silent_word_is_in_the_reserved_list():
    assert set(SILENT) <= POSTGRES_RESERVED
