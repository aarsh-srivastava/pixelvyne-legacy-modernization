"""Least-privilege roles for the target sandbox.

Converted code is partly written by an LLM, so it is never deployed or run as a
superuser. Two roles split ownership from execution:

* ``pv_deployer`` creates converted objects (functions, procedures, views,
  triggers, package schemas) and owns them. It can read the sandbox tables and
  attach triggers to them, but cannot change their data or structure.
* ``pv_runner`` executes converted code during validation. It can read and
  write rows in the sandbox tables and call the deployed routines, but cannot
  create, alter, drop or truncate anything.

A third role is made only for a target whose tables PixelVyne creates itself (``ensure_schema_owner``):

* ``pv_schema_owner`` creates and owns the tables and sequences of the mapped schemas. It can create
  nothing anywhere else. No other role is a member of it. Converted code must never run as it: PostgreSQL
  can run a trigger that ON DELETE CASCADE or SET NULL fires as the owner of the table (``owner_triggers``), so
  whoever creates tables as this role must refuse those keys.

Neither role is a superuser, can create databases or roles, or belongs to any
other role (so no ``pg_read_server_files`` and similar). Both get a
``statement_timeout``. The sandbox tables stay owned by the admin that loaded
them, so neither role can drop or truncate them.

``ensure_roles`` is idempotent and re-applies the restrictions every time, so a
role that was loosened by hand is tightened again. It must run as a superuser
inside the target database, after the tables exist.

It also installs the platform's compatibility functions (``compat.py``, step 7d):
admin-owned, callable by both roles, replaceable by neither.
"""

from __future__ import annotations

import re

import psycopg
from psycopg import sql

from app.migration.compat import ensure_compat

DEPLOYER_ROLE = "pv_deployer"
RUNNER_ROLE = "pv_runner"
SCHEMA_OWNER_ROLE = "pv_schema_owner"

_RESTRICTED = "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT"
_TIMEOUT_RE = re.compile(r"^\d+(ms|s|min)?$")


def ensure_roles(
    admin_conn: psycopg.Connection,
    *,
    deployer_password: str,
    runner_password: str,
    statement_timeout: str = "30s",
    deployer_role: str = DEPLOYER_ROLE,
    runner_role: str = RUNNER_ROLE,
) -> None:
    """Create or re-restrict both roles and grant exactly what each one needs.

    Runs in one transaction on ``admin_conn`` (a superuser connected to the
    target database) and commits.
    """
    if not _TIMEOUT_RE.match(statement_timeout):
        raise ValueError(f"statement_timeout must look like '30s', got {statement_timeout!r}")

    deployer, runner = sql.Identifier(deployer_role), sql.Identifier(runner_role)

    with admin_conn.transaction(), admin_conn.cursor() as cur:
        cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        if not cur.fetchone()[0]:
            raise PermissionError("ensure_roles must run as a superuser")
        cur.execute("SELECT current_database()")
        database = sql.Identifier(cur.fetchone()[0])

        for role_name, password in ((deployer_role, deployer_password), (runner_role, runner_password)):
            role = sql.Identifier(role_name)
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role_name,))
            verb = "ALTER" if cur.fetchone() else "CREATE"
            cur.execute(
                sql.SQL(f"{verb} ROLE {{}} {_RESTRICTED} PASSWORD {{}}").format(role, sql.Literal(password))
            )
            cur.execute(
                sql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(role, sql.Literal(statement_timeout))
            )
            # Drop any role memberships (pg_read_server_files, pg_execute_server_program, ...).
            cur.execute(
                """SELECT g.rolname FROM pg_auth_members m
                     JOIN pg_roles g ON g.oid = m.roleid
                     JOIN pg_roles u ON u.oid = m.member
                    WHERE u.rolname = %s""",
                (role_name,),
            )
            for (group,) in cur.fetchall():
                cur.execute(sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(group), role))

        # Database: connect for both; only the deployer may create (package) schemas.
        # Nobody else gets CREATE or TEMP through PUBLIC.
        cur.execute(sql.SQL("REVOKE CREATE, TEMPORARY ON DATABASE {} FROM PUBLIC").format(database))
        cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(database, deployer, runner))
        cur.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(database, deployer))
        cur.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(database, runner))

        # Schema public: both may use it, only the deployer may create in it.
        cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}, {}").format(deployer, runner))
        cur.execute(sql.SQL("GRANT CREATE ON SCHEMA public TO {}").format(deployer))
        cur.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(runner))

        # Existing sandbox tables and sequences (owned by the admin, not by either role).
        cur.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}, {}").format(deployer, runner))
        cur.execute(
            sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(runner)
        )
        cur.execute(sql.SQL("GRANT SELECT, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA public TO {}").format(deployer))
        cur.execute(sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {}, {}").format(deployer, runner))
        cur.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(runner))

        # Objects the deployer creates later: only the runner may execute or read them.
        cur.execute(
            sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} REVOKE EXECUTE ON ROUTINES FROM PUBLIC").format(deployer)
        )
        cur.execute(
            sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} GRANT EXECUTE ON ROUTINES TO {}").format(deployer, runner)
        )
        cur.execute(
            sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} GRANT SELECT ON TABLES TO {}").format(deployer, runner)
        )

        # Platform compatibility functions (step 7d): owned by this admin, called by both roles.
        ensure_compat(cur, deployer_role=deployer_role, runner_role=runner_role)


def ensure_schema_owner(
    admin_conn: psycopg.Connection,
    *,
    password: str,
    schemas: tuple[str, ...] = ("public",),
    statement_timeout: str = "15min",
) -> None:
    """Create or re-restrict ``pv_schema_owner``: it may create in ``schemas`` and nowhere else.

    Runs in one transaction on ``admin_conn`` (a superuser connected to the target database), after
    ``ensure_roles``. The other two roles are not changed: they get their usual rights on each table from
    the owner when it is created. Raises PermissionError, with nothing changed, when it could still do more than
    that in this database (schema_owner_excess). The longer ``statement_timeout`` is for copying rows.
    """
    if not _TIMEOUT_RE.match(statement_timeout):
        raise ValueError(f"statement_timeout must look like '30s', got {statement_timeout!r}")
    if not schemas:
        raise ValueError("pv_schema_owner needs at least one schema")
    owner = sql.Identifier(SCHEMA_OWNER_ROLE)
    with admin_conn.transaction(), admin_conn.cursor() as cur:
        cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        if not cur.fetchone()[0]:
            raise PermissionError("ensure_schema_owner must run as a superuser")
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (SCHEMA_OWNER_ROLE,))
        verb = "ALTER" if cur.fetchone() else "CREATE"
        cur.execute(sql.SQL(f"{verb} ROLE {{}} {_RESTRICTED} PASSWORD {{}}").format(owner, sql.Literal(password)))
        # Settings somebody made for the role, here or for all databases, would win over the ones below.
        cur.execute("SELECT current_database()")
        database = sql.Identifier(cur.fetchone()[0])
        cur.execute(sql.SQL("ALTER ROLE {} RESET ALL").format(owner))
        cur.execute(sql.SQL("ALTER ROLE {} IN DATABASE {} RESET ALL").format(owner, database))
        cur.execute(sql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(owner, sql.Literal(statement_timeout)))
        # Every name the owner's session uses is written with its schema, so nothing else is looked up.
        cur.execute(sql.SQL("ALTER ROLE {} SET search_path = pg_catalog").format(owner))
        # Neither side of a membership: it belongs to no role, and nobody can act as it.
        cur.execute("SELECT g.rolname, u.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
                    "JOIN pg_roles u ON u.oid = m.member WHERE %s IN (g.rolname, u.rolname)", (SCHEMA_OWNER_ROLE,))
        for group, member in cur.fetchall():
            cur.execute(sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(group), sql.Identifier(member)))

        cur.execute(sql.SQL("REVOKE CREATE, TEMPORARY ON DATABASE {} FROM PUBLIC").format(database))
        cur.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM {}").format(database, owner))
        cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, owner))
        cur.execute("SELECT nspname FROM pg_namespace WHERE nspname <> 'information_schema' AND nspname NOT LIKE 'pg\\_%'")
        existing = {name for (name,) in cur.fetchall()}
        missing = sorted(set(schemas) - existing)
        if missing:
            raise ValueError(f"no such schema in the target: {', '.join(missing)}")
        for name in sorted(existing):
            cur.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM {}").format(sql.Identifier(name), owner))
            if name in schemas:
                cur.execute(sql.SQL("REVOKE CREATE ON SCHEMA {} FROM PUBLIC").format(sql.Identifier(name)))
                cur.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(sql.Identifier(name), owner))
        if excess := schema_owner_excess(admin_conn, schemas):
            raise PermissionError(f"{SCHEMA_OWNER_ROLE} would have more rights than it may have: {'; '.join(excess)}; refusing")


def schema_owner_excess(conn: psycopg.Connection, schemas: tuple[str, ...]) -> list[str]:
    """What pv_schema_owner has in this database beyond creating and owning tables in ``schemas``."""
    found = [f"may create in schema {name}" for (name,) in conn.execute(
        "SELECT nspname FROM pg_namespace WHERE nspname <> ALL(%s) AND has_schema_privilege(%s, oid, 'CREATE') "
        "ORDER BY 1", (list(schemas), SCHEMA_OWNER_ROLE)).fetchall()]
    # every grant to the role, and everything it owns, in this database
    return found + [f"{'has rights on' if kind == 'a' else 'owns'} {what}" for kind, what in conn.execute(
        "SELECT d.deptype::text, pg_describe_object(d.classid, d.objid, d.objsubid) FROM pg_shdepend d "
        " WHERE d.refclassid = 'pg_catalog.pg_authid'::regclass AND d.deptype IN ('a', 'o') "
        "   AND d.refobjid = (SELECT oid FROM pg_roles WHERE rolname = %s) "
        "   AND d.dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
        "   AND NOT (d.deptype = 'a' AND d.classid = 'pg_catalog.pg_namespace'::regclass AND EXISTS ("
        "            SELECT FROM pg_namespace n WHERE n.oid = d.objid AND n.nspname = ANY(%s))) "
        "   AND NOT (d.deptype = 'o' AND d.classid = 'pg_catalog.pg_class'::regclass AND EXISTS ("
        "            SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "             WHERE c.oid = d.objid AND n.nspname = ANY(%s) AND c.relkind IN ('r', 'S'))) ORDER BY 1, 2",
        (SCHEMA_OWNER_ROLE, list(schemas), list(schemas))).fetchall()]


def role_report(conn: psycopg.Connection, role: str) -> dict:
    """Facts about a role, for checks and tests: attributes and memberships."""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolinherit,
                      ARRAY(SELECT g.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid
                             WHERE m.member = r.oid ORDER BY 1)
                 FROM pg_roles r WHERE rolname = %s""",
            (role,),
        )
        row = cur.fetchone()
    if row is None:
        raise LookupError(f"role {role!r} does not exist")
    keys = ("superuser", "createdb", "createrole", "replication", "bypassrls", "inherit", "member_of")
    return dict(zip(keys, row[:6] + (list(row[6]),), strict=True))
