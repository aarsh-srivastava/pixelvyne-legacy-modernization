"""pv_schema_owner creates and owns tables in the mapped schema and can do nothing else (real PostgreSQL)."""

from __future__ import annotations

import pytest

from app.migration.target_roles import (
    DEPLOYER_ROLE, RUNNER_ROLE, SCHEMA_OWNER_ROLE, ensure_roles, ensure_schema_owner, role_report,
)
from tests.target_pg import (  # noqa: F401 - fixtures
    ADMIN_URL, DEPLOYER_PASSWORD, RUNNER_PASSWORD, admin, admin_role, connect_as, deployer_conn, scratch_db,
)
from tests.test_target_roles import assert_denied

psycopg = pytest.importorskip("psycopg")
PASSWORD = "owner-test-pw"


@pytest.fixture
def owner(admin):  # noqa: F811
    from psycopg.conninfo import make_conninfo

    admin.execute("CREATE SCHEMA IF NOT EXISTS other")
    ensure_schema_owner(admin, password=PASSWORD)
    info = make_conninfo(ADMIN_URL, dbname=admin.info.dbname, user=SCHEMA_OWNER_ROLE, password=PASSWORD)
    with psycopg.connect(info, connect_timeout=3) as conn:
        yield conn
        conn.rollback()


def test_it_has_no_attribute_and_no_membership_on_either_side(admin, owner):  # noqa: F811
    admin.execute(f"ALTER ROLE {SCHEMA_OWNER_ROLE} SUPERUSER CREATEROLE")
    admin.execute(f"GRANT pg_read_server_files TO {SCHEMA_OWNER_ROLE}")
    admin.execute(f"GRANT {SCHEMA_OWNER_ROLE} TO {DEPLOYER_ROLE}, {RUNNER_ROLE}")
    ensure_schema_owner(admin, password=PASSWORD)                  # a loosened role is tightened again
    assert role_report(admin, SCHEMA_OWNER_ROLE) == {
        "superuser": False, "createdb": False, "createrole": False, "replication": False, "bypassrls": False,
        "inherit": False, "member_of": []}
    assert role_report(admin, DEPLOYER_ROLE)["member_of"] == role_report(admin, RUNNER_ROLE)["member_of"] == []


def test_it_creates_owns_and_grants_in_the_mapped_schema(owner):
    owner.execute("CREATE TABLE public.made (id numeric PRIMARY KEY)")
    owner.execute("CREATE SEQUENCE public.made_seq")
    owner.execute(f"GRANT SELECT, REFERENCES, TRIGGER ON public.made TO {DEPLOYER_ROLE}")
    assert owner.execute("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = 'made'").fetchone() == (
        SCHEMA_OWNER_ROLE,)
    assert owner.execute("SHOW search_path").fetchone() == ("pg_catalog",)
    assert owner.execute("SHOW statement_timeout").fetchone() == ("15min",)


@pytest.mark.parametrize("statement", [
    "CREATE TABLE other.t (id int)", "CREATE TABLE pv_compat.t (id int)", "CREATE SCHEMA mine",
    "CREATE TEMP TABLE t (id int)", "CREATE DATABASE mine", "CREATE ROLE mine",
    "SELECT * FROM public.employees", "DROP TABLE public.employees", "TRUNCATE public.employees",
    f"SET ROLE {DEPLOYER_ROLE}", f"SET ROLE {RUNNER_ROLE}", "COPY (SELECT 1) TO PROGRAM 'true'",
])
def test_it_can_do_nothing_else(owner, statement):
    assert_denied(owner, statement)


@pytest.mark.parametrize("role", [DEPLOYER_ROLE, RUNNER_ROLE])
def test_the_other_roles_cannot_act_as_it_or_change_its_tables(admin, owner, scratch_db, role):  # noqa: F811
    owner.execute("CREATE TABLE public.kept (id numeric)")
    owner.commit()
    try:
        with connect_as(scratch_db, role) as conn:
            for statement in (f"SET ROLE {SCHEMA_OWNER_ROLE}", "ALTER TABLE public.kept ADD x int",
                              "DROP TABLE public.kept", "INSERT INTO public.kept VALUES (1)"):
                assert_denied(conn, statement)
    finally:
        owner.execute("DROP TABLE public.kept")
        owner.commit()


def test_the_rights_of_the_other_two_roles_do_not_change(admin, owner):  # noqa: F811
    query = ("SELECT r.rolname, n.nspname, has_schema_privilege(r.oid, n.oid, 'CREATE'), "
             "has_schema_privilege(r.oid, n.oid, 'USAGE'), has_database_privilege(r.oid, current_database(), 'CREATE') "
             "FROM pg_roles r, pg_namespace n WHERE r.rolname = ANY(%s) AND n.nspname NOT LIKE 'pg\\_t%%' ORDER BY 1, 2")
    names = [DEPLOYER_ROLE, RUNNER_ROLE]
    admin.autocommit = False
    ensure_roles(admin, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
    before = admin.execute(query, (names,)).fetchall()
    ensure_schema_owner(admin, password=PASSWORD)
    assert admin.execute(query, (names,)).fetchall() == before


def test_it_is_refused_without_a_superuser_or_a_real_schema(admin, deployer_conn):  # noqa: F811
    with pytest.raises(PermissionError):
        ensure_schema_owner(deployer_conn, password="x")
    with pytest.raises(ValueError, match="no such schema in the target: nowhere"):
        ensure_schema_owner(admin, password="x", schemas=("nowhere",))
    with pytest.raises(ValueError, match="at least one schema"):
        ensure_schema_owner(admin, password="x", schemas=())


@pytest.mark.parametrize("before, says", [
    ("GRANT CREATE ON SCHEMA other TO PUBLIC", "may create in schema other"),
    ("GRANT SELECT ON public.employees TO pv_schema_owner", "has rights on table employees"),
    ("GRANT SELECT (emp_id) ON public.employees TO pv_schema_owner", "has rights on"),
    ("CREATE TABLE other.t (id int); ALTER TABLE other.t OWNER TO pv_schema_owner", "owns table other.t"),
    ("CREATE FUNCTION public.f() RETURNS int LANGUAGE sql AS 'SELECT 1'; ALTER FUNCTION public.f() OWNER TO pv_schema_owner",
     "owns function f()"),
    ("ALTER SCHEMA other OWNER TO pv_schema_owner", "owns schema other"),
])
def test_rights_it_already_has_elsewhere_are_refused_and_nothing_changes(admin, owner, before, says):  # noqa: F811
    admin.autocommit = False
    admin.execute(before)
    timeout = "SELECT rolconfig FROM pg_roles WHERE rolname = 'pv_schema_owner'"
    config = admin.execute(timeout).fetchone()
    with pytest.raises(PermissionError) as refused:
        ensure_schema_owner(admin, password=PASSWORD, statement_timeout="1min")
    assert says in str(refused.value)
    assert admin.execute(timeout).fetchone() == config
    admin.rollback()


def test_settings_made_for_it_in_this_database_are_reset(admin, owner, scratch_db):  # noqa: F811
    admin.execute(f'ALTER ROLE pv_schema_owner IN DATABASE "{admin.info.dbname}" SET search_path = other')
    admin.execute("ALTER ROLE pv_schema_owner SET row_security = off")
    ensure_schema_owner(admin, password=PASSWORD)
    from psycopg.conninfo import make_conninfo
    info = make_conninfo(ADMIN_URL, dbname=admin.info.dbname, user=SCHEMA_OWNER_ROLE, password=PASSWORD)
    with psycopg.connect(info, connect_timeout=3) as conn:
        assert conn.execute("SHOW search_path").fetchone() == ("pg_catalog",)
        assert conn.execute("SHOW row_security").fetchone() == ("on",)


def test_a_second_setup_accepts_the_tables_it_made(admin, owner):  # noqa: F811
    owner.execute("CREATE TABLE public.made (id numeric PRIMARY KEY); CREATE SEQUENCE public.made_seq")
    owner.commit()
    try:
        ensure_schema_owner(admin, password=PASSWORD)
    finally:
        owner.execute("DROP TABLE public.made; DROP SEQUENCE public.made_seq")
        owner.commit()


def test_its_url_is_a_secret(monkeypatch):
    from pydantic import SecretStr

    from app.config import settings
    from app.security.masking import configured_secrets, mask

    url = SecretStr("postgresql://pv_schema_owner:sentinel-owner-pw@h/t")
    monkeypatch.setattr(settings, "TARGET_SCHEMA_OWNER_URL", url)
    assert "sentinel-owner-pw" in configured_secrets() and "sentinel" not in repr(settings.TARGET_SCHEMA_OWNER_URL)
    assert "sentinel" not in mask("connect failed: postgresql://pv_schema_owner:sentinel-owner-pw@h/t")
