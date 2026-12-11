"""Map engine error codes to shared categories.

Oracle and PostgreSQL report the same failure with different codes (no rows found is
ORA-01403 in Oracle, P0002 in PostgreSQL). The comparator compares these categories,
so two errors only count as "the same behaviour" when they mean the same thing.

Some errors mean the harness could not judge the test at all: the object is missing
or invalid, or the connection broke. Those are harness errors (TestStatus.ERROR),
never behavioural failures.

A missing table is the one error whose meaning depends on where it was raised (the 06512
rule, decision 3 of 25 Nov). Raised at the call (the harness asked for a view that is not
there) it is a harness error. Raised inside the object (dynamic SQL naming a table that does
not exist) it is the object's own behaviour, so it is compared like any other error. Oracle
shows "inside" with an ORA-06512 frame in a stored object; PostgreSQL with a PL/pgSQL context.

Extend both tables when a new golden test exercises a new error.
"""

from __future__ import annotations

import re

from app.contracts.models import ExecutionError

HARNESS = "harness"

ORACLE_CATEGORIES = {
    "ORA-01403": "no_data_found",
    "ORA-01422": "too_many_rows",
    "ORA-00001": "unique_violation",
    "ORA-02291": "foreign_key_violation",
    "ORA-02292": "foreign_key_violation",
    "ORA-01400": "not_null_violation",   # INSERT of NULL into a NOT NULL column
    "ORA-01407": "not_null_violation",   # UPDATE of a NOT NULL column to NULL (evidence: step 7c)
    "ORA-02290": "check_violation",
    "ORA-01476": "division_by_zero",
    "ORA-12899": "value_too_long",
    "ORA-01438": "numeric_overflow",
    "ORA-01722": "invalid_number",
    "ORA-06502": "value_error",
    "ORA-30004": "connect_by_path_separator",   # SYS_CONNECT_BY_PATH separator in a value (DEF-7c-1)
    "ORA-01436": "connect_by_loop",   # CONNECT BY loop in user data (R14, D2 option a; not yet recorded live)
    # The harness could not run the test: object missing or invalid, connection lost.
    "ORA-00942": HARNESS,
    "ORA-04063": HARNESS,
    "ORA-04068": HARNESS,
    "ORA-06508": HARNESS,
    "ORA-06550": HARNESS,
    "ORA-03113": HARNESS,
    "ORA-03114": HARNESS,
    "ORA-03135": HARNESS,
    "ORA-00028": HARNESS,   # your session has been killed (decision 4, 25 Nov)
    "ORA-01012": HARNESS,   # not logged on
    "ORA-02396": HARNESS,   # exceeded maximum idle time
    "PLS-00201": HARNESS,
}

POSTGRES_CATEGORIES = {
    "P0002": "no_data_found",
    "P0003": "too_many_rows",
    "23505": "unique_violation",
    "23503": "foreign_key_violation",
    "23502": "not_null_violation",
    "23514": "check_violation",
    "22012": "division_by_zero",
    "22001": "value_too_long",
    "22003": "numeric_overflow",
    "22P02": "invalid_number",
    "P0001": "user_raised",
    "PV001": "connect_by_path_separator",   # raised only by pv_compat.connect_by_path_checked (compat.py)
    "PV002": "connect_by_loop",   # raised only by pv_compat.connect_by_no_cycle (compat.py, R14)
    "42883": HARNESS,   # undefined function / procedure
    "42P01": HARNESS,   # undefined table
    "42703": HARNESS,   # undefined column
    "3F000": HARNESS,   # undefined schema
    "57P01": HARNESS,   # server shut down
}


#: Errors that are harness errors at the call but behaviour when raised inside the object.
RAISED_INSIDE = {"ORA-00942": "undefined_table", "42P01": "undefined_table"}

#: An ORA-06512 frame in a stored object: 'ORA-06512: at "LEGACY.CALC_BONUS", line 12' (as Oracle 23
#: recorded it on 25 Nov), a package's 'at "LEGACY.PAYROLL_PKG", line 40', each frame of a nested
#: call. The anonymous block the harness calls through shows as 'ORA-06512: at line 1': not counted.
_ORACLE_FRAME_IN_OBJECT = re.compile(r'ORA-06512: at "[^"]+\.[^"]+"')

#: A PL/pgSQL frame in a stored function or procedure: 'PL/pgSQL function legacy.calc_bonus(numeric)
#: line 12 at EXECUTE' (PostgreSQL 16, recorded 25 Nov). An anonymous DO block shows as 'PL/pgSQL
#: function inline_code_block line 1': not a stored object, so not counted (Oracle's "at line 1").
_PG_FRAME_IN_OBJECT = re.compile(r"PL/pgSQL function (?!inline_code_block\b)\S")


def raised_inside_object(engine: str, error: ExecutionError) -> bool:
    """Whether the error was raised inside a stored object, from the runner's recorded context."""
    context = error.context or ""
    if engine == "oracle":
        return bool(_ORACLE_FRAME_IN_OBJECT.search(context))
    return bool(_PG_FRAME_IN_OBJECT.search(context))


def categorize(engine: str, error: ExecutionError | None) -> str | None:
    if error is None:
        return None
    code = (error.code or "").upper()
    if code == "" or code == "HARNESS" or code.startswith("DPY-"):
        return HARNESS
    if code in RAISED_INSIDE and raised_inside_object(engine, error):
        return RAISED_INSIDE[code]
    if engine == "oracle":
        if code.startswith("ORA-20") and code[4:].isdigit() and 20000 <= int(code[4:]) <= 20999:
            return "user_raised"          # RAISE_APPLICATION_ERROR
        return ORACLE_CATEGORIES.get(code, f"other:{code}")
    if code.startswith("08"):
        return HARNESS                    # connection exception class
    return POSTGRES_CATEGORIES.get(code, f"other:{code}")


def is_harness_error(engine: str, error: ExecutionError | None) -> bool:
    return categorize(engine, error) == HARNESS
