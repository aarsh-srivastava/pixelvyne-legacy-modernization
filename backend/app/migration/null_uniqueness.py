"""Unique keys that Oracle and PostgreSQL check in different ways because of NULL (decision C3, 30 Dec).

For a key of several columns, Oracle compares the values that are not NULL: UNIQUE (a, b) refuses a second (1, NULL),
and only rows with NULL in every column never collide. To PostgreSQL no NULL equals another, so it accepts the second
(1, NULL); its NULLS NOT DISTINCT refuses a second (NULL, NULL) as well, so it is no equal either. A table with such a
key ends ``passed_needs_review`` at best, like what an unread statement can have changed (unverified.py), until a
compatibility rule is approved. Keys of one column, and keys whose columns are all NOT NULL, work alike in both.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from app.contracts import ObjectType
from app.contracts.object_ids import make_object_id
from app.contracts.statuses import SIGN_OFF

_DIFFERENCE = ("Oracle refuses a second row whose values in the key are the same where they are not NULL; PostgreSQL accepts it, "
               "because no NULL equals another there")


def nullable_unique_keys(objects: Iterable) -> dict[str, str]:
    """{table id: its unique keys (constraints and unique indexes) over several columns that can hold NULL, in words}."""
    from app.migration.prepared_target import oracle_tables_by_schema

    found = {}
    for obj in objects:
        if obj.type is not ObjectType.TABLE:
            continue
        for (schema, name), table in oracle_tables_by_schema([obj.source_code]).items():
            never_null = {c.name for c in table.columns.values() if c.not_null} | set(table.primary_key)
            keys = {key: [c for c in key if c not in never_null] for key in sorted(table.unique) if len(key) > 1}
            said = [f"unique key ({', '.join(key)}) can hold NULL in {', '.join(nullable)}" for key, nullable in keys.items() if nullable]
            if said:
                found[make_object_id("table", name, schema=schema)] = " and its ".join(said)
    return found


def own_reason(keys: str) -> str:
    return f"{SIGN_OFF}its {keys}: {_DIFFERENCE}"


def dependant_reason(roots: Iterable[str], keys: Mapping[str, str]) -> str:
    roots = sorted(roots)
    more = f"; and {len(roots) - 3} more" if len(roots) > 3 else ""
    return (f"{SIGN_OFF}it depends on a table that can accept rows in PostgreSQL that Oracle refuses: "
            + "; ".join(f"{r}, whose {keys[r]}" for r in roots[:3]) + f"{more}. {_DIFFERENCE}")
