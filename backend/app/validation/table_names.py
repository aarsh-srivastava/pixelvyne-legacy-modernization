"""How the test harness names a table, on each engine (multi-schema uploads, 16 Dec).

A table's **key** is its name for a table of the upload schema (``employees``), as before, and
``schema.name`` with its Oracle schema for any other (``hr.employees``). Test generation, fixture
rows, the data sample, the watched tables and their diffs all use keys, so two tables of the same
name in two schemas never share a sample, a fixture row or a snapshot.

On Oracle a key is written as it reads (``HR.EMPLOYEES``); on PostgreSQL its schema is the one the
run's schema map gives (``hr_target.employees``). A key of an unmapped schema has no PostgreSQL
table: asking for one raises LookupError, since objects using it go to review and are never tested.
Every part is checked as a plain identifier before it is written into SQL.
"""

from __future__ import annotations

from app.validation.table_diff import check_identifier


def _upload() -> str:
    from app.schema.schema_map import upload_schema

    return upload_schema()


def table_key(schema: str, name: str) -> str:
    """The key of table ``schema.name`` (lower case)."""
    schema, name = schema.lower(), name.lower()
    return name if schema == _upload() else f"{schema}.{name}"


def key_of_object(object_id: str) -> str:
    from app.contracts.object_ids import parse_object_id

    ref = parse_object_id(object_id)
    return table_key(ref.schema, ref.name)


def key_of_reference(reference: str) -> str:
    """The key of a table as an upload-schema object writes it (IRObject.reads_tables / writes_tables):
    ``employees`` and ``legacy.employees`` are ``employees``; ``hr.employees`` stays ``hr.employees``."""
    from app.schema.schema_map import quoted_lookalike

    raw = [p.strip() for p in reference.split(".")]
    if len(raw) >= 2 and quoted_lookalike(raw[-2]):
        return reference.strip()      # "Hr".emp is not hr.emp (F1): a key no table has, and check_key refuses it
    parts = [p.strip('"').lower() for p in raw]
    return table_key(parts[-2], parts[-1]) if len(parts) >= 2 else parts[-1]


def split_key(key: str) -> tuple[str | None, str]:
    """(Oracle schema or None for the upload schema, table name), every part checked."""
    parts = key.split(".")
    if not 1 <= len(parts) <= 2:
        raise ValueError(f"Unsafe table name: {key!r}")
    for part in parts:
        check_identifier(part)
    return (parts[0].lower(), parts[1].lower()) if len(parts) == 2 else (None, parts[0].lower())


def check_key(key: str) -> str:
    split_key(key)
    return key


def oracle_table(key: str) -> str:
    """The table as Oracle SQL names it: ``EMPLOYEES`` or ``HR.EMPLOYEES``."""
    schema, name = split_key(key)
    return f"{schema.upper()}.{name.upper()}" if schema else name.upper()


def postgres_place(key: str) -> tuple[str | None, str]:
    """(PostgreSQL schema or None for the search path, table name), through the schema map in force."""
    from app.schema.active import active_schema_map
    from app.schema.schema_map import target_for

    schema, name = split_key(key)
    if schema is None:
        return None, name
    target = target_for(active_schema_map(), schema)
    if target is None:
        raise LookupError(f"table {key}: Oracle schema {schema} is not in the project's schema map")
    return check_identifier(target), name


def postgres_text(key: str) -> str:
    """``employees`` or ``hr_target.employees``: for a ``::regclass`` argument."""
    schema, name = postgres_place(key)
    return f"{schema}.{name}" if schema else name


def postgres_identifier(key: str):
    """The psycopg sql.Identifier of the table."""
    from psycopg import sql

    schema, name = postgres_place(key)
    return sql.Identifier(schema, name) if schema else sql.Identifier(name)
