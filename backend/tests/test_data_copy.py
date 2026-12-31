"""The copy of one table's rows and the check that both databases hold the same rows.

PostgreSQL is real. Oracle is a stand-in that gives the values as the driver would and, for the check, the
text Oracle writes for them (the formats were seen on a real Oracle 23.26 on 30 Dec 2026: ".5", " 2015-01-12
00:00:00", "1E+125"). A test makes the two disagree to show that the check does not trust the copied values.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from app.schema.data_copy import (
    CopyRefused, Fingerprint, copy_problems, copy_rows, oracle_fingerprint, start_read_only, target_fingerprint,
)
from app.schema.oracle_catalog import CatalogColumn, CatalogTable
from tests.target_pg import admin, scratch_db  # noqa: F401 - fixtures

PAY = CatalogTable("PAY", columns=(
    CatalogColumn("ID", "NUMBER", 6, 0), CatalogColumn("AMOUNT", "NUMBER", 10, 2), CatalogColumn("ANY_NUMBER", "NUMBER"),
    CatalogColumn("NOTE", "VARCHAR2", char_length=20, char_used="B"), CatalogColumn("PAID_ON", "DATE")))
PLACE = ("public", "pay")
#: (as the driver gives it, as Oracle writes it)
ROWS = [
    ((Decimal(1), Decimal("85000.50"), Decimal("0.5"), "Asha", dt.datetime(2015, 1, 12)),
     ("1", "85000.5", ".5", "Asha", " 2015-01-12 00:00:00")),
    ((Decimal(2), Decimal("-100"), Decimal("-0.3333333333333333333333333333333333333333"), None, None),
     ("2", "-100", "-.3333333333333333333333333333333333333333", None, None)),
    ((Decimal(3), None, Decimal("1E+125"), "नेहा\t\\N 'x'\n", dt.datetime(999, 12, 31, 23, 59, 59)),
     ("3", None, "1E+125", "नेहा\t\\N 'x'\n", " 0999-12-31 23:59:59")),
    ((Decimal(4), Decimal(0), Decimal("1.5E-130"), "  blanks  ", dt.datetime(9999, 12, 31)),
     ("4", "0", "1.5E-130", "  blanks  ", " 9999-12-31 00:00:00")),
]


class Oracle:
    """A cursor on a table of ROWS-like pairs."""

    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def execute(self, query):
        self.queries.append(query)
        as_text = "TO_CHAR" in query
        self.left = [written if as_text else value for value, written in self.rows]

    def fetchmany(self, size):
        batch, self.left = self.left[:size], self.left[size:]
        return batch


@pytest.fixture
def pg(admin):  # noqa: F811
    admin.autocommit = False
    admin.execute("CREATE TABLE pay (id numeric(6,0), amount numeric(10,2), any_number numeric, "
                  "note varchar(20), paid_on timestamp(0))")
    yield admin
    admin.rollback()


def _copied(pg, rows=ROWS):
    assert copy_rows(Oracle(rows), pg, PAY, PLACE) == len(rows)
    return oracle_fingerprint(Oracle(rows), PAY), target_fingerprint(pg, PAY, PLACE)


def test_db_every_value_arrives_and_both_sides_agree(pg):
    oracle, target = _copied(pg)
    assert oracle == target and oracle.rows == 4
    assert pg.execute("SELECT note, any_number FROM pay WHERE id = 3").fetchone() == (
        "नेहा\t\\N 'x'\n", Decimal("1E+125"))
    assert pg.execute("SELECT note IS NULL AND paid_on IS NULL FROM pay WHERE id = 2").fetchone()[0]


def test_db_more_rows_than_one_batch(pg):
    rows = [((Decimal(i), None, None, None, None), (str(i), None, None, None, None)) for i in range(2_500)]
    oracle, target = _copied(pg, rows)
    assert oracle == target and target.rows == 2_500


def test_db_an_empty_table_agrees_only_with_an_empty_table(pg):
    oracle, target = _copied(pg, [])
    assert oracle == target and oracle.rows == 0
    pg.execute("INSERT INTO pay VALUES (1)")
    assert target_fingerprint(pg, PAY, PLACE) != oracle


@pytest.mark.parametrize("change", [
    "DELETE FROM pay WHERE id = 1",
    "INSERT INTO pay SELECT * FROM pay WHERE id = 1",
    "UPDATE pay SET amount = 85000.51 WHERE id = 1",
    "UPDATE pay SET any_number = -0.3333333333333333333333333333333333333334 WHERE id = 2",
    "UPDATE pay SET note = '' WHERE id = 2",
    "UPDATE pay SET note = '  blanks ' WHERE id = 4",
    "UPDATE pay SET paid_on = paid_on + interval '1 second' WHERE id = 1",
    "UPDATE pay SET paid_on = 'infinity' WHERE id = 1",
    "UPDATE pay SET paid_on = '0999-12-31 23:59:59 BC' WHERE id = 3",
    "UPDATE pay SET any_number = 'NaN' WHERE id = 1",
])
def test_db_any_difference_in_the_rows_is_seen(pg, change):
    oracle, target = _copied(pg)
    assert oracle == target
    pg.execute(change)
    try:
        assert target_fingerprint(pg, PAY, PLACE) != oracle
    except CopyRefused as refused:
        assert "NaN" in change and "not finite" in str(refused)


def test_db_the_same_rows_with_two_values_swapped_are_different(pg):
    oracle, _ = _copied(pg)
    pg.execute("UPDATE pay SET note = CASE id WHEN 1 THEN '  blanks  ' WHEN 4 THEN 'Asha' ELSE note END")
    changed = target_fingerprint(pg, PAY, PLACE)
    assert changed.rows == oracle.rows and changed.checksum != oracle.checksum


@pytest.mark.parametrize("value, written", [
    (Decimal("1.00"), "1.004"),                 # the driver lost a digit on the way
    (Decimal("1.004"), "1.004"),                # PostgreSQL rounds it to numeric(10,2)
])
def test_db_a_value_the_copy_changed_is_seen(pg, value, written):
    oracle, target = _copied(pg, [((Decimal(1), value, None, None, None), ("1", written, None, None, None))])
    assert oracle.rows == target.rows == 1 and oracle.checksum != target.checksum


def test_db_blanks_postgresql_cuts_are_seen(pg):
    text = "x" * 20 + "   "                      # COPY cuts blanks beyond varchar(20) without an error
    row = ((Decimal(1), None, None, text, None), ("1", None, None, text, None))
    try:
        oracle, target = _copied(pg, [row])
    except CopyRefused as refused:               # refusing it is as good
        assert "StringDataRightTruncation" in str(refused)
    else:
        assert oracle != target


@pytest.mark.parametrize("value, shown", [(0.5, "float"), ("", "str (empty)"), ("7", "str")])
def test_db_a_value_the_driver_did_not_give_exactly_is_refused_without_showing_it(pg, value, shown):
    column = 3 if value == "" else 1
    row = [Decimal(1), None, None, None, None]
    row[column] = value
    with pytest.raises(CopyRefused) as refused:
        copy_rows(Oracle([(tuple(row), None)]), pg, PAY, PLACE)
    assert str(refused.value) == (f"table pay, column {PAY.columns[column].name.lower()}: a value was read as {shown}, "
                                  "so it cannot be copied exactly")


def test_only_exact_types_and_a_known_character_set_are_copied():
    table = CatalogTable("T", columns=(CatalogColumn("A", "NUMBER"), CatalogColumn("B", "CHAR", char_length=3,
                                                                                    char_used="B"),
                                       CatalogColumn("C", "TIMESTAMP(6)", scale=6), CatalogColumn("D", "BLOB")))
    assert copy_problems(PAY, "AL32UTF8") == []
    assert copy_problems(table, "WE8MSWIN1252") == [
        "column b: no rule to copy Oracle type CHAR(3 BYTE)", "column c: no rule to copy Oracle type TIMESTAMP(6)",
        "column d: no rule to copy Oracle type BLOB", "Oracle's character set is WE8MSWIN1252, not AL32UTF8"]


def test_oracle_is_only_read_and_names_are_quoted():
    oracle = Oracle([])
    oracle_fingerprint(oracle, PAY)
    assert all(q.startswith("SELECT ") and q.endswith(' FROM "PAY"') for q in oracle.queries)
    with pytest.raises(CopyRefused):
        oracle_fingerprint(oracle, CatalogTable('X" WHERE 1=0 --', columns=PAY.columns))


@pytest.mark.parametrize("row, cause", [
    ((Decimal(1), None, None, "customer-secret-" * 3, None), "StringDataRightTruncation, SQLSTATE 22001"),
    ((Decimal("987654321"), None, None, None, None), "NumericValueOutOfRange, SQLSTATE 22003"),
    ((Decimal(1), None, None, "customer-secret", None), "UniqueViolation, SQLSTATE 23505, constraint one_note"),
])
def test_db_a_row_postgresql_refuses_is_not_quoted(pg, row, cause):
    pg.execute("ALTER TABLE pay ADD CONSTRAINT one_note UNIQUE (note)")
    with pytest.raises(CopyRefused) as refused:
        copy_rows(Oracle([(row, None), (row, None)]), pg, PAY, PLACE)
    assert str(refused.value) == f"table pay: PostgreSQL refused the rows ({cause})"
    assert refused.value.__cause__ is None and refused.value.__context__ is None


def test_a_number_too_long_to_compare_is_refused_not_rounded():
    long = "1." + "0" * 400 + "1"
    with pytest.raises(CopyRefused, match="more than 400 digits"):
        oracle_fingerprint(Oracle([(None, ("1", None, long, None, None))]), PAY)


def test_the_read_only_view_starts_with_a_new_transaction():
    log = []

    class Conn:
        def rollback(self):
            log.append("rollback")

        def cursor(self):
            return self

        def execute(self, statement):
            log.append(statement)

    conn = Conn()
    conn.autocommit = True
    start_read_only(conn)
    assert conn.autocommit is False
    assert log == ["rollback", "SET TRANSACTION READ ONLY"]


def test_a_fingerprint_does_not_depend_on_the_order_of_rows():
    assert oracle_fingerprint(Oracle(ROWS), PAY) == oracle_fingerprint(Oracle(ROWS[::-1]), PAY)
    assert isinstance(oracle_fingerprint(Oracle([]), PAY), Fingerprint)
