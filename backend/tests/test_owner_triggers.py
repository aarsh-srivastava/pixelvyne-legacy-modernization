"""No converted trigger runs as the owner of a table (the admin, a superuser, on a prepared target).

PostgreSQL carries out ON DELETE CASCADE, SET NULL and the like as the owner of the referencing table, and runs
that table's BEFORE triggers inside the same statement. The matrix below asks PostgreSQL itself who ran each
trigger and compares that with app/migration/owner_triggers.py. All tests need PV_TEST_ADMIN_URL.
"""

from __future__ import annotations

import itertools

import psycopg
import pytest

from app.contracts import RunStatus
from app.migration.owner_triggers import triggers_run_as_owner
from app.migration.postgres_deployer import DeployTarget, PostgresDeployer
from app.migration.prepared_target import preflight
from tests.target_pg import (  # noqa: F401 - fixtures
    _admin_connect, admin, admin_role, connect_as, deployer_conn, runner_conn, scratch_db)
from tests.test_failed_trigger_and_cycles import trigger
from tests.test_foreign_key_isolation import count, on_postgres, routine, statuses

TABLES = """
DROP TABLE IF EXISTS child, parent, seen;
CREATE TABLE parent (id int PRIMARY KEY);
CREATE TABLE child (id int, p int REFERENCES parent (id) {action}, n int);
CREATE TABLE seen (what text, who text, super boolean);
GRANT SELECT, REFERENCES, TRIGGER ON parent, child, seen TO pv_deployer;
GRANT SELECT, INSERT, UPDATE, DELETE ON parent, child, seen TO pv_runner;
INSERT INTO parent VALUES (1);
INSERT INTO child VALUES (1, 1, 1);
"""
WHO = "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user)"
TARGET = DeployTarget("trigger", "child_trg", trigger_table="child", trigger_function="child_trg_fn")
CODE = f"""
CREATE OR REPLACE FUNCTION child_trg_fn() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO seen VALUES (TG_OP, current_user, {WHO});
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER child_trg {{when}} ON child FOR EACH ROW {{condition}} EXECUTE FUNCTION child_trg_fn();
"""
FN = ("CREATE OR REPLACE FUNCTION one() RETURNS integer LANGUAGE sql AS $$ SELECT 1 $$", DeployTarget("function", "one"))


@pytest.fixture
def tables(admin):  # noqa: F811
    def make(action: str) -> None:
        admin.execute(TABLES.format(action=action))
    yield make
    admin.execute("DROP TABLE IF EXISTS child, parent, seen; DROP FUNCTION IF EXISTS child_trg_fn()")


@pytest.fixture
def deployer(scratch_db, deployer_conn):  # noqa: F811
    return PostgresDeployer(deployer_conn, database=scratch_db)


@pytest.mark.parametrize("action, when, condition", [
    ("ON DELETE CASCADE", "BEFORE DELETE", ""),
    ("ON DELETE SET NULL", "BEFORE UPDATE", ""),
    ("ON DELETE SET NULL", "BEFORE INSERT OR UPDATE OF p", ""),
    ("ON DELETE CASCADE", "AFTER DELETE", "WHEN (OLD.n > 0)"),
])
def test_db_a_trigger_that_would_run_as_the_admin_is_refused(tables, deployer, admin, runner_conn,  # noqa: F811
                                                             action, when, condition):
    tables(action)
    result = deployer.deploy(CODE.format(when=when, condition=condition), TARGET)
    runner_conn.execute("DELETE FROM parent WHERE id = 1")
    assert runner_conn.execute("SELECT * FROM seen WHERE super").fetchall() == []
    runner_conn.rollback()
    assert result.refused and not result.ok
    assert f"trigger child_trg on child: the foreign key to parent has {action}" in result.error
    assert "converted code may only run as pv_runner" in result.error
    assert admin.execute("SELECT count(*) FROM pg_trigger WHERE tgname = 'child_trg'").fetchone()[0] == 0


@pytest.mark.parametrize("action, when", [
    ("ON DELETE CASCADE", "BEFORE INSERT OR UPDATE"),      # the usual numbering trigger
    ("ON DELETE SET NULL", "BEFORE UPDATE OF n"),
    ("ON DELETE SET NULL", "BEFORE DELETE"),
    ("", "BEFORE INSERT OR UPDATE OR DELETE"),
])
def test_db_a_trigger_the_key_cannot_fire_is_deployed(tables, deployer, action, when):  # noqa: F811
    tables(action)
    result = deployer.deploy(CODE.format(when=when, condition=""), TARGET)
    assert result.ok, result.error


def test_db_a_trigger_left_by_an_earlier_run_stops_the_target(tables, deployer, scratch_db, deployer_conn,  # noqa: F811
                                                              runner_conn, admin):  # noqa: F811
    tables("ON DELETE CASCADE")
    found = preflight(deployer_conn, runner_conn, database=scratch_db, tables=["child", "parent"], sequences=[])
    assert found == []
    deployer_conn.execute(CODE.format(when="BEFORE DELETE", condition=""))      # as the code before this check did
    deployer_conn.commit()
    found = preflight(deployer_conn, runner_conn, database=scratch_db, tables=["child", "parent"], sequences=[])
    assert len(found) == 1 and "trigger child_trg on child" in found[0] and "drop that trigger" in found[0]
    refused = deployer.deploy(*FN)          # a fix for a ticket goes straight to the deployer
    assert refused.refused and "child_trg" in refused.error
    admin.execute("DROP TRIGGER child_trg ON child")
    assert deployer.deploy(*FN).ok


# ------------------------------------------------------------------ every form, against PostgreSQL itself

ACTIONS = ["", *(f"ON {event} {what}" for event in ("DELETE", "UPDATE") for what in ("CASCADE", "SET NULL", "SET DEFAULT"))]
EVENTS = ("INSERT", "DELETE", "UPDATE", "UPDATE OF p", "UPDATE OF n")
MATRIX = """
DROP TABLE IF EXISTS mc, mp;
CREATE TABLE mp (id int PRIMARY KEY);
CREATE TABLE mc (p int DEFAULT 0 {whole}, n int) {partitioned};
GRANT SELECT, INSERT, UPDATE, DELETE ON mp, mc TO pv_runner;
INSERT INTO mp VALUES (0), (1);
"""
PARTITIONS = """
CREATE TABLE mc_a (n int, p int DEFAULT 0);
ALTER TABLE mc ATTACH PARTITION mc_a FOR VALUES IN ({values});
CREATE TABLE mc_b PARTITION OF mc DEFAULT;
"""


@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a or "no action")
@pytest.mark.parametrize("form", ["plain", "partitioned", "one partition"])
def test_db_the_catalogue_check_agrees_with_what_postgresql_does(admin, admin_role, form, action):  # noqa: F811
    """Exactly on a plain table. On partitions it may refuse more, never less."""
    key = f"REFERENCES mp (id) {action}"
    with admin.transaction(force_rollback=True):
        admin.execute("CREATE TABLE ran (who text); GRANT INSERT, SELECT ON ran TO pv_runner; "
                      "CREATE FUNCTION asked() RETURNS boolean LANGUAGE plpgsql AS "
                      "$$ BEGIN INSERT INTO ran VALUES (current_user); RETURN true; END $$; "
                      "CREATE FUNCTION noted() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                      "INSERT INTO ran VALUES (current_user); IF TG_OP = 'DELETE' THEN RETURN OLD; END IF; RETURN NEW; END $$")
        admin.execute(MATRIX.format(whole=key if form != "one partition" else "",
                                    partitioned="" if form == "plain" else "PARTITION BY LIST (p)"))
        places = ["mc"]
        if form != "plain":
            # a key on the whole table moves the row to another partition; one on a partition must keep it there
            admin.execute(PARTITIONS.format(values="1" if form == "partitioned" else "0, 1, 5, NULL"))
            places += ["mc_a", "mc_b"]
        if form == "one partition":
            admin.execute(f"ALTER TABLE mc_a ADD FOREIGN KEY (p) {key}")
        admin.execute("INSERT INTO mc (p, n) VALUES (1, 1)")
        as_owner = 0
        for place, time, event, level, condition in itertools.product(
                places, ("BEFORE", "AFTER"), EVENTS, ("ROW", "STATEMENT"), ("", "WHEN (asked())")):
            shape = f"{time} {event} ON {place} FOR EACH {level} {condition}"
            with admin.transaction(force_rollback=True):
                admin.execute(f"CREATE TRIGGER t {shape} EXECUTE FUNCTION noted()")
                flagged = bool(triggers_run_as_owner(admin))
                ran = False
                for statement in ("DELETE FROM mp WHERE id = 1", "UPDATE mp SET id = 5 WHERE id = 1"):
                    try:
                        with admin.transaction(force_rollback=True):
                            admin.execute("SET LOCAL ROLE pv_runner")
                            admin.execute(statement)
                            ran |= admin.execute("SELECT EXISTS (SELECT FROM ran WHERE who = %s)", (admin_role,)).fetchone()[0]
                    except psycopg.errors.ForeignKeyViolation:
                        pass                        # NO ACTION
                as_owner += ran
                assert flagged == ran if form == "plain" else flagged or not ran, f"{action}: {shape}"
        assert bool(as_owner) == bool(action)


# ------------------------------------------------------------------ the whole run

DDL = """CREATE TABLE lone (id NUMBER(4) PRIMARY KEY);
CREATE TABLE child (id NUMBER(4) PRIMARY KEY, l NUMBER(4) REFERENCES lone (id) ON DELETE CASCADE);
CREATE TABLE apart (id NUMBER(4) PRIMARY KEY);
CREATE TABLE audited (id NUMBER(4));
"""
PG = """CREATE TABLE public.lone (id numeric(4) PRIMARY KEY);
CREATE TABLE public.child (id numeric(4) PRIMARY KEY, l numeric(4) REFERENCES public.lone (id) ON DELETE CASCADE);
CREATE TABLE public.apart (id numeric(4) PRIMARY KEY);
CREATE TABLE public.audited (id numeric(4)); """


def test_db_a_run_stops_only_the_trigger_and_what_fires_it():
    code = (trigger("BEFORE DELETE ON child", "INSERT INTO audited (id) VALUES (:OLD.id);")
            + trigger("BEFORE INSERT ON child", "INSERT INTO audited (id) VALUES (:NEW.id);", name="trg_ins")
            + routine("f", "DELETE FROM lone WHERE id = 1;") + count("cnt_apart", "apart"))
    result = on_postgres(DDL, PG, code)
    got = statuses(result)
    assert result.status is RunStatus.COMPLETED and result.problems == []
    assert got["trigger:legacy.trg"] == "needs_human"
    assert "ON DELETE CASCADE" in result.outcome("trigger:legacy.trg").reason
    assert got["function:legacy.f"] == "not_converted"
    assert result.outcome("function:legacy.f").blocked_by == ["trigger:legacy.trg"]
    assert got["trigger:legacy.trg_ins"] == "passed_needs_review"           # no test of its own
    assert got["function:legacy.cnt_apart"] == got["table:legacy.child"] == "passed"
