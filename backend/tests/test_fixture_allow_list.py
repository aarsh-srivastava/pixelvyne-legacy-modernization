"""M2 question 7: the fixture allow-list comes from the upload's parsed DDL."""

from __future__ import annotations

import pytest

from app.contracts.models import TestCase
from app.parsers.oracle_parser import parse_sources
from app.validation.fixtures import ALLOWED_COLUMNS, UnsafeFixture, allowed_columns, checked_fixtures
from tests.test_pipeline_engine import SAMPLE

OTHER = {"shop.sql": "CREATE TABLE orders (order_id NUMBER PRIMARY KEY, total NUMBER(10,2), placed DATE);\n"
                     "CREATE TABLE \"Lines\" (line_id NUMBER, order_id NUMBER);\n"}


def _case(rows, origin="rule"):
    return TestCase(test_id="t", object_id="procedure:legacy.p", description="d", origin=origin, fixture_rows=rows)


def test_the_samples_ddl_gives_exactly_the_old_hand_written_list():
    assert allowed_columns(parse_sources(SAMPLE)) == ALLOWED_COLUMNS
    by_id = {o.object_id: o for o in parse_sources(SAMPLE)}
    assert allowed_columns(by_id) == ALLOWED_COLUMNS


def test_another_upload_allows_its_own_tables_and_only_those():
    allowed = allowed_columns(parse_sources(OTHER))
    # "Lines" (quoted, case-sensitive) is left out: its rows would go to LINES / lines, not "Lines" (17 Dec).
    assert allowed == {"orders": frozenset({"order_id", "total", "placed"})}
    with pytest.raises(UnsafeFixture, match="table 'lines' is not allowed"):
        checked_fixtures(_case({"lines": [{"line_id": 1}]}), allowed)
    assert checked_fixtures(_case({"orders": [{"order_id": 1, "total": None}]}), allowed) == [
        ("orders", ["order_id", "total"], [1, None])]
    with pytest.raises(UnsafeFixture, match="table 'employees' is not allowed"):
        checked_fixtures(_case({"employees": [{"emp_id": 1}]}), allowed)
    with pytest.raises(UnsafeFixture, match=r"column\(s\) \['secret'\]"):
        checked_fixtures(_case({"orders": [{"order_id": 1, "secret": 2}]}), allowed)


def test_an_upload_without_tables_allows_no_fixture_rows():
    objects = parse_sources({"f.sql": "CREATE OR REPLACE FUNCTION f RETURN NUMBER IS BEGIN RETURN 1; END f;\n/\n"})
    assert allowed_columns(objects) == {}
    with pytest.raises(UnsafeFixture):
        checked_fixtures(_case({"employees": [{"emp_id": 1}]}), allowed_columns(objects))


def test_without_objects_the_old_list_still_applies_and_the_other_checks_are_unchanged():
    assert allowed_columns(None) is ALLOWED_COLUMNS
    with pytest.raises(UnsafeFixture, match="only allowed for golden or rule"):
        checked_fixtures(_case({"orders": [{"order_id": 1}]}, origin="llm"), allowed_columns(parse_sources(OTHER)))
    with pytest.raises(UnsafeFixture, match="float"):
        checked_fixtures(_case({"orders": [{"total": 1.5}]}), allowed_columns(parse_sources(OTHER)))
