"""The schema map in force while a run (or a fix check) is analysed, translated and routed.

A run uses only its own snapshot (migration_runs.schema_map). The analysis, the readiness report, the
routing and every translation path (SQL, PL/SQL, views, expressions, anchored types) read the map from
here, so they always agree on it, the same way masking reads the run's secrets (secrets_in_use):

    with schema_map_in_use(effective_schema_map(run.schema_map)):
        engine(sources, ...)

Outside a run (tests, scripts, the API) the default map applies: the upload schema to public, which is
what PixelVyne did before schema maps existed.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

from app.schema.schema_map import default_schema_map, validate_schema_map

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


def active_schema_map() -> dict[str, str]:
    """The map in force: the run's snapshot inside schema_map_in_use, otherwise the default map."""
    current = _ACTIVE.get()
    return dict(current) if current is not None else default_schema_map()
