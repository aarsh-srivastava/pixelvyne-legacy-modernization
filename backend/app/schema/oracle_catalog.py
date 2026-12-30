"""What a live Oracle schema really holds, from Oracle's own data dictionary.

``read_oracle_catalog`` only SELECTs from the USER_* views of the connected schema. It does not use the
uploaded DDL or its reader, so it can show what that reader lost (a key added by ALTER TABLE, say).

Nothing is left out quietly: what the check in structure_check.py has no rule for (a virtual column, a
temporary table, a disabled key) is kept as it is and becomes a difference there. Names keep Oracle's
case: an upper-case name is an ordinary one, any other was declared with quotes.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.orchestration.source_guard import MARKER_TABLE


@dataclass(frozen=True)
class CatalogColumn:
    name: str
    data_type: str                       # "NUMBER", "VARCHAR2", "DATE", "TIMESTAMP(6)", ...
    precision: int | None = None
    scale: int | None = None
    char_length: int = 0
    char_used: str | None = None         # "B": the length counts bytes; "C": characters
    nullable: bool = True
    default: str | None = None           # the expression as Oracle keeps it
    unusual: tuple[str, ...] = ()        # "virtual", "identity", "hidden", "default on null", ...


@dataclass(frozen=True)
class CatalogConstraint:
    name: str
    kind: str                            # P, U, R, C, or another code of USER_CONSTRAINTS
    columns: tuple[str, ...] = ()
    condition: str | None = None         # C only
    ref_owner: str | None = None         # R only
    ref_table: str | None = None
    ref_columns: tuple[str, ...] = ()
    delete_rule: str | None = None
    unusual: tuple[str, ...] = ()        # "disabled", "not validated", "deferrable"


@dataclass(frozen=True)
class CatalogTable:
    name: str
    columns: tuple[CatalogColumn, ...] = ()
    constraints: tuple[CatalogConstraint, ...] = ()
    unique_indexes: tuple[str, ...] = ()     # unique indexes that no key uses
    unusual: tuple[str, ...] = ()            # "temporary", "partitioned", ...


@dataclass(frozen=True)
class CatalogSequence:
    name: str
    min_value: int
    max_value: int
    increment_by: int
    cycle: bool
    #: Above every number Oracle has given out (with a cache, the first one not in the cache).
    last_number: int
    unusual: tuple[str, ...] = ()


@dataclass(frozen=True)
class OracleCatalog:
    owner: str
    character_set: str
    tables: dict[str, CatalogTable] = field(default_factory=dict)
    sequences: dict[str, CatalogSequence] = field(default_factory=dict)
    #: Every (type, name) of the schema that a migration has to account for, the marker table aside.
    objects: frozenset[tuple[str, str]] = frozenset()
    invalid: tuple[str, ...] = ()        # "FUNCTION X": Oracle cannot run it
    disabled_triggers: tuple[str, ...] = ()
    policies: tuple[str, ...] = ()       # "P on T": a row policy, which can hide rows from every query of ours


_TABLES = """
SELECT table_name, temporary, partitioned, nested, iot_type, external FROM user_tables
 WHERE dropped = 'NO' ORDER BY table_name"""
_COLUMNS = """
SELECT table_name, column_name, data_type, data_type_owner, data_precision, data_scale, char_length, char_used,
       nullable, data_default, virtual_column, hidden_column, identity_column, default_on_null,
       collation
  FROM user_tab_cols ORDER BY table_name, internal_column_id"""
_CONSTRAINTS = """
SELECT c.table_name, c.constraint_name, c.constraint_type, c.search_condition_vc, c.r_owner, r.table_name,
       c.r_constraint_name, c.delete_rule, c.status, c.validated, c.deferrable, c.index_name
  FROM user_constraints c
  LEFT JOIN all_constraints r ON r.owner = c.r_owner AND r.constraint_name = c.r_constraint_name
 ORDER BY c.table_name, c.constraint_name"""
_KEY_COLUMNS = """
SELECT owner, constraint_name, column_name FROM all_cons_columns
 WHERE owner = USER OR (owner, constraint_name) IN (SELECT r_owner, r_constraint_name FROM user_constraints)
 ORDER BY owner, constraint_name, position"""
_UNIQUE_INDEXES = """
SELECT table_name, index_name FROM user_indexes WHERE uniqueness = 'UNIQUE' AND index_type <> 'LOB'
 ORDER BY table_name, index_name"""
_SEQUENCES = """
SELECT sequence_name, min_value, max_value, increment_by, cycle_flag, last_number, scale_flag, session_flag
  FROM user_sequences ORDER BY sequence_name"""
_TRIGGERS = "SELECT trigger_name, status FROM user_triggers ORDER BY trigger_name"
_POLICIES = "SELECT policy_name, object_name FROM user_policies ORDER BY object_name, policy_name"
#: Indexes and large-object storage belong to a table; every other kind has to be accounted for.
_OBJECTS = """
SELECT object_type, object_name, status FROM user_objects
 WHERE object_type NOT IN ('INDEX', 'LOB', 'TABLE PARTITION', 'INDEX PARTITION') AND object_name NOT LIKE 'BIN$%'
 ORDER BY object_type, object_name"""


def _flags(*pairs: tuple[str, bool]) -> tuple[str, ...]:
    return tuple(name for name, present in pairs if present)


def _rows(cursor, query: str) -> list[tuple]:
    cursor.execute(query)
    return cursor.fetchall()


def _whole(value) -> int | None:
    return None if value is None else int(value)


def read_oracle_catalog(cursor) -> OracleCatalog:
    """The connected schema, without the throwaway-copy marker table."""
    [(owner, character_set)] = _rows(
        cursor, "SELECT USER, value FROM nls_database_parameters WHERE parameter = 'NLS_CHARACTERSET'")

    columns: dict[str, list[CatalogColumn]] = {}
    for (table, name, data_type, type_owner, precision, scale, length, used, nullable, default, virtual, hidden,
         identity, on_null, collation) in _rows(cursor, _COLUMNS):
        columns.setdefault(table, []).append(CatalogColumn(
            name=name, data_type=f"{type_owner}.{data_type}" if type_owner else data_type,
            precision=_whole(precision), scale=_whole(scale), char_length=int(length or 0), char_used=used,
            nullable=nullable == "Y", default=default.strip() if default is not None else None,
            unusual=_flags(("virtual", virtual == "YES"), ("hidden", hidden == "YES"),
                           ("identity", identity == "YES"), ("default on null", on_null == "YES"),
                           ("own collation", collation not in (None, "USING_NLS_COMP")))))

    key_columns: dict[tuple[str, str], list[str]] = {}
    for key_owner, constraint, column in _rows(cursor, _KEY_COLUMNS):
        key_columns.setdefault((key_owner, constraint), []).append(column)
    constraints: dict[str, list[CatalogConstraint]] = {}
    key_indexes = set()
    for (table, name, kind, condition, ref_owner, ref_table, ref_name, delete_rule, status, validated, deferrable,
         index) in _rows(cursor, _CONSTRAINTS):
        key_indexes.add(index)
        constraints.setdefault(table, []).append(CatalogConstraint(
            name=name, kind=kind, columns=tuple(key_columns.get((owner, name), ())), condition=condition,
            ref_owner=ref_owner, ref_table=ref_table, ref_columns=tuple(key_columns.get((ref_owner, ref_name), ())),
            delete_rule=delete_rule,
            unusual=_flags(("disabled", status != "ENABLED"), ("not validated", validated != "VALIDATED"),
                           ("deferrable", deferrable != "NOT DEFERRABLE"))))

    indexes: dict[str, list[str]] = {}
    for table, index in _rows(cursor, _UNIQUE_INDEXES):
        if index not in key_indexes:
            indexes.setdefault(table, []).append(index)

    tables = {}
    for name, temporary, partitioned, nested, iot_type, external in _rows(cursor, _TABLES):
        if name != MARKER_TABLE:
            tables[name] = CatalogTable(
                name=name, columns=tuple(columns.get(name, ())), constraints=tuple(constraints.get(name, ())),
                unique_indexes=tuple(indexes.get(name, ())),
                unusual=_flags(("temporary", temporary != "N"), ("partitioned", partitioned != "NO"),
                               ("nested", nested != "NO"), ("index-organised", iot_type is not None),
                               ("external", external != "NO")))

    sequences = {
        name: CatalogSequence(name=name, min_value=int(low), max_value=int(high), increment_by=int(step),
                              cycle=cycle == "Y", last_number=int(last),
                              unusual=_flags(("scalable", scale == "Y"), ("session", session == "Y")))
        for name, low, high, step, cycle, last, scale, session in _rows(cursor, _SEQUENCES)}

    found = [(kind, name, status) for kind, name, status in _rows(cursor, _OBJECTS)
             if (kind, name) != ("TABLE", MARKER_TABLE)]
    return OracleCatalog(owner=owner, character_set=character_set, tables=tables, sequences=sequences,
                         objects=frozenset((kind, name) for kind, name, _ in found),
                         invalid=tuple(f"{kind} {name}" for kind, name, status in found if status != "VALID"),
                         disabled_triggers=tuple(n for n, status in _rows(cursor, _TRIGGERS) if status != "ENABLED"),
                         policies=tuple(f"{policy} on {table}" for policy, table in _rows(cursor, _POLICIES)))
