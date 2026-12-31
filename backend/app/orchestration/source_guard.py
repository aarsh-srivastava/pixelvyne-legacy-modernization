"""Live runs only on an Oracle schema marked as a throwaway copy.

The tests execute the original code on Oracle, so ``PV_ORACLE_NON_PRODUCTION`` alone is not enough: it
is what the operator says, and one wrong ORACLE_DSN would run a customer's procedures on production.
This is the database's side of it: the connected schema must own the table PV_DISPOSABLE_COPY.
scripts/seed_oracle.py creates it with the sample; for another copy its administrator creates it by
hand. A production schema must never have it.

Every connection that runs the code of the schema is checked on that same connection, before anything else
runs on it. The check is one SELECT on Oracle's own list of the schema's tables.
"""

from __future__ import annotations

from app.orchestration.live_engine import LiveRunRefused

#: Oracle stores the name upper case.
MARKER_TABLE = "PV_DISPOSABLE_COPY"
NOT_DISPOSABLE = (f"The connected Oracle schema has no {MARKER_TABLE} table, or the session works in another "
                  "schema, so it is not known to be a throwaway copy. Live runs execute the original code on Oracle "
                  "and never run against a real source database. Check ORACLE_DSN and ORACLE_USER. Nothing was run "
                  "on Oracle.")


def is_disposable_copy(cursor) -> bool:
    """Whether the connected schema owns the marker table (read-only check).

    The session must also work in that schema: a logon trigger can set another CURRENT_SCHEMA, and then
    the marker would speak for a schema whose code does not run."""
    cursor.execute("SELECT COUNT(*) FROM user_tables WHERE table_name = :t "
                   "AND SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA') = USER", t=MARKER_TABLE)
    return cursor.fetchone()[0] > 0


def require_disposable_copy(conn) -> None:
    """Raise LiveRunRefused unless ``conn``'s schema is marked as a throwaway copy."""
    if not is_disposable_copy(conn.cursor()):
        raise LiveRunRefused(NOT_DISPOSABLE)
