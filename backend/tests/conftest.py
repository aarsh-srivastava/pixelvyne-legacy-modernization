"""Shared pytest hooks. PV_REQUIRE_DB=1 turns database-test skips into failures (tests/require_db.py)."""

from tests.require_db import pytest_make_collect_report, pytest_runtest_makereport  # noqa: F401 - pytest hooks
