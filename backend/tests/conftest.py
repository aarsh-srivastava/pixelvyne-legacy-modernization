"""Shared pytest hooks. PV_REQUIRE_DB=1 turns database-test skips into failures (tests/require_db.py).

The tests run with the upload schema -> public map in use, set explicitly here for the whole session
(module-level plans included): outside schema_map_in_use the application has no map at all
(schema/active.py, migration 0007). A test marked ``no_schema_map`` runs with none, to show that code
needing one refuses instead of falling back."""

import pytest

from tests.require_db import pytest_make_collect_report, pytest_runtest_makereport  # noqa: F401 - pytest hooks


def pytest_configure(config) -> None:
    config.addinivalue_line("markers", "no_schema_map: run without the explicit test schema map")
    from app.schema.active import _ACTIVE
    from app.schema.schema_map import default_schema_map, validate_schema_map

    _ACTIVE.set(validate_schema_map(default_schema_map()))     # before collection: modules plan at import


@pytest.fixture(autouse=True)
def _no_schema_map_when_marked(request):
    if not request.node.get_closest_marker("no_schema_map"):
        yield
        return
    from app.schema.active import _ACTIVE

    token = _ACTIVE.set(None)
    try:
        yield
    finally:
        _ACTIVE.reset(token)
