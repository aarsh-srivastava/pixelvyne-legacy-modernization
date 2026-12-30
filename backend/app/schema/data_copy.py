"""The rows of one table from Oracle to PostgreSQL, and the proof that both hold the same rows.

``copy_rows`` moves the values. ``oracle_fingerprint`` and ``target_fingerprint`` then read the table
again on each side, with new queries in which each database writes its numbers and dates as text itself.
The copied values are not used for the check, so a value the copy changed (a digit lost by a driver, a
number rounded or blanks cut by PostgreSQL) shows as a difference.

A fingerprint is the number of rows and the SHA-256 of the sorted SHA-256 of every row. It does not depend
on the order of the rows, so it needs no key, and rows that occur twice count twice.

The caller owns both transactions: Oracle's must be READ ONLY, so that every table and both reads of it
show the same moment, and PostgreSQL's is committed only when the fingerprints match.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Context, Decimal, Inexact

from app.schema.oracle_catalog import CatalogColumn, CatalogTable
from app.schema.structure_check import expected_type, oracle_type

BATCH = 1_000
#: Oracle's character set for which every character has the same meaning in PostgreSQL's UTF8.
CHARACTER_SET = "AL32UTF8"
#: More digits than any Oracle NUMBER has. A longer number raises Inexact instead of being rounded.
_EXACT = Context(prec=400, traps=[Inexact])


class CopyRefused(ValueError):
    """The rows cannot be copied exactly. The message names the table and column, never a value."""


@dataclass(frozen=True)
class Fingerprint:
    rows: int
    checksum: str


def start_read_only(conn) -> None:
    """One read-only view of Oracle for everything read until the next commit or rollback."""
    conn.rollback()
    conn.autocommit = False            # with it, the first statement would end the transaction
    conn.cursor().execute("SET TRANSACTION READ ONLY")


def copy_problems(table: CatalogTable, character_set: str) -> list[str]:
    """Why this table's rows cannot be copied and compared exactly; empty when they can."""
    found = [f"column {c.name.lower()}: no rule to copy Oracle type {oracle_type(c)}"
             for c in table.columns if expected_type(c) is None]
    if character_set != CHARACTER_SET:
        found.append(f"Oracle's character set is {character_set}, not {CHARACTER_SET}")
    return found


def copy_rows(oracle_cursor, pg, table: CatalogTable, place: tuple[str, str]) -> int:
    """Copy every row; the number of rows sent. ``place``: the PostgreSQL (schema, name).

    Raises CopyRefused when PostgreSQL refuses a row, without PostgreSQL's own error: its text quotes the row."""
    from psycopg import Error, sql

    names = [c.name for c in table.columns]
    oracle_cursor.outputtypehandler = _exact_numbers
    oracle_cursor.arraysize = BATCH
    oracle_cursor.execute(f"SELECT {', '.join(map(_quoted, names))} FROM {_quoted(table.name)}")
    target = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(*place), sql.SQL(", ").join(sql.Identifier(n.lower()) for n in names))
    sent, refused = 0, None
    try:
        with pg.cursor() as cursor, cursor.copy(target) as copy:
            for row in _batches(oracle_cursor):
                copy.write_row([_checked(table, column, value) for column, value in zip(table.columns, row, strict=True)])
                sent += 1
    except Error as exc:
        rule = f", constraint {exc.diag.constraint_name}" if exc.diag.constraint_name else ""
        refused = f"{type(exc).__name__}, SQLSTATE {exc.sqlstate or 'none'}{rule}"
    if refused:       # raised here, not above, so that the error with the row is not kept as its context
        raise CopyRefused(f"table {table.name.lower()}: PostgreSQL refused the rows ({refused})")
    return sent


def oracle_fingerprint(cursor, table: CatalogTable) -> Fingerprint:
    cursor.arraysize = BATCH
    cursor.execute(f"SELECT {', '.join(map(_oracle_text, table.columns))} FROM {_quoted(table.name)}")
    return _fingerprint(table.columns, _batches(cursor))


def target_fingerprint(pg, table: CatalogTable, place: tuple[str, str]) -> Fingerprint:
    from psycopg import sql

    query = sql.SQL("SELECT {} FROM {}").format(
        sql.SQL(", ").join(map(_target_text, table.columns)), sql.Identifier(*place))
    with pg.cursor(name="pv_fingerprint") as cursor:      # a server-side cursor: never the whole table in memory
        cursor.itersize = BATCH
        cursor.execute(query)
        return _fingerprint(table.columns, cursor)


# ------------------------------------------------------------------ the values

def _checked(table: CatalogTable, column: CatalogColumn, value: object) -> object:
    """The value, if the driver gave what the type says; a float or an empty string is not exact."""
    wanted = {"NUMBER": Decimal, "DATE": dt.datetime, "VARCHAR2": str}[column.data_type]
    if value is None or (type(value) is wanted and value != ""):
        return value
    raise CopyRefused(f"table {table.name.lower()}, column {column.name.lower()}: a value was read as "
                      f"{type(value).__name__}{' (empty)' if value == '' else ''}, so it cannot be copied exactly")


def _exact_numbers(cursor, metadata):
    import oracledb

    if metadata.type_code is oracledb.DB_TYPE_NUMBER:
        return cursor.var(Decimal, arraysize=cursor.arraysize)
    return None


def _oracle_text(column: CatalogColumn) -> str:
    name = _quoted(column.name)
    if column.data_type == "NUMBER":
        return f"TO_CHAR({name}, 'TM9', 'NLS_NUMERIC_CHARACTERS=''.,''')"
    if column.data_type == "DATE":
        return f"TO_CHAR({name}, 'SYYYY-MM-DD HH24:MI:SS')"
    return name


def _target_text(column: CatalogColumn):
    from psycopg import sql

    name = sql.Identifier(column.name.lower())
    if column.data_type == "DATE":
        # Every digit PostgreSQL keeps: a fraction of a second would be a difference.
        return sql.SQL("CASE WHEN date_part('microseconds', {0})::int8 % 1000000 = 0 AND {0} >= '0001-01-01' "
                       "THEN to_char({0}, 'YYYY-MM-DD HH24:MI:SS') ELSE 'not exact ' || {0}::text END").format(name)
    return sql.SQL("{}::text").format(name)


def _quoted(name: str) -> str:
    if '"' in name or "\0" in name:
        raise CopyRefused(f"the name {name!r} cannot be quoted for Oracle")
    return f'"{name}"'


def _batches(cursor) -> Iterator[tuple]:
    while rows := cursor.fetchmany(BATCH):
        yield from rows


def _fingerprint(columns: tuple[CatalogColumn, ...], rows: Iterable[tuple]) -> Fingerprint:
    digests = []
    for row in rows:
        digest = hashlib.sha256()
        for column, text in zip(columns, row, strict=True):
            if text is None:
                digest.update(b"N")                       # NULL is not a text, not even an empty one
                continue
            if column.data_type == "NUMBER":
                text = _plain_number(text)
            elif column.data_type == "DATE":
                text = text.removeprefix(" ")            # Oracle's place for the sign of the year
            data = text.encode("utf-8")
            digest.update(b"V%d:" % len(data))            # the length keeps ('ab', 'c') apart from ('a', 'bc')
            digest.update(data)
        digests.append(digest.digest())
    total = hashlib.sha256()
    for digest in sorted(digests):
        total.update(digest)
    return Fingerprint(rows=len(digests), checksum=total.hexdigest())


def _plain_number(text: str) -> str:
    """One spelling for each number: Oracle writes .5 and 100, PostgreSQL 0.50 and 100.00."""
    number = Decimal(text)                                # exact, whatever the number of digits
    if not number.is_finite():
        raise CopyRefused("a number is not finite")
    try:
        return "0" if number == 0 else format(_EXACT.normalize(number), "f")
    except Inexact:
        raise CopyRefused(f"a number has more than {_EXACT.prec} digits") from None
