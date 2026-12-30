"""The schema map in force while a run (or a fix check) is analysed, translated and routed.

A run uses only its own snapshot (migration_runs.schema_map). The analysis, the readiness report, the
routing and every translation path (SQL, PL/SQL, views, expressions, anchored types) read the map from
here, so they always agree on it, the same way masking reads the run's secrets (secrets_in_use):

    with schema_map_in_use(the_runs_snapshot):
        engine(sources, ...)

Outside a block there is no map, and active_schema_map() raises NoSchemaMapInUse: nothing ever falls back
to the upload schema -> public (migration 0007). A command-line tool with no project says which map it uses
(schema/cli.py load_schema_map), and the tests set one explicitly (tests/conftest.py).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

from app.schema.schema_map import validate_schema_map

_ACTIVE: ContextVar[dict[str, str] | None] = ContextVar("pv_schema_map", default=None)


@contextmanager
def schema_map_in_use(schema_map: Mapping[str, str]) -> Iterator[dict[str, str]]:
    """Make ``schema_map`` (checked again) the map for everything inside the block."""
    checked = validate_schema_map(schema_map)
    token = _ACTIVE.set(checked)
    try:
        yield checked
    finally:
        _ACTIVE.reset(token)


class NoSchemaMapInUse(RuntimeError):
    """Code that needs the schema map ran outside schema_map_in_use: there is no map to fall back to."""


def active_schema_map() -> dict[str, str]:
    """The map in force: the one set by schema_map_in_use. Raises NoSchemaMapInUse outside it."""
    current = _ACTIVE.get()
    if current is None:
        raise NoSchemaMapInUse("No schema map is in use here: a run or a fix check uses its own map, and a "
                               "command-line tool says which map it uses. Nothing falls back to a default.")
    return dict(current)
