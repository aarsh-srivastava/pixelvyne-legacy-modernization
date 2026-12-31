"""Tables and sequences in PostgreSQL against Oracle's own data dictionary.

The planner (ddl.py) and the prepared-target check read the uploaded DDL with the same reader, so a key
that reader loses is missing from the plan and from the check. This compares the two databases' own
catalogues instead and uses neither the DDL nor its reader, nor the converter's type rules: the few rules
it needs are written out here.

Every function returns the differences in words; no differences means the same structure. Whatever has no
rule here is a difference, never skipped. Two things do not change which rows a table accepts and are not
compared: names of constraints, and indexes that are not unique.
"""

from __future__ import annotations

import re

from app.contracts import parse_object_id
from app.schema.oracle_catalog import CatalogColumn, CatalogTable, OracleCatalog

BIGINT_MAX = 2**63 - 1
_DELETE_RULES = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
_STRING = re.compile(r"'(?:[^']|'')*'")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
#: A cast without a length or precision, which changes nothing. One with it can cut or round the value.
_CAST = re.compile(r"::(?:character varying|numeric|text)$")
#: How PostgreSQL prints the default -5
_NEGATIVE = re.compile(r"'(-\d+(?:\.\d+)?)'::(?:integer|bigint|numeric)")


def expected_type(column: CatalogColumn) -> str | None:
    """The PostgreSQL type, as format_type prints it, that holds exactly the column's values; None: no rule.

    VARCHAR2(n BYTE) maps to varchar(n), which counts characters: byte_lengths() names those columns."""
    if column.data_type == "DATE":
        return "timestamp(0) without time zone"
    if column.data_type == "VARCHAR2" and column.char_length > 0:
        return f"character varying({column.char_length})"
    if column.data_type == "NUMBER":
        if column.precision is None and column.scale is None:
            return "numeric"
        if column.precision is not None and 0 <= (column.scale or 0) <= column.precision:
            return f"numeric({column.precision},{column.scale or 0})"
    return None


def oracle_type(column: CatalogColumn) -> str:
    if column.data_type == "NUMBER" and (column.precision is not None or column.scale is not None):
        return f"NUMBER({'*' if column.precision is None else column.precision},{column.scale})"
    if column.char_length:
        return f"{column.data_type}({column.char_length} {'CHAR' if column.char_used == 'C' else 'BYTE'})"
    return column.data_type


def byte_lengths(table: CatalogTable) -> list[str]:
    """The columns whose length counts bytes in Oracle and characters in PostgreSQL, which therefore
    accepts some longer text with multi-byte characters."""
    return [c.name.lower() for c in table.columns if c.data_type == "VARCHAR2" and c.char_used != "C"]


def unsupported(table: CatalogTable) -> list[str]:
    """Why the table cannot be created in PostgreSQL with the same rules, from Oracle's side alone."""
    found = [f"it is a table of kind: {', '.join(table.unusual)}"] if table.unusual else []
    if table.name != table.name.upper():
        found.append(f'"{table.name}" is a quoted, case-sensitive name')
    if not table.columns:
        found.append("Oracle lists no columns for it")
    for column in table.columns:
        if column.name != column.name.upper():
            found.append(f'column "{column.name}" has a quoted, case-sensitive name')
        if column.unusual:
            found.append(f"column {column.name.lower()} is unusual in Oracle: {', '.join(column.unusual)}")
        if expected_type(column) is None:
            found.append(f"column {column.name.lower()}: no rule for Oracle type {oracle_type(column)}")
        if not _default(column)[1]:
            found.append(f"column {column.name.lower()}: no rule for the default {column.default}")
    nullable = {c.name for c in table.columns if c.nullable}
    for constraint in table.constraints:
        if _is_not_null(constraint, nullable):
            continue
        if constraint.unusual:
            found.append(f"constraint {constraint.name} is {', '.join(constraint.unusual)} in Oracle")
        if constraint.kind == "C":
            found.append(f"no rule for the CHECK constraint {constraint.name}: {constraint.condition}")
        elif constraint.kind not in ("P", "U", "R"):
            found.append(f"no rule for constraint {constraint.name} of kind {constraint.kind}")
        elif not constraint.columns or (constraint.kind == "R" and not constraint.ref_columns):
            found.append(f"Oracle does not show the columns of constraint {constraint.name}")
        elif constraint.kind == "U" and len(constraint.columns) > 1 and nullable & set(constraint.columns):
            # Oracle refuses a second (1, NULL); PostgreSQL accepts it, or with NULLS NOT DISTINCT refuses
            # a second (NULL, NULL), which Oracle accepts.
            found.append(f"unique key ({_names(constraint.columns)}) has a column that allows NULL: Oracle and "
                         "PostgreSQL disagree on which rows are duplicates")
    found += [f"no rule for the unique index {name}" for name in table.unique_indexes]
    return found


def table_differences(pg, table: CatalogTable, owner: str, places: dict[str, tuple[str, str]]) -> list[str]:
    """Every difference between Oracle's ``table`` and the PostgreSQL table it became.

    ``places``: Oracle table name -> (PostgreSQL schema, name), for every migrated table."""
    found = unsupported(table)
    schema, name = places[table.name]
    row = pg.execute(
        "SELECT c.oid, c.relkind = 'r' AND c.relpersistence = 'p', c.relrowsecurity, "
        "       EXISTS (SELECT FROM pg_inherits i WHERE c.oid IN (i.inhrelid, i.inhparent)), "
        "       EXISTS (SELECT FROM pg_rewrite w WHERE w.ev_class = c.oid) "
        "  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        " WHERE n.nspname = %s AND c.relname = %s", (schema, name)).fetchone()
    if row is None:
        return [*found, f"{schema}.{name} does not exist in PostgreSQL"]
    oid, ordinary, row_security, inherits, rules = row
    if not ordinary or row_security or inherits or rules:
        found.append(f"{schema}.{name} is not an ordinary table (kind, inheritance, row security or rules)")
    return (found + _column_differences(pg, oid, table) + _key_differences(pg, oid, table, owner, places))


def _column_differences(pg, oid: int, table: CatalogTable) -> list[str]:
    rows = pg.execute(
        "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, pg_get_expr(d.adbin, d.adrelid), "
        "       a.attidentity <> '' OR a.attgenerated <> '', "
        "       a.attcollation <> (SELECT t.typcollation FROM pg_type t WHERE t.oid = a.atttypid) "
        "  FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
        " WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum", (oid,)).fetchall()
    oracle_names, target_names = [c.name.lower() for c in table.columns], [r[0] for r in rows]
    if oracle_names != target_names:
        return [f"the columns are ({', '.join(target_names)}), but Oracle has ({', '.join(oracle_names)})"]
    found = []
    for column, (name, pg_type, not_null, default, generated, collated) in zip(table.columns, rows, strict=True):
        expected = expected_type(column)
        if expected is not None and pg_type != expected:
            found.append(f"{name} is {pg_type}, but Oracle's {oracle_type(column)} needs {expected}")
        if not_null == column.nullable:
            found.append(f"{name} {'refuses' if not_null else 'allows'} NULL, but Oracle "
                         f"{'allows' if not_null else 'refuses'} it")
        if generated:
            found.append(f"{name} is an identity or generated column, which it is not in Oracle")
        if collated:
            found.append(f"{name} has its own collation, which it does not have in Oracle")
        wanted, known = _default(column)
        if known and _target_literal(default) != (wanted, True):
            found.append(f"{name} has default {default or 'none'}, but Oracle has {column.default or 'none'}")
    return found


def _key_differences(pg, oid: int, table: CatalogTable, owner: str, places: dict[str, tuple[str, str]]) -> list[str]:
    found, expected = [], []
    for constraint in table.constraints:
        if constraint.kind in ("P", "U"):
            expected.append((constraint.kind, _lower(constraint.columns)))
        elif constraint.kind == "R":
            place = places.get(constraint.ref_table) if constraint.ref_owner == owner else None
            if place is None:
                found.append(f"foreign key ({_names(constraint.columns)}) references "
                             f"{constraint.ref_owner}.{constraint.ref_table}, which is not migrated")
                continue
            expected.append(("R", _lower(constraint.columns), place, _lower(constraint.ref_columns),
                             constraint.delete_rule))
    actual = []
    rows = pg.execute(
        "SELECT c.conname, c.contype, c.convalidated AND NOT c.condeferrable, c.confdeltype, "
        "       c.confupdtype IN (' ', 'a') AND c.confmatchtype IN (' ', 's') AND c.confdelsetcols IS NULL "
        "       AND NOT EXISTS (SELECT FROM pg_trigger t WHERE t.tgconstraint = c.oid AND t.tgenabled <> 'O') "
        "       AND NOT EXISTS (SELECT FROM pg_index x WHERE x.indexrelid = c.conindid "
        "                        AND NOT (x.indisvalid AND x.indisready AND x.indislive)), rn.nspname, r.relname, "
        "       ARRAY(SELECT a.attname::text FROM unnest(c.conkey) WITH ORDINALITY k(n, o) "
        "              JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.n ORDER BY k.o), "
        "       ARRAY(SELECT a.attname::text FROM unnest(c.confkey) WITH ORDINALITY k(n, o) "
        "              JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.n ORDER BY k.o), "
        "       COALESCE((SELECT x.indnullsnotdistinct FROM pg_index x WHERE x.indexrelid = c.conindid "
        "                  AND c.contype IN ('p', 'u')), false) "
        "  FROM pg_constraint c LEFT JOIN pg_class r ON r.oid = c.confrelid "
        "  LEFT JOIN pg_namespace rn ON rn.oid = r.relnamespace WHERE c.conrelid = %s ORDER BY c.conname",
        (oid,)).fetchall()
    for (name, kind, enforced, on_delete, plain, ref_schema, ref_name, columns, ref_columns, not_distinct) in rows:
        if kind not in ("p", "u", "f"):
            found.append(f"PostgreSQL has a constraint {name} that Oracle does not have")
            continue
        if not enforced or not plain or not_distinct:
            found.append(f"constraint {name} is not validated, is deferrable, is switched off, or has "
                         "options Oracle's key does not have")
        if kind == "f":
            actual.append(("R", tuple(columns), (ref_schema, ref_name), tuple(ref_columns), _DELETE_RULES[on_delete]))
        else:
            actual.append((kind.upper(), tuple(columns)))
    remaining = list(actual)
    for key in expected:
        if key in remaining:
            remaining.remove(key)
        else:
            found.append(f"Oracle's {_describe(key)} is missing")
    found += [f"PostgreSQL has a {_describe(key)} that Oracle does not have" for key in remaining]
    extra = pg.execute(
        "SELECT i.relname FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid WHERE x.indrelid = %s "
        "AND x.indisunique AND NOT EXISTS (SELECT FROM pg_constraint c WHERE c.conindid = x.indexrelid "
        "AND c.conrelid = x.indrelid AND c.contype IN ('p', 'u')) ORDER BY 1", (oid,)).fetchall()
    found += [f"PostgreSQL has a unique index {name} that Oracle does not have" for (name,) in extra]
    triggers = pg.execute("SELECT tgname FROM pg_trigger WHERE tgrelid = %s AND NOT tgisinternal ORDER BY 1",
                          (oid,)).fetchall()
    return found + [f"trigger {name} is already on it, before any code was converted" for (name,) in triggers]


def sequence_differences(pg, catalog: OracleCatalog, name: str, place: tuple[str, str]) -> list[str]:
    """Every difference between Oracle's sequence and PostgreSQL's, with the next number it will give."""
    sequence = catalog.sequences[name]
    found = [f"it is unusual in Oracle: {', '.join(sequence.unusual)}"] if sequence.unusual else []
    if name != name.upper():
        found.append(f'"{name}" is a quoted, case-sensitive name')
    if sequence.increment_by <= 0 or sequence.cycle:
        found.append("no rule for a descending or cycling sequence")
    row = pg.execute(
        "SELECT s.seqtypid = 'int8'::regtype, s.seqincrement, s.seqmin, s.seqmax, s.seqcycle, c.oid::regclass::text "
        "  FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        " WHERE n.nspname = %s AND c.relname = %s", place).fetchone()
    if row is None:
        return [*found, f"{place[0]}.{place[1]} does not exist in PostgreSQL"]
    bigint, increment, low, high, cycle, regclass = row
    last_value, is_called = pg.execute(f"SELECT last_value, is_called FROM {regclass}").fetchone()
    # Oracle's default maximum (28 nines) is beyond bigint, PostgreSQL's largest sequence.
    expected = {"INCREMENT BY": sequence.increment_by, "MINVALUE": sequence.min_value,
                "MAXVALUE": min(sequence.max_value, BIGINT_MAX), "CYCLE": sequence.cycle,
                "the next number": sequence.last_number}
    actual = {"INCREMENT BY": increment, "MINVALUE": low, "MAXVALUE": high, "CYCLE": cycle,
              "the next number": last_value + increment if is_called else last_value}
    if not bigint:
        found.append("it is not a bigint sequence")
    return found + [f"{option} is {actual[option]}, but Oracle's is {value}" for option, value in expected.items()
                    if actual[option] != value]


#: How Oracle names each kind of object that the parser gives an object_id of its own.
_KINDS = {"TABLE": "table", "SEQUENCE": "sequence", "VIEW": "view", "FUNCTION": "function",
          "PROCEDURE": "procedure", "PACKAGE": "package", "TRIGGER": "trigger"}


def inventory_differences(catalog: OracleCatalog, object_ids) -> list[str]:
    """What the connected schema and the upload do not both hold, and what Oracle itself cannot run.

    ``object_ids``: everything the parser found. Objects of other schemas are not looked at: the caller refuses
    an upload that has any."""
    refs = [ref for ref in map(parse_object_id, object_ids) if ref.schema == catalog.owner.lower()]
    uploaded = {(ref.kind, ref.name) for ref in refs if ref.package is None}
    with_members = {ref.package for ref in refs if ref.package is not None}
    packages = {name for kind, name in catalog.objects if kind == "PACKAGE"}
    found, in_oracle = [], set()
    for kind, name in sorted(catalog.objects):
        if kind == "PACKAGE BODY" and name in packages:
            continue                                  # one object with its package
        key = (_KINDS.get(kind), name.lower())
        in_oracle.add(key)
        if name != name.upper() or key not in uploaded:
            found.append(f"Oracle has {kind.lower()} {name}, which is not in the upload")
    found += [f"the upload has {kind} {name}, which Oracle does not have" for kind, name in sorted(uploaded - in_oracle)]
    bodies = {name.lower() for kind, name in catalog.objects if kind == "PACKAGE BODY"}
    found += [f"package {name.lower()} has no body in Oracle, but the upload has one" for name in sorted(packages)
              if name.lower() in with_members - bodies]
    found += [f"table {name.lower()} is of a kind that Oracle's list of tables leaves out (an object table?)"
              for kind, name in sorted(catalog.objects) if kind == "TABLE" and name not in catalog.tables]
    found += [f"trigger {name.lower()} is disabled in Oracle" for name in catalog.disabled_triggers]
    found += [f"row policy {policy}: it can hide rows from the copy and from the check" for policy in catalog.policies]
    return found + [f"{name} is not valid in Oracle" for name in catalog.invalid]


def _is_not_null(constraint, nullable: set[str]) -> bool:
    """Whether a CHECK is only how Oracle keeps an enforced NOT NULL, which the column shows itself."""
    return (constraint.kind == "C" and not constraint.unusual and len(constraint.columns) == 1
            and constraint.columns[0] not in nullable
            and constraint.condition == f'"{constraint.columns[0]}" IS NOT NULL')


def _literal(expression: str | None) -> tuple[str | None, bool]:
    """(the default's value, True) for none, NULL, a string or a number; (None, False) for anything else."""
    text = (expression or "").strip()
    if not text or text.upper() == "NULL" or text == "''":      # '' is NULL in Oracle
        return None, True
    if _STRING.fullmatch(text):
        return text, True
    if text.startswith("(") and text.endswith(")"):             # PostgreSQL prints a negative number as (-1)
        text = text[1:-1]
    return (text, True) if _NUMBER.fullmatch(text) else (None, False)


def _default(column: CatalogColumn) -> tuple[str | None, bool]:
    """The same for an Oracle column. A value of another type has no rule, because Oracle converts it when it
    is used: 5.0 in a VARCHAR2 column becomes '5', and a text in a DATE column depends on the session."""
    value, known = _literal(column.default)
    if value is not None and value.startswith("'") is not (column.data_type == "VARCHAR2"):
        return None, False
    return value, known


def _target_literal(expression: str | None) -> tuple[str | None, bool]:
    """The same for a default as PostgreSQL prints it, where '' is an empty string and not NULL."""
    if negative := _NEGATIVE.fullmatch(expression or ""):
        return negative.group(1), True
    text = _CAST.sub("", expression or "")
    return (text, True) if text == "''" else _literal(text)


def _lower(names) -> tuple[str, ...]:
    return tuple(n.lower() for n in names)


def _names(names) -> str:
    return ", ".join(_lower(names))


def _describe(key: tuple) -> str:
    kind, columns = key[0], ", ".join(key[1])
    if kind == "R":
        return f"foreign key ({columns}) to {'.'.join(key[2])} ({', '.join(key[3])}) on delete {key[4]}"
    return f"{'primary' if kind == 'P' else 'unique'} key ({columns})"
