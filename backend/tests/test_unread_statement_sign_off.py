"""What an unread statement can have changed never ends plain ``passed`` (approved by the project's reviewer, 30 Dec).

PixelVyne lists the statements it does not read (test_every_statement_accounted_for.py). An ALTER TABLE ... ADD
CONSTRAINT or a unique index among them changes a table whose target was then compared with half a definition. Such
an object, and what depends on it, ends ``passed_needs_review`` at best (app/migration/unverified.py, contract 0.9).

The schema migrator here calls every table ready and every test passes: the worst case, because only the engine's own
rules can keep an object from passing.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.contracts import (
    CONTRACT_VERSION,
    MigrationInputError,
    MigrationOptions,
    MigrationRun,
    ObjectStatus,
    RunStatus,
    SourceFile,
)
from app.contracts.readiness import TicketStatus
from app.migration.prepared_target import PreparedTargetSchema
from app.orchestration import migration_runs
from app.orchestration.human_fix import verify_fix
from app.orchestration.pipeline import PipelineEngine
from app.orchestration.stages import recorded_stages
from app.parsers.oracle_parser import parse_sources_detailed
from app.reporting.run_report import render_run_report
from tests import test_human_fix as human_fix
from tests.test_human_fix import target  # noqa: F401 - a fixture
from tests.test_pipeline_engine import FakeStages, run, statuses

FIXTURE = Path(__file__).parent / "fixtures" / "migration_run_sample.json"
T, LONE, CNT, OTHER = "table:legacy.t", "table:legacy.lone", "function:legacy.cnt_t", "function:legacy.cnt_lone"
TABLES = "CREATE TABLE t (id NUMBER(4), code VARCHAR2(9));\nCREATE TABLE lone (id NUMBER(4) PRIMARY KEY);\n"
PASSED, REVIEW, HUMAN = "passed", "passed_needs_review", "needs_human"


def count(name: str, table: str) -> str:
    return (f"CREATE OR REPLACE FUNCTION {name} RETURN NUMBER AS v NUMBER; BEGIN\n"
            f"  SELECT COUNT(*) INTO v FROM {table}; RETURN v; END;\n/\n")


CODE = count("cnt_t", "t") + count("cnt_lone", "lone")
ADD_COLUMN = "ALTER TABLE t DROP COLUMN note;\n"


def result_of(ddl: str, code: str = CODE, **kwargs):
    result = run({"1.sql": ddl, "2.sql": code}, stages=FakeStages(**kwargs))
    assert result.status is RunStatus.COMPLETED
    return result


def reason(result, object_id: str) -> str:
    return next(o.reason for o in result.objects if o.object_id == object_id)


# ================================================================== the table itself

@pytest.mark.parametrize("statement, what", [
    (ADD_COLUMN, "ALTER TABLE"),
    ("ALTER TABLE t RENAME COLUMN code TO c;\n", "ALTER TABLE"),
    ("ALTER TABLE t DROP COLUMN code;\n", "ALTER TABLE"),
    ("alter table legacy.t DROP COLUMN note;\n", "ALTER TABLE"),
    ('ALTER TABLE "T" DROP COLUMN note;\n', "ALTER TABLE"),
    ("CREATE INDEX t_ix ON t (UPPER(code));\n", "CREATE INDEX"),
    ("CREATE BITMAP INDEX t_ix ON t (code);\n", "CREATE BITMAP INDEX"),
    ("CREATE INDEX t_ix ON t (code) INDEXTYPE IS ctxsys.context;\n", "CREATE INDEX"),
    ('ALTER TABLE"T" DROP COLUMN note;\n', "ALTER TABLE"),
    ("ALTER TABLE t RENAME CONSTRAINT a TO b DROP COLUMN x;\n", "ALTER TABLE"),
    # the upload has nothing of the schema PROD, but it has a table of that name
    ("ALTER TABLE prod.t ADD CONSTRAINT t_pk PRIMARY KEY (id);\n", "ALTER TABLE"),
    ("CREATE UNIQUE INDEX prod.t_ux ON prod.t (code);\n", "CREATE UNIQUE INDEX"),
    ("DROP TABLE t;\n", "DROP TABLE"),
    ("RENAME t TO t2;\n", "RENAME"),
])
def test_a_table_that_an_unread_statement_changes_needs_a_sign_off(statement, what):
    result = result_of(TABLES + statement)
    assert statuses(result) == {T: REVIEW, CNT: REVIEW, LONE: PASSED, OTHER: PASSED}
    said = reason(result, T)
    assert said.startswith("Needs sign-off: ") and f"{what} (1.sql line 3)" in said
    assert "not verified to match the Oracle definition" in said
    assert "as the Oracle DDL defines it" not in said


@pytest.mark.parametrize("statement", [
    "ALTER TABLE t ADD CONSTRAINT t_ck CHECK (id > 0);\n", "ALTER TABLE t ADD UNIQUE (code);\n",
    "ALTER TABLE t ADD CONSTRAINT t_fk FOREIGN KEY (id) REFERENCES lone (id);\n", "ALTER TABLE t MODIFY code NOT NULL;\n",
    'ALTER TABLE"T"ADD CONSTRAINT t_pk PRIMARY KEY (id);\n', 'CREATE UNIQUE INDEX"T_UX"ON"T"(code);\n',
    "DROP INDEX t_ux;\nCREATE UNIQUE INDEX IF NOT EXISTS t_ux ON t (code);\n",
])
def test_a_constraint_that_was_read_in_full_asks_for_nothing(statement):
    """The table's own check compares it (test_lost_constraints.py)."""
    assert parse_sources_detailed({"1.sql": TABLES + statement}).unread == ()
    assert set(statuses(result_of(TABLES + statement)).values()) == {PASSED}


@pytest.mark.parametrize("statement, status", [
    ("ALTER TABLE t DROP COLUMN x ADD UNIQUE (code);\n", HUMAN), ("ALTER TABLE t ADD CONSTRAINT c UNIQUE (code) DISABLE;\n", HUMAN),
    ("CREATE UNIQUE INDEX t_ux ON t (UPPER(code));\n", HUMAN), ("ALTER TABLE prod.t ADD UNIQUE (code);\n", REVIEW),
])
def test_a_constraint_that_was_not_read_in_full_stays_listed(statement, status):
    assert len(parse_sources_detailed({"1.sql": TABLES + statement}).unread) == 1
    assert statuses(result_of(TABLES + statement))[T] == status


def test_a_table_read_only_in_part_never_passes():
    """The parser ends a table at a line that ends in a semicolon, also inside a string: the key is lost."""
    ddl = (TABLES.replace("code VARCHAR2(9)", "code VARCHAR2(9) DEFAULT 'a;\nb', PRIMARY KEY (id)"))
    [found] = parse_sources_detailed({"1.sql": ddl}).unread
    assert found.partly
    result = result_of(ddl)
    assert statuses(result) == {T: HUMAN, CNT: "not_converted", LONE: PASSED, OTHER: PASSED}


def test_a_table_read_in_full_that_matches_still_passes():
    result = result_of(TABLES)
    assert set(statuses(result).values()) == {PASSED}


@pytest.mark.parametrize("statement", [
    "INSERT INTO t VALUES (1, 'a');\n", "GRANT SELECT ON t TO app;\n", "COMMENT ON TABLE t IS 'x';\n", "COMMIT;\n",
    "CREATE TYPE ty AS OBJECT (a NUMBER);\n/\n", "CREATE MATERIALIZED VIEW mv AS SELECT * FROM t;\n",
    "CREATE GLOBAL TEMPORARY TABLE tmp (id NUMBER);\n", "ALTER TABLE elsewhere ADD x NUMBER;\n",
    "TRUNCATE TABLE t;\n", "ALTER INDEX t_ix REBUILD;\n", "SET DEFINE OFF\n", "PROMPT made\n",
    "CREATE INDEX t_ix ON t (code);\n", "CREATE INDEX t_ix\n  ON legacy.t (code DESC, id)\n  TABLESPACE users NOLOGGING;\n",
    "CREATE INDEX t_ix ON t (code);\nDROP INDEX t_ix;\n", "DROP INDEX elsewhere_ix;\n",
    "ALTER TABLE t RENAME CONSTRAINT a TO b;\n",
    "ALTER SESSION SET NLS_DATE_FORMAT = 'DD-MON-RR' NLS_LANGUAGE = AMERICAN;\n",
    "ALTER SESSION SET EVENTS '10150 TRACE NAME CONTEXT FOREVER, LEVEL 1';\n", "ALTER SESSION ENABLE PARALLEL DML;\n",
])
def test_a_statement_that_changes_no_uploaded_definition_downgrades_nothing(statement):
    assert set(statuses(result_of(TABLES + statement)).values()) == {PASSED}


def test_a_change_to_a_table_with_a_name_no_id_can_hold_refuses_the_upload():
    """Nothing says for certain which objects that name concerns (unsupported_names.py)."""
    with pytest.raises(MigrationInputError, match="uses a name it cannot handle"):
        result_of(TABLES + 'ALTER TABLE "MY TAB" ADD x NUMBER;\n')


def test_dropping_an_object_before_it_is_created_is_only_the_usual_clean_up():
    assert set(statuses(result_of("DROP TABLE t;\n" + TABLES)).values()) == {PASSED}


def test_a_unique_index_that_is_also_dropped_needs_a_person():
    result = result_of(TABLES + "CREATE UNIQUE INDEX t_ux ON t (code);\nDROP INDEX t_ux;\n")
    assert statuses(result) == {T: HUMAN, CNT: "not_converted", LONE: PASSED, OTHER: PASSED}


@pytest.mark.parametrize("statement", ["ALTER INDEX t_ux UNUSABLE;\n", "ALTER INDEX t_ux RENAME TO x;\n"])
def test_what_happens_to_a_unique_index_happens_to_its_table(statement):
    result = result_of(TABLES + "CREATE UNIQUE INDEX t_ux ON t (code);\n" + statement)
    assert statuses(result) == {T: REVIEW, CNT: REVIEW, LONE: PASSED, OTHER: PASSED}
    assert statement.split(" t_ux")[0] + " (1.sql line 4)" in reason(result, T)


@pytest.mark.parametrize("files, certain", [
    ({"00_drop.sql": "DROP TABLE t;\n", "01_tables.sql": TABLES}, True),
    ({"02_drop.sql": "DROP TABLE t;\n", "01_tables.sql": TABLES}, False),
    ({"drop.sql": "DROP TABLE t;\n", "tables.sql": TABLES}, False),
    ({"a/00_drop.sql": "DROP TABLE t;\n", "b/01_tables.sql": TABLES}, False),
    ({"install.sql": "@@drop\n@@tables.sql\n", "drop.sql": "DROP TABLE t;\n", "tables.sql": TABLES}, True),
    ({"install.sql": "@@tables.sql\n@@drop.sql\n", "drop.sql": "DROP TABLE t;\n", "tables.sql": TABLES}, False),
    # what a script runs counts for more than the numbers
    ({"install.sql": "@@01_t.sql\n@@00_d.sql\n", "00_d.sql": "DROP TABLE t;\n", "01_t.sql": TABLES}, False),
    ({"install.sql": "@@00_d.sql\n", "00_d.sql": "DROP TABLE t;\n", "01_t.sql": TABLES}, False),
    # the drop runs once more, after the table or nobody knows when
    ({"install.sql": "@@drop\n@@tables\n@@more\n", "more.sql": "@@drop\n", "drop.sql": "DROP TABLE t;\n", "tables.sql": TABLES}, False),
    ({"install.sql": "@@drop\n@@tables\n", "remove.sql": "@@drop\n", "drop.sql": "DROP TABLE t;\n", "tables.sql": TABLES}, False),
    ({"install.sql": "@@drop\n@@tables\n", "again.sql": "@@drop\n@@tables\n", "drop.sql": "DROP TABLE t;\n", "tables.sql": TABLES}, True),
    # sorted by name, 10 comes before 9, and 1-drop may come after 10-tables
    ({"9_drop.sql": "DROP TABLE t;\n", "10_tables.sql": TABLES}, False),
    ({"1-drop.sql": "DROP TABLE t;\n", "10-tables.sql": TABLES}, False),
    ({"9_drop.sql": "DROP TABLE t;\n", "91_tables.sql": TABLES}, False),
    ({"09_drop.sql": "DROP TABLE t;\n", "10_tables.sql": TABLES}, True),
])
def test_a_drop_in_another_file_is_clean_up_only_when_it_certainly_runs_first(files, certain):
    result = run(files, stages=FakeStages())
    assert statuses(result) == {T: PASSED if certain else REVIEW, LONE: PASSED}


@pytest.mark.parametrize("line, in_upload", [
    ("@@2.sql\n", True), ("@2\n", True), ("START 2.sql\n", True), ("@@3.sql\n", False), ("@@2.sql t\n", False),
    ("@@&name\n", False),
])
def test_a_script_of_the_upload_is_read_itself(line, in_upload):
    assert set(statuses(result_of(TABLES + line)).values()) == {PASSED if in_upload else REVIEW}


def test_enabling_a_trigger_matters_only_when_it_was_created_disabled():
    trigger = "CREATE TRIGGER trg BEFORE INSERT ON t FOR EACH ROW {}BEGIN :NEW.code := 'a'; END;\n/\nALTER TRIGGER trg ENABLE;\n"
    assert set(statuses(result_of(TABLES, CODE + trigger.format(""))).values()) == {PASSED}
    assert statuses(result_of(TABLES, CODE + trigger.format("DISABLE ")))["trigger:legacy.trg"] == REVIEW


def test_a_schema_of_the_upload_is_taken_at_its_word():
    """HR is in the upload and has no table T: legacy.t is another table."""
    result = result_of(TABLES + "CREATE TABLE hr.other (id NUMBER);\nALTER TABLE hr.t ADD x NUMBER;\n")
    assert statuses(result)[T] == statuses(result)[CNT] == PASSED


# ================================================================== a foreign key concerns two tables

DELETES = "CREATE PROCEDURE del_lone AS BEGIN\n  DELETE FROM lone WHERE id = 1;\nEND;\n/\n"


@pytest.mark.parametrize("statement, holder", [
    ("ALTER TABLE prod.t\n  ADD CONSTRAINT t_fk\n  FOREIGN KEY (id)\n  REFERENCES legacy.lone ON DELETE CASCADE;\n", T),
    ('ALTER TABLE prod.t ADD FOREIGN KEY (id) REFERENCES legacy."LONE"ON DELETE SET NULL;\n', T),
    ("ALTER TABLE prod.t ADD FOREIGN KEY (id) REFERENCES prod.lone;\n", T),
    ("ALTER TABLE elsewhere ADD FOREIGN KEY (id) REFERENCES lone;\n", "table:legacy.elsewhere"),
])
def test_code_that_deletes_from_the_referenced_table_needs_a_sign_off(statement, holder):
    result = result_of(TABLES + statement, CODE + DELETES)
    found = statuses(result)
    assert found["procedure:legacy.del_lone"] == REVIEW and found[LONE] == found[OTHER] == PASSED
    assert f"{holder}, changed by ALTER TABLE (1.sql line 3" in reason(result, "procedure:legacy.del_lone")


def test_updating_the_key_of_the_referenced_table_needs_a_sign_off_too():
    table = TABLES.replace("PRIMARY KEY)", "PRIMARY KEY, note VARCHAR2(9))")
    code = "".join(f"CREATE PROCEDURE {n} AS BEGIN\n  UPDATE lone SET {c} = NULL;\nEND;\n/\n" for n, c in (("a", "id"), ("b", "note")))
    found = statuses(result_of(table + "ALTER TABLE away ADD FOREIGN KEY (id) REFERENCES lone;\n", CODE + code))
    assert found["procedure:legacy.a"] == REVIEW and found["procedure:legacy.b"] == PASSED


# ================================================================== a known problem stays a problem

def test_a_known_mismatch_still_needs_a_person():
    ddl = "CREATE TABLE t (id NUMBER(4), body XMLTYPE);\nCREATE TABLE lone (id NUMBER(4) PRIMARY KEY);\n" + ADD_COLUMN
    result = result_of(ddl)
    assert statuses(result)[T] == HUMAN and statuses(result)[CNT] != PASSED
    assert statuses(result)[OTHER] == PASSED


def test_a_failing_routine_on_such_a_table_still_needs_a_person():
    result = result_of(TABLES + ADD_COLUMN, fail={CNT})
    assert statuses(result) == {T: REVIEW, CNT: HUMAN, LONE: PASSED, OTHER: PASSED}


# ================================================================== what depends on it

def test_everything_that_depends_on_the_table_needs_the_sign_off_and_names_it():
    ddl = (TABLES + "CREATE TABLE kid (id NUMBER(4) PRIMARY KEY, t_id NUMBER(4) REFERENCES t (id));\n" + ADD_COLUMN)
    code = (CODE + "CREATE VIEW v_t AS SELECT id FROM t;\n/\n" + count("cnt_view", "v_t")
            + "CREATE OR REPLACE TRIGGER trg BEFORE INSERT ON t FOR EACH ROW BEGIN :NEW.code := 'a'; END;\n/\n")
    result = result_of(ddl, code)
    assert statuses(result) == {
        T: REVIEW, "table:legacy.kid": REVIEW, CNT: REVIEW, "view:legacy.v_t": REVIEW, "function:legacy.cnt_view": REVIEW,
        "trigger:legacy.trg": REVIEW, LONE: PASSED, OTHER: PASSED}
    for user in ("table:legacy.kid", CNT, "view:legacy.v_t", "function:legacy.cnt_view", "trigger:legacy.trg"):
        assert f"{T}, changed by ALTER TABLE (1.sql line 4)" in reason(result, user)


@pytest.mark.parametrize("statement, object_id", [
    ("DROP TRIGGER trg;\n", "trigger:legacy.trg"), ("DROP FUNCTION cnt_t;\n", CNT), ("DROP VIEW v_t;\n", "view:legacy.v_t"),
])
def test_other_kinds_of_objects_are_covered_too(statement, object_id):
    code = (CODE + "CREATE VIEW v_t AS SELECT id FROM t;\n/\n"
            "CREATE OR REPLACE TRIGGER trg BEFORE INSERT ON t FOR EACH ROW BEGIN :NEW.code := 'a'; END;\n/\n")
    result = result_of(TABLES, code + statement)
    assert statuses(result)[object_id] == REVIEW and statuses(result)[OTHER] == PASSED


def test_compiling_an_object_changes_nothing():
    assert set(statuses(result_of(TABLES, CODE + "ALTER FUNCTION cnt_t COMPILE;\n")).values()) == {PASSED}


def test_a_dropped_package_stops_its_routines():
    package = ("CREATE PACKAGE p AS\n  FUNCTION f RETURN NUMBER;\nEND p;\n/\nCREATE PACKAGE BODY p AS\n"
               "  FUNCTION f RETURN NUMBER IS\n  BEGIN\n    RETURN 1;\n  END f;\nEND p;\n/\n")
    result = result_of(TABLES, CODE + package + "DROP PACKAGE p;\n")
    assert statuses(result)["function:legacy.p.f"] == "not_converted" and statuses(result)[CNT] == PASSED


# ================================================================== scope: everything, or a refusal

@pytest.mark.parametrize("statement", [
    "BEGIN EXECUTE IMMEDIATE 'ALTER TABLE t ADD x NUMBER'; END;\n/\n", "EXEC fix_all\n", "@more.sql\n",
    "ALTER SESSION SET CURRENT_SCHEMA = hr;\n", "ALTER SESSION SET NLS_LENGTH_SEMANTICS = CHAR;\n",
    "ALTER SESSION SET NLS_LANGUAGE = AMERICAN CURRENT_SCHEMA = hr;\n", "FROBNICATE TABLE t;\n",
])
def test_a_statement_that_can_change_anything_asks_for_a_sign_off_of_everything(statement):
    result = result_of(TABLES + statement)
    assert set(statuses(result).values()) == {REVIEW}
    assert "(1.sql line 3" in reason(result, LONE)


@pytest.mark.parametrize("statement", [
    "ALTER TABLE a.b.t ADD x NUMBER;\n", "ALTER TABLE ;\n", "CREATE UNIQUE INDEX t_ux (code);\n",
])
def test_a_change_whose_target_cannot_be_read_never_passes(statement):
    with pytest.raises(MigrationInputError, match="1.sql line 3: .*cannot read which one.*Nothing was migrated"):
        result_of(TABLES + statement)


def test_a_name_that_may_be_a_synonym_can_mean_any_object():
    result = result_of(TABLES + "CREATE SYNONYM s FOR t;\nALTER TABLE s DROP COLUMN x;\n")
    assert PASSED not in statuses(result).values()


# ================================================================== the counts, the reports and the exit code

def migrate_script():
    path = Path(__file__).resolve().parents[2] / "scripts" / "migrate.py"
    spec = importlib.util.spec_from_file_location("migrate_script_sign_off", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_counts_the_json_and_the_exit_code_keep_the_sign_off_apart():
    result = result_of(TABLES + ADD_COLUMN)
    counts = result.metrics.objects
    assert (counts.total, counts.passed, counts.passed_needs_review) == (4, 2, 2)
    assert result.contract_version == CONTRACT_VERSION == "0.11"
    stored = result.model_dump(mode="json")
    assert MigrationRun.model_validate(stored) == result
    assert {o["object_id"]: o["status"] for o in stored["objects"]}[T] == REVIEW
    code, said = migrate_script().exit_status(result)
    assert code == 3 and "2 object(s) await" in said
    assert migrate_script().exit_status(result_of(TABLES))[0] == 0


def test_the_html_report_never_says_that_nothing_is_left():
    page = render_run_report(result_of(TABLES + ADD_COLUMN))
    assert "ALTER TABLE (1.sql line 3)" in page and "passed, needs sign-off" in page
    assert "2 of 4 objects passed what could be checked but still need a person&#x27;s sign-off" in page \
        or "2 of 4 objects passed what could be checked but still need a person's sign-off" in page
    assert "nothing needs a person" not in page and "Contract 0.11." in page
    clean = render_run_report(result_of(TABLES))
    assert "nothing needs a person" in clean and "what could be checked" not in clean


def test_an_object_without_a_test_still_says_what_was_not_read():
    result = run({"1.sql": TABLES + ADD_COLUMN, "2.sql": CODE}, stages=FakeStages(), tests_for=lambda *a: [])
    assert "it depends on what PixelVyne did not read completely" in reason(result, CNT)
    assert render_run_report(result).count("changed by ALTER TABLE (1.sql line 3)") >= 2      # evidence and overview


# ================================================================== contract 0.9 and the runs of 0.8

def stored_08() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8")) | {"contract_version": "0.8"}


def test_a_run_of_0_8_loads_and_renders_unchanged():
    stored = stored_08()
    before = json.dumps(stored, sort_keys=True)
    loaded = MigrationRun.model_validate(stored)
    assert json.dumps(loaded.model_dump(mode="json"), sort_keys=True) == before        # its version too
    page = migration_runs.report_html(stored)
    assert "Contract 0.8." in page and "Contract 0.11." not in page
    assert json.dumps(stored, sort_keys=True) == before


def move(stored: dict, outcome: dict, status: str) -> None:
    """Another status for this outcome, with metrics that agree."""
    for counts in (stored["metrics"]["objects"], stored["metrics"]["by_type"][outcome["type"]]):
        counts[outcome["status"]] -= 1
        counts[status] += 1
    outcome["status"] = status


def with_table_status(stored: dict, status: str) -> dict:
    table = next(o for o in stored["objects"] if o["type"] == "table" and o["status"] == PASSED)
    move(stored, table, status)
    return stored


def test_a_run_of_0_8_is_still_held_to_the_rules_of_0_8():
    stored = with_table_status(stored_08(), REVIEW)
    with pytest.raises(ValidationError, match="the schema result makes it"):
        MigrationRun.model_validate(stored)
    assert MigrationRun.model_validate(stored | {"contract_version": "0.11"})


def test_a_table_that_is_not_ready_can_never_be_said_to_pass():
    stored = result_of("CREATE TABLE t (id NUMBER(4), body XMLTYPE);\nCREATE TABLE lone (id NUMBER(4));\n").model_dump(mode="json")
    table = next(o for o in stored["objects"] if o["object_id"] == T)
    assert table["status"] == HUMAN
    move(stored, table, REVIEW)
    stored["metrics"]["needs_human"] = []
    with pytest.raises(ValidationError, match="the schema result makes it"):
        MigrationRun.model_validate(stored)


@pytest.mark.parametrize("version", ["0.7", "0.12", "1.0", None])
def test_a_run_of_any_other_version_is_refused_with_a_message(version):
    with pytest.raises(migration_runs.UnreadableRun, match="cannot turn into a report.*JSON download still works"):
        migration_runs.report_html(stored_08() | {"contract_version": version})
    if version:
        with pytest.raises(ValidationError, match="must be migrated"):
            MigrationRun.model_validate(stored_08() | {"contract_version": version})


def test_status_values_are_the_contracts():
    assert (PASSED, REVIEW, HUMAN) == tuple(s.value for s in (ObjectStatus.PASSED, ObjectStatus.PASSED_NEEDS_REVIEW,
                                                               ObjectStatus.NEEDS_HUMAN))


# ================================================================== on PostgreSQL, with the real check of the target

EMPLOYEES, TRIGGER = "table:legacy.employees", human_fix.TRIGGER
UNREAD = {"99_keys.sql": "ALTER TABLE employees DROP COLUMN note;\n"}


def on_postgres(env, stages):
    files = [SourceFile.of(name, text) for name, text in (human_fix.SAMPLE | UNREAD).items()]
    return files, PipelineEngine(stages, oracle_answers="recorded").run_migration(
        files, MigrationOptions(max_repair_attempts=1), env, schema=PreparedTargetSchema(), run_id="signoff")


def test_the_sample_with_an_unread_constraint_on_postgres(target):
    _, result = on_postgres(target, recorded_stages)
    ends = statuses(result)
    assert ends[EMPLOYEES] == REVIEW and ends["table:legacy.departments"] == PASSED
    assert ends["function:legacy.get_emp_grade"] == REVIEW and ends["sequence:legacy.payroll_run_seq"] == PASSED
    assert "ALTER TABLE (99_keys.sql line 1)" in reason(result, EMPLOYEES)
    assert migrate_script().exit_status(result)[0] in (1, 3)


def test_a_target_that_differs_still_stops_the_run(target):
    import psycopg
    with psycopg.connect(human_fix.ADMIN_URL.rsplit("/", 1)[0] + "/" + target.database_name, autocommit=True) as admin:
        admin.execute("ALTER TABLE employees DROP COLUMN base_salary CASCADE")
    _, result = on_postgres(target, recorded_stages)
    assert result.status is RunStatus.NOT_RUN and statuses(result)[EMPLOYEES] not in (PASSED, REVIEW)


def test_a_fix_verified_against_such_a_table_is_not_plainly_verified(target):
    files, broken = on_postgres(target, human_fix.broken_stages)
    (ticket,) = [t for t in broken.tickets if t.object_id == TRIGGER]
    result = verify_fix(broken, ticket.ticket_id, human_fix.GOOD, sources=files, env=target, engine=human_fix._engine())
    assert result.status is TicketStatus.VERIFIED_IMPACT_INCOMPLETE
    assert f"{EMPLOYEES}, changed by ALTER TABLE (99_keys.sql line 1)" in result.reason
    assert result.retested and PASSED not in {r.after for r in result.retested}
