"""A column that ALTER TABLE adds or changes is part of its table (approved by the project's reviewer, 30 Dec).

Only CREATE TABLE's columns were read, so a target that correctly had a column added later differed from the upload and
stopped the whole run. ADD and MODIFY of columns are read now. What is not read, or depends on an order that nobody
knows, leaves the table for a person: nothing in such a statement is lost behind the part that was read.

Oracle's answers are stood in. Database tests need PV_TEST_ADMIN_URL.
"""

from __future__ import annotations

import pytest

from app.contracts import MigrationInputError, ObjectStatus, RunStatus
from app.migration.plsql_translator import column_types_from_ddl
from app.migration.prepared_target import oracle_tables_by_schema
from app.migration.table_constraints import statements
from app.migration.table_reach import foreign_keys
from app.parsers.oracle_parser import parse_sources, uploaded_column_names
from tests.test_foreign_key_isolation import (
    CNT_EMP,
    CNT_LONE,
    DEPT,
    EMP,
    LONE,
    PG_DEPT,
    PG_LONE,
    blocked,
    offline,
    on_postgres,
    passed,
)
from tests.test_target_column_checks import planned

PLAIN = "CREATE TABLE emp (id NUMBER(4) NOT NULL, d NUMBER(4) DEFAULT 1, v VARCHAR2(9));\n"
ID, D, V = "id numeric(4) NOT NULL", "d numeric(4) DEFAULT 1", "v varchar(9)"


def target(*items: str) -> str:
    return f"{PG_LONE}{PG_DEPT}CREATE TABLE public.emp ({', '.join(items)});"


FK = "FOREIGN KEY (e) REFERENCES hr_target.dept (id)"
#: {what: (the ALTER TABLE statements, the right target, a target that differs, a word of the reason)}
READ = {
    "add": ("ALTER TABLE emp ADD e DATE;", (ID, D, V, "e timestamp(0)"), (ID, D, V), "missing: e"),
    "add-other-type": ("ALTER TABLE emp ADD e DATE;", (ID, D, V, "e timestamp(0)"), (ID, D, V, "e text"), "e is text"),
    "add-several": ("ALTER TABLE emp ADD (e NUMBER(6,2) DEFAULT 0 NOT NULL, f VARCHAR2(20 CHAR));",
                    (ID, D, V, "e numeric(6,2) DEFAULT 0 NOT NULL", "f varchar(20)"),
                    (ID, D, V, "e numeric(6,2) NOT NULL", "f varchar(20)"), "e has default none"),
    "add-twice-in-one": ("ALTER TABLE emp ADD e DATE ADD (f DATE) MODIFY v NOT NULL;",
                         (ID, D, "v varchar(9) NOT NULL", "e timestamp(0)", "f timestamp(0)"),
                         (ID, D, V, "e timestamp(0)", "f timestamp(0)"), "v allows NULL"),
    "add-with-key": ("ALTER TABLE emp ADD e NUMBER(4) CONSTRAINT k REFERENCES hr.dept (id);",
                     (ID, D, V, "e numeric(4)", FK), (ID, D, V, "e numeric(4)"), "foreign key (e)"),
    "add-and-key": ("ALTER TABLE emp ADD (e NUMBER(4), CONSTRAINT k UNIQUE (e, d));",
                    (ID, D, V, "e numeric(4)", "UNIQUE (e, d)"), (ID, D, V, "e numeric(4)"), "unique keys"),
    "add-then-key": ("ALTER TABLE emp ADD e NUMBER(4) ADD CONSTRAINT c CHECK (e > 0);",
                     (ID, D, V, "e numeric(4)", "CHECK (e > 0)"), (ID, D, V, "e numeric(4)"), "CHECK (e > 0)"),
    "key-then-modify": ("ALTER TABLE emp ADD CONSTRAINT k UNIQUE (d) MODIFY (v VARCHAR2(20));",
                        (ID, D, "v varchar(20)", "UNIQUE (d)"), (ID, D, V, "UNIQUE (d)"), "v is character varying(9)"),
    "key-elsewhere": ("ALTER TABLE emp ADD UNIQUE (e);\nALTER TABLE emp ADD e NUMBER(4);",
                      (ID, D, V, "e numeric(4)", "UNIQUE (e)"), (ID, D, V, "e numeric(4)"), "unique keys"),
    "modify-type": ("ALTER TABLE emp MODIFY d NUMBER(8);", (ID, "d numeric(8) DEFAULT 1", V), (ID, D, V), "d is numeric(4"),
    "modify-keeps-not-null": ("ALTER TABLE emp MODIFY (id NUMBER(8));", ("id numeric(8) NOT NULL", D, V),
                              ("id numeric(8)", D, V), "id allows NULL"),
    "modify-default": ("ALTER TABLE emp MODIFY d DEFAULT 5;", (ID, "d numeric(4) DEFAULT 5", V), (ID, D, V), "d has default 1"),
    "modify-no-default": ("ALTER TABLE emp MODIFY d DEFAULT NULL;", (ID, "d numeric(4)", V), (ID, D, V), "d has default 1"),
    "modify-all": ("ALTER TABLE emp MODIFY (d NUMBER(8) DEFAULT 5 NOT NULL, v VARCHAR2(20) UNIQUE);",
                   (ID, "d numeric(8) DEFAULT 5 NOT NULL", "v varchar(20) UNIQUE"),
                   (ID, "d numeric(8) DEFAULT 5 NOT NULL", "v varchar(20)"), "unique keys"),
    "modify-added": ("ALTER TABLE emp MODIFY e DATE;\nALTER TABLE emp ADD e NUMBER(4);",
                     (ID, D, V, "e timestamp(0)"), (ID, D, V, "e numeric(4)"), "e is numeric(4"),
    "modify-same-twice": ("ALTER TABLE emp MODIFY d NUMBER(8);\nALTER TABLE emp MODIFY (d NUMBER(8) NOT NULL);",
                          (ID, "d numeric(8) DEFAULT 1 NOT NULL", V), (ID, D, V), "d is numeric(4"),
    "names": ('alter/*c*/table"LEGACY"."EMP"add"E" date -- done\n;', (ID, D, V, "e timestamp(0)"), (ID, D, V), "missing: e"),
    "strings": ("ALTER TABLE emp ADD (e VARCHAR2(9) DEFAULT 'a,); ADD', f VARCHAR2(9) DEFAULT 'it''s');",
                (ID, D, V, "e varchar(9) DEFAULT 'a,); ADD'", "f varchar(9) DEFAULT 'it''s'"),
                (ID, D, V, "e varchar(9) DEFAULT 'a'", "f varchar(9) DEFAULT 'it''s'"), "e has default"),
}


@pytest.mark.parametrize("change, right, wrong, reason", list(READ.values()), ids=list(READ))
def test_db_a_changed_column_is_compared_with_the_target(change, right, wrong, reason):
    ddl = DEPT + LONE + PLAIN + change + "\n"
    good = on_postgres(ddl, target(*right))
    assert good.status is RunStatus.COMPLETED, (good.problems, good.outcome(EMP).reason)
    if "UNIQUE (e, d)" in right:                         # ready, but NULLs in it differ (test_nullable_unique_keys.py)
        assert {good.outcome(i).status for i in (EMP, CNT_EMP)} == {ObjectStatus.PASSED_NEEDS_REVIEW}
    else:
        passed(good, EMP, CNT_EMP)
    passed(good, CNT_LONE)
    bad = on_postgres(ddl, target(*wrong))
    assert bad.status is RunStatus.NOT_RUN and bad.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    assert reason in bad.outcome(EMP).reason


#: {what: (the ALTER TABLE statements, a word of the reason)}: not read to the end, or it is not clear what comes last
NOT_READ = {
    "add-type": ("ALTER TABLE emp ADD e XMLTYPE;", "column e: Oracle type XMLTYPE"),
    "add-identity": ("ALTER TABLE emp ADD e NUMBER GENERATED ALWAYS AS IDENTITY;", "IDENTITY has no rule"),
    "add-virtual": ("ALTER TABLE emp ADD (e GENERATED ALWAYS AS (d + 1) VIRTUAL);", "column e"),
    "add-invisible": ("ALTER TABLE emp ADD (e NUMBER INVISIBLE);", "column e"),
    "add-default-on-null": ("ALTER TABLE emp ADD e NUMBER DEFAULT ON NULL 5;", "column e"),
    "add-no-type": ("ALTER TABLE emp ADD e;", "without a type"),
    "add-quoted": ('ALTER TABLE emp ADD "Amt" NUMBER;', "quoted name"),
    "add-no-brackets": ("ALTER TABLE emp ADD e NUMBER, f DATE;", "column e"),
    "add-disabled-key": ("ALTER TABLE emp ADD e NUMBER(4) UNIQUE DISABLE;", "is DISABLE"),
    "add-there": ("ALTER TABLE emp ADD v VARCHAR2(9);", "declared more than once"),
    "add-twice": ("ALTER TABLE emp ADD e DATE;\nALTER TABLE emp ADD e DATE;", "declared more than once"),
    "modify-missing": ("ALTER TABLE emp MODIFY e NUMBER;", "names e, which no statement declares"),
    "modify-null": ("ALTER TABLE emp MODIFY id NULL;", "MODIFY id NULL"),
    "modify-type-null": ("ALTER TABLE emp MODIFY (id NUMBER(8) NULL);", "MODIFY id NUMBER(8) NULL"),
    "modify-nothing": ("ALTER TABLE emp MODIFY d;", "MODIFY d"),
    "modify-identity": ("ALTER TABLE emp MODIFY id DROP IDENTITY;", "DROP IDENTITY"),
    "modify-invisible": ("ALTER TABLE emp MODIFY (d INVISIBLE);", "INVISIBLE"),
    "modify-encrypt": ("ALTER TABLE emp MODIFY (d ENCRYPT);", "column d"),
    "modify-quoted": ('ALTER TABLE emp MODIFY "d" NUMBER(8);', "quoted name"),
    "modify-two-types": ("ALTER TABLE emp MODIFY d NUMBER(8);\nALTER TABLE emp MODIFY d NUMBER(9);", "given two types"),
    "modify-two-defaults": ("ALTER TABLE emp MODIFY d DEFAULT 3;\nALTER TABLE emp MODIFY d DEFAULT 4;", "given two defaults"),
    "then-drop": ("ALTER TABLE emp ADD e DATE DROP COLUMN v;", "DROP COLUMN v"),
    "then-rename": ("ALTER TABLE emp ADD (e DATE) RENAME COLUMN v TO u;", "RENAME COLUMN v TO u"),
    "then-storage": ("ALTER TABLE emp ADD (e DATE) LOB (v) STORE AS x;", "LOB (v) STORE AS x"),
    "then-move": ("ALTER TABLE emp MODIFY (d NUMBER(8)) ENABLE ROW MOVEMENT;", "ENABLE ROW MOVEMENT"),
    "with-partition": ("ALTER TABLE emp ADD e DATE ADD PARTITION p VALUES LESS THAN (5);", "ADD PARTITION p"),
    "with-period": ("ALTER TABLE emp ADD (e DATE, PERIOD FOR p);", "PERIOD FOR p"),
    "with-log": ("ALTER TABLE emp ADD (e DATE) ADD SUPPLEMENTAL LOG DATA (ALL) COLUMNS;", "SUPPLEMENTAL LOG"),
    "dropped-later": ("ALTER TABLE emp ADD e DATE;\nALTER TABLE emp DROP COLUMN e;", "drop or rename its column e"),
    "dropped-in-brackets": ("ALTER TABLE emp DROP (v, d);\nALTER TABLE emp MODIFY d NUMBER(8);", "drop or rename its column d"),
    "unused-later": ("ALTER TABLE emp ADD e DATE;\nALTER TABLE emp SET UNUSED (e);", "drop or rename its column e"),
    "unused-one": ("ALTER TABLE emp ADD e DATE;\nALTER TABLE emp SET UNUSED COLUMN e;", "drop or rename its column e"),
    "renamed-later": ("ALTER TABLE emp ADD e DATE;\nALTER TABLE emp RENAME COLUMN e TO f;", "drop or rename its column e"),
    "renamed-to-it": ("ALTER TABLE emp RENAME COLUMN d TO e;\nALTER TABLE emp ADD d DATE;", "column d"),
}


@pytest.mark.parametrize("change, reason", list(NOT_READ.values()), ids=list(NOT_READ))
def test_what_is_not_read_to_the_end_needs_a_person_and_stops_only_its_users(change, reason):
    result = offline(DEPT + LONE + PLAIN + change + "\n")
    outcome = result.outcome(EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and reason in outcome.reason, outcome
    blocked(result, "cnt_emp")
    passed(result, "table:legacy.lone", CNT_LONE, "table:hr.dept")


def test_a_column_added_with_a_name_no_id_can_hold_refuses_the_upload():
    """What the name in such a statement stands for is not told apart (unsupported_names.used_names)."""
    with pytest.raises(MigrationInputError, match="uses a name it cannot handle"):
        offline(DEPT + LONE + PLAIN + 'ALTER TABLE emp ADD "MY AMT" NUMBER;\n')


@pytest.mark.parametrize("change", [
    "ALTER TABLE emp ADD PARTITION p VALUES LESS THAN (5);", "ALTER TABLE emp MODIFY PARTITION p NOLOGGING;",
    "ALTER TABLE emp ADD SUPPLEMENTAL LOG DATA (ALL) COLUMNS;", "ALTER TABLE emp MODIFY DEFAULT ATTRIBUTES TABLESPACE x;",
    "ALTER TABLE emp MODIFY LOB (v) (CACHE);", "ALTER TABLE emp ADD COLUMN e DATE;", "ALTER TABLE emp DROP COLUMN v;",
])
def test_what_is_no_column_is_not_taken_for_one(change):
    """Such a statement stays unread: ``complete`` tells the list of unread statements so."""
    [found] = statements(change)
    assert not found.changes and not found.complete and found.unread


def columns(*sources: str) -> dict[str, tuple]:
    table = oracle_tables_by_schema(sources)["legacy", "emp"]
    assert not table.problems()
    return {c.name: (c.oracle_type, c.not_null, c.default) for c in table.columns.values()}


def test_the_files_of_an_upload_can_stand_in_any_order():
    files = [PLAIN, "ALTER TABLE emp ADD e NUMBER(4);\n", "ALTER TABLE legacy.emp MODIFY (e NUMBER(8) DEFAULT 7 NOT NULL);\n"]
    assert columns(*files) == columns(*reversed(files)) == columns("".join(files))
    assert columns(*files)["e"] == ("NUMBER(8)", True, "7")


def test_an_older_table_of_the_same_name_is_not_the_one_of_the_upload():
    result = oracle_tables_by_schema(["ALTER TABLE emp ADD e DATE;\nDROP TABLE emp;\n" + PLAIN])["legacy", "emp"]
    assert any("before its CREATE TABLE" in p for p in result.problems())


def test_only_the_table_that_is_named_changes():
    ddl = (PLAIN + 'ALTER TABLE hr.emp ADD e DATE;\nALTER TABLE "Emp" ADD e DATE;\nALTER TABLE empx ADD e DATE;\n'
           "-- ALTER TABLE emp ADD e DATE;\nREM ALTER TABLE emp ADD e DATE;\nCREATE OR REPLACE PROCEDURE p AS BEGIN\n"
           "  EXECUTE IMMEDIATE 'ALTER TABLE emp ADD e DATE'; END;\n/\n")
    assert list(columns(ddl)) == ["id", "d", "v"]
    result = offline(DEPT + LONE + PLAIN + "ALTER TABLE dept ADD e DATE;\n")
    assert "without naming its schema" in result.outcome("table:hr.dept").reason


def test_code_sees_the_columns_of_another_file():
    """Its type for %TYPE, its name before a function of that name, and its foreign key."""
    objects = {o.object_id: o for o in parse_sources({
        "1.sql": PLAIN + DEPT, "2.sql": "ALTER TABLE emp ADD (e NUMBER(4) REFERENCES hr.dept, total DATE);\n"})}
    assert column_types_from_ddl([objects[EMP].source_code])["emp.total"] == "DATE"
    assert {"id", "e", "total"} <= uploaded_column_names(objects.values())
    assert [(k.columns, k.target) for k in foreign_keys(objects[EMP])] == [(("e",), "hr.dept")]
    assert "table:hr.dept" in objects[EMP].depends_on


def test_db_the_planned_target_holds_the_changed_columns_and_passes_its_own_check():
    ddl = DEPT + LONE + PLAIN + "ALTER TABLE emp ADD (e NUMBER(6) DEFAULT 5 NOT NULL, f DATE);\nALTER TABLE emp MODIFY d NUMBER(8);\n"
    plan = planned(ddl)
    assert not plan.refused
    result = on_postgres(ddl, " ".join(f"{s};" for s in plan.statements))
    assert result.status is RunStatus.COMPLETED, (result.problems, result.outcome(EMP).reason)
    passed(result, EMP, CNT_EMP)
