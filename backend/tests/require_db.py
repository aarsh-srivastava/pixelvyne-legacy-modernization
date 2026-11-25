"""PV_REQUIRE_DB=1: a database test that would skip fails instead (F13, decision 6 of 25 Nov).

Without a reachable PostgreSQL, or without psycopg, the database tests skip, so a run can look
green while testing much less (2,164 passed with PostgreSQL, 1,696 without, on 24 Nov). CI and
acceptance runs set PV_REQUIRE_DB=1: then every such skip is a failure that names the reason.
Other skips (a recording not made yet, a library version) are left alone.

Loaded by tests/conftest.py. Without the variable nothing changes.

Known limit (review of 25 Nov): a skip is recognised by its message text. A database skip worded
differently would escape PV_REQUIRE_DB, so test_pv_require_db_recognises_every_database_skip_written_in_the_tests
reads every PostgreSQL skip in tests/ and fails if the pattern misses one. A shared skip helper or
marker for database tests would remove the dependency on wording; not done here.
"""

from __future__ import annotations

import os
import re

import pytest

#: The reasons the database tests skip with: "PostgreSQL ... not reachable", or psycopg missing.
DATABASE_SKIP = re.compile(r"PostgreSQL[^\n]*not reachable|could not import 'psycopg'")


def required() -> bool:
    return os.getenv("PV_REQUIRE_DB") == "1"


def _reason(report) -> str:
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    return str(longrepr)


def _fail(report) -> None:
    reason = _reason(report)
    report.outcome = "failed"
    report.longrepr = (f"PV_REQUIRE_DB=1: this database test would have skipped ({reason}). "
                       "Start PostgreSQL and set PV_TEST_ADMIN_URL, or unset PV_REQUIRE_DB.")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if required() and report.skipped and DATABASE_SKIP.search(_reason(report)):
        _fail(report)


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    outcome = yield
    report = outcome.get_result()
    if required() and report.skipped and DATABASE_SKIP.search(_reason(report)):
        _fail(report)
