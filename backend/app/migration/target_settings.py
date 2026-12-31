"""PostgreSQL settings that change how triggers or converted code run, whoever set them.

A superuser can set them for the server, for all roles, for a database, for a role, or for a role in one database,
and a connection URL can hold them too. So the check asks each connection for the value it really has, and does not
look for the place it comes from. docs/oracle-copy.md lists every setting, with those that cannot be checked here.
"""

from __future__ import annotations

from typing import Any

#: name -> (the value every connection must have, what another one does). None: the setting does not exist.
CHECKED: dict[str, tuple[str | None, str]] = {
    "session_replication_role": ("origin", "switches triggers and foreign keys off"),
    "row_security": ("on", "changes what a row policy does"),
    "transform_null_equals": ("off", "makes x = NULL true"),
    "standard_conforming_strings": ("on", "changes what a backslash in a string means"),
    "array_nulls": ("on", "changes what NULL in an array means"),
    "plpgsql.variable_conflict": ("error", "changes what a name in PL/pgSQL means"),
    "check_function_bodies": ("on", "accepts a function whose body is wrong"),
    "search_path": ('"$user", public', "changes which object a name means"),
    "default_transaction_isolation": ("read committed", "changes what a transaction sees"),
    "default_transaction_read_only": ("off", "refuses every write"),
    "DateStyle": ("ISO, MDY", "changes how a date is read and written as text"),
    "IntervalStyle": ("postgres", "changes how an interval is written as text"),
    "bytea_output": ("hex", "changes how bytes are written as text"),
    "zero_damaged_pages": ("off", "empties damaged pages without an error"),
    "allow_system_table_mods": ("off", "lets the system catalogue be changed"),
    "local_preload_libraries": ("", "loads other code into the connection"),
}
#: Hidden from a role that is no superuser: only what was set for a role or a database can be seen.
HIDDEN = ("session_preload_libraries",)


def settings_problems(conn: Any, role: str, *, skip: tuple[str, ...] = ()) -> list[str]:
    """What is wrong with the settings of ``conn``, which runs as ``role``."""
    problems = []
    for name, (expected, effect) in CHECKED.items():
        value = conn.execute("SELECT current_setting(%s, true)", (name,)).fetchone()[0]
        if name in skip or value == expected or (name.startswith("plpgsql.") and value in (None, "")):
            continue
        if name == "DateStyle" and str(value).split(",")[0] == "ISO":
            continue                        # the order of day and month only matters for text that is not ISO
        problems.append(f"for {role} the PostgreSQL setting {name} is {value!r}, not {expected!r}: it {effect}")
    for (name,) in conn.execute(
            "SELECT DISTINCT split_part(s.setting, '=', 1) FROM pg_db_role_setting d, unnest(d.setconfig) s(setting) "
            " WHERE d.setdatabase IN (0, (SELECT oid FROM pg_database WHERE datname = current_database())) "
            "   AND d.setrole IN (0, (SELECT oid FROM pg_roles WHERE rolname = current_user)) "
            "   AND split_part(s.setting, '=', 1) = ANY(%s) ORDER BY 1", (list(HIDDEN),)).fetchall():
        problems.append(f"for {role} the PostgreSQL setting {name} is set: it loads other code into the connection")
    if conn.execute("SELECT current_setting('server_version_num')::int >= 150000").fetchone()[0]:
        problems += [f"{role} may change the PostgreSQL setting {name}, which only a superuser should"
                     for (name,) in conn.execute(
                         "SELECT parname FROM pg_parameter_acl WHERE has_parameter_privilege(parname, 'SET') "
                         "OR has_parameter_privilege(parname, 'ALTER SYSTEM') ORDER BY 1").fetchall()]
    return problems
