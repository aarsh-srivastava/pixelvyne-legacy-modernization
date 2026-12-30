"""No constraint of an uploaded table is lost without a word (D3 PR D: FK-1, FK-8, OC-01, OC-02).

The DDL reader left out every key without a name, every ALTER TABLE, CREATE UNIQUE INDEX and CHECK, and the whole
file when one constraint said ENABLE or USING INDEX. A target without them passed, or the right one stopped the run.
Now each is compared with the target, or its table needs a person and only what uses it waits.

Oracle's answers are stood in. Database tests need PV_TEST_ADMIN_URL.
"""

from __future__ import annotations

import random

import pytest

from app.contracts import ObjectStatus, RunStatus
from app.migration import check_rules
from app.migration.plsql_translator import column_types_from_ddl
from app.migration.prepared_target import oracle_tables_by_schema
from app.migration.table_constraints import statements
from app.migration.table_reach import foreign_keys
from app.parsers.oracle_parser import parse_sources
from tests.test_foreign_key_isolation import (
    CNT_EMP,
    CNT_LONE,
    CODE,
    DEPT,
    EMP,
    LONE,
    PG_DEPT,
    PG_LONE,
    blocked,
    count,
    offline,
    on_postgres,
    passed,
)
from tests.test_target_column_checks import planned

COLUMNS = "id NUMBER(4) NOT NULL, d NUMBER(4), v VARCHAR2(9), w DATE, x DATE"
PLAIN = f"CREATE TABLE emp ({COLUMNS});\n"
PG_COLUMNS = "id numeric(4) NOT NULL, d numeric(4), v varchar(9), w timestamp(0), x timestamp(0)"


def with_item(item: str) -> str:
    return f"CREATE TABLE emp ({COLUMNS}, {item});\n"


def target(*items: str, after: str = "") -> str:
    return f"{PG_LONE}{PG_DEPT}CREATE TABLE public.emp ({', '.join([PG_COLUMNS, *items])}); {after}"


FK = "FOREIGN KEY (d) REFERENCES hr_target.dept (id)"
#: {what: (the Oracle DDL of emp, the target's constraint, a word of the reason when the target lacks it)}
KEPT = {
    "unnamed-primary": (with_item("PRIMARY KEY (id)"), "PRIMARY KEY (id)", "primary key"),
    "unnamed-unique": (with_item("UNIQUE (d, v)"), "UNIQUE (d, v)", "unique keys"),
    "unnamed-foreign": (with_item("FOREIGN KEY (d) REFERENCES hr.dept (id)"), FK, "foreign key (d)"),
    "no-space": (with_item('FOREIGN KEY(d)REFERENCES"HR"."DEPT"(id)'), FK, "foreign key (d)"),
    "no-space-on-column": ('CREATE TABLE emp (id NUMBER(4) NOT NULL, d NUMBER(4) REFERENCES"HR".dept, v VARCHAR2(9), w DATE, '
                           "x DATE);\n", FK, "foreign key (d)"),
    "alter-primary": (PLAIN + "ALTER TABLE emp ADD PRIMARY KEY (id);\n", "PRIMARY KEY (id)", "primary key"),
    "alter-named": (PLAIN + "ALTER TABLE legacy.emp ADD CONSTRAINT emp_pk PRIMARY KEY (id) USING INDEX TABLESPACE x ENABLE;\n",
                    "PRIMARY KEY (id)", "primary key"),
    "alter-unique": (PLAIN + 'alter table "EMP" add constraint u unique ("D");\n', "UNIQUE (d)", "unique keys"),
    "alter-foreign": (PLAIN + "ALTER TABLE emp ADD CONSTRAINT k FOREIGN KEY (d) REFERENCES hr.dept (id) ON DELETE CASCADE;\n",
                      FK + " ON DELETE CASCADE", "foreign key (d)"),
    "alter-before-create": ("ALTER TABLE emp ADD (CONSTRAINT k FOREIGN KEY (d) REFERENCES hr.dept (id));\n" + PLAIN, FK,
                            "foreign key (d)"),
    "alter-check": (PLAIN + "ALTER TABLE emp ADD CHECK (d > 0);\n", "CHECK (d > 0)", "CHECK (d > 0)"),
    "alter-comment": (PLAIN + "ALTER/* c */TABLE emp ADD/* c */UNIQUE(d) -- done\n;\n", "UNIQUE (d)", "unique keys"),
    "enable": (with_item("CONSTRAINT p PRIMARY KEY (id) ENABLE"), "PRIMARY KEY (id)", "primary key"),
    "using-index": (with_item("CONSTRAINT p PRIMARY KEY (id) USING INDEX PCTFREE 10 STORAGE (INITIAL 64K) TABLESPACE users "
                              "ENABLE VALIDATE"), "PRIMARY KEY (id)", "primary key"),
    "unique-index": (PLAIN + "CREATE UNIQUE INDEX i ON emp (d, v DESC) TABLESPACE users;\n", "UNIQUE (d, v)", "unique keys"),
    "check": (with_item("CHECK (d BETWEEN 1 AND 5 AND v IN ('A', 'B'))"), "CHECK (v = 'B' OR v = 'A'), CHECK (d <= 5 AND 1 <= d)",
              "CHECK ("),
    "check-dates": (with_item("CHECK (w <= x OR x IS NULL)"), "CHECK (x IS NULL OR x >= w)", "CHECK ("),
    "check-in-comment": (with_item("CHECK (d /* the > 0 */ <> 5)"), "CHECK (d <> 5)", "CHECK (d <> 5)"),
}


@pytest.mark.parametrize("ddl, constraint, reason", list(KEPT.values()), ids=list(KEPT))
def test_db_each_constraint_is_compared_with_the_target(ddl, constraint, reason):
    good = on_postgres(DEPT + LONE + ddl, target(constraint))
    assert good.status is RunStatus.COMPLETED, good.problems
    if constraint == "UNIQUE (d, v)":                    # ready, but NULLs in it differ (test_nullable_unique_keys.py)
        assert {good.outcome(i).status for i in (EMP, CNT_EMP)} == {ObjectStatus.PASSED_NEEDS_REVIEW}
    else:
        passed(good, EMP, CNT_EMP)
    passed(good, CNT_LONE)
    bad = on_postgres(DEPT + LONE + ddl, target())
    assert bad.status is RunStatus.NOT_RUN and bad.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    assert reason in bad.outcome(EMP).reason


@pytest.mark.parametrize("extra, after, reason", [
    ("CHECK (d > 0)", "", "CHECK (d > 0) is not in the Oracle DDL"),
    ("CHECK (length(v) > 2)", "", "cannot be compared"),
    ("CHECK (d > 0) NO INHERIT", "", "cannot be compared"),
    ("UNIQUE (d)", "", "unique keys"),
    ("EXCLUDE USING btree (d WITH =)", "", "cannot be compared"),
    ("UNIQUE NULLS NOT DISTINCT (d)", "", "NULLs in another way"),
    ("CHECK (v IS NOT NULL)", "", "v is NOT NULL"),
    ("", "CREATE UNIQUE INDEX i ON public.emp (d);", "unique keys"),
    ("", "CREATE UNIQUE INDEX i ON public.emp (upper(v));", "its unique index i"),
    ("", "CREATE UNIQUE INDEX i ON public.emp (d) WHERE d > 0;", "its unique index i"),
    ("", "ALTER TABLE public.emp ADD CHECK (d > 0) NOT VALID;", "cannot be compared"),
])
def test_db_a_target_that_refuses_more_than_oracle_is_a_difference(extra, after, reason):
    result = on_postgres(DEPT + LONE + PLAIN, target(*filter(None, [extra]), after=after))
    assert result.status is RunStatus.NOT_RUN and reason in result.outcome(EMP).reason


def test_db_what_says_the_same_twice_is_no_difference():
    """An index on the key's own columns, INCLUDE columns, a plain index, NOT NULL written as a CHECK."""
    ddl = (with_item("PRIMARY KEY (id), CHECK (v IS NOT NULL)") + "CREATE UNIQUE INDEX i ON emp (id);\n"
           "CREATE UNIQUE INDEX j ON emp (d);\nALTER TABLE emp ADD UNIQUE (d);\nCREATE INDEX n ON emp (w);\n"
           "ALTER TABLE emp MODIFY (d NOT NULL);\n")
    good = on_postgres(DEPT + LONE + ddl, target(
        "PRIMARY KEY (id)", after="CREATE UNIQUE INDEX k ON public.emp (d) INCLUDE (w); CREATE INDEX m ON public.emp (v); "
                                  "ALTER TABLE public.emp ALTER v SET NOT NULL, ADD CHECK (d IS NOT NULL);"))
    assert good.status is RunStatus.COMPLETED, (good.problems, good.outcome(EMP).reason)
    passed(good, EMP, CNT_EMP)


NO_RULE = {
    "disable": (with_item("FOREIGN KEY (d) REFERENCES hr.dept (id) DISABLE"), "is DISABLE"),
    "novalidate": (with_item("CONSTRAINT k FOREIGN KEY (d) REFERENCES hr.dept (id) ENABLE NOVALIDATE"), "is NOVALIDATE"),
    "deferrable": (with_item("CONSTRAINT p PRIMARY KEY (id) DEFERRABLE"), "is DEFERRABLE"),
    "deferred": (with_item("UNIQUE (d) INITIALLY DEFERRED"), "INITIALLY DEFERRED"),
    "alter-disable": (PLAIN + "ALTER TABLE emp ADD CONSTRAINT k UNIQUE (d) DISABLE;\n", "is DISABLE"),
    "alter-disable-later": (with_item("CONSTRAINT k UNIQUE (d)") + "ALTER TABLE emp DISABLE CONSTRAINT k;\n", "DISABLE CONSTRAINT k"),
    "alter-modify-constraint": (with_item("CONSTRAINT k UNIQUE (d)") + "ALTER TABLE emp MODIFY CONSTRAINT k DISABLE;\n",
                                "MODIFY CONSTRAINT k"),
    "alter-drop": (with_item("CONSTRAINT k UNIQUE (d)") + "ALTER TABLE emp DROP CONSTRAINT k;\n", "DROP CONSTRAINT k"),
    "alter-drop-key": (with_item("PRIMARY KEY (id)") + "ALTER TABLE emp DROP PRIMARY KEY CASCADE;\n", "DROP PRIMARY KEY"),
    "alter-new-column": (PLAIN + "ALTER TABLE emp ADD e NUMBER(4) REFERENCES hr.dept (id);\n", "e NUMBER(4) REFERENCES"),
    "alter-new-columns": (PLAIN + "ALTER TABLE emp ADD (e NUMBER(4), f NUMBER(4) UNIQUE);\n", "f NUMBER(4) UNIQUE"),
    "alter-null": (PLAIN + "ALTER TABLE emp MODIFY id NULL;\n", "MODIFY id NULL"),
    "alter-odd": (PLAIN + "ALTER TABLE emp ADD UNIQUE (d) SOMETHING;\n", "SOMETHING"),
    "unknown-column": (PLAIN + "ALTER TABLE emp ADD e NUMBER(4);\nALTER TABLE emp ADD UNIQUE (e);\n", "names e"),
    "two-primary": (with_item("PRIMARY KEY (id)") + "ALTER TABLE emp ADD PRIMARY KEY (d);\n", "two primary keys"),
    "function-index": (PLAIN + "CREATE UNIQUE INDEX i ON emp (UPPER(v));\n", "not on plain columns"),
    "check-function": (with_item("CHECK (MOD(d, 2) = 0)"), "CHECK (MOD(d, 2) = 0) has no rule"),
    "check-order-of-text": (with_item("CHECK (v > 'A')"), "has no rule"),
    "check-empty-text": (with_item("CHECK (v <> '')"), "has no rule"),
    "check-text-as-number": (with_item("CHECK (d > '5')"), "has no rule"),
    "check-date": (with_item("CHECK (w > DATE '2020-01-01')"), "has no rule"),
    "check-on-column": ("CREATE TABLE emp (id NUMBER(4) CHECK (id LIKE '1%'), d NUMBER(4));\n", "has no rule"),
    "column-called-constraint": ("CREATE TABLE emp (id NUMBER(4), constraint DATE NOT NULL);\n", "does not read"),
    "negative-scale": ("CREATE TABLE emp (id NUMBER(5,-2), d NUMBER(4));\n", "NUMBER(5,-2)"),
    "long-raw": ("CREATE TABLE emp (id NUMBER(4), d LONG RAW);\n", "LONG RAW"),
    "invisible": ("CREATE TABLE emp (id NUMBER(4), d NUMBER(4) INVISIBLE);\n", "INVISIBLE"),
    "alter-key-and-column": (PLAIN + "ALTER TABLE emp ADD (c NUMBER, CONSTRAINT k UNIQUE (d));\n", "ADD c NUMBER"),
    "alter-key-then-modify": (PLAIN + "ALTER TABLE emp ADD CONSTRAINT k UNIQUE (d) MODIFY (v VARCHAR2(20));\n", "MODIFY"),
    "alter-key-then-add": (PLAIN + "ALTER TABLE emp ADD UNIQUE (d) ADD (c NUMBER);\n", "ADD c NUMBER"),
    "alter-key-then-drop": (PLAIN + "ALTER TABLE emp ADD UNIQUE (d) DROP COLUMN v;\n", "DROP COLUMN v"),
    "alter-key-then-rename": (PLAIN + "ALTER TABLE emp ADD UNIQUE (d) RENAME COLUMN v TO u;\n", "RENAME COLUMN v TO u"),
    "alter-not-null-then-modify": (PLAIN + "ALTER TABLE emp MODIFY (d NOT NULL) MODIFY (v VARCHAR2(20));\n", "MODIFY"),
    "alter-column-then-key": (PLAIN + "ALTER TABLE emp MODIFY (v VARCHAR2(20)) ADD UNIQUE (d);\n", "does not read"),
    "alter-enable-then-drop": (PLAIN + "ALTER TABLE emp ADD UNIQUE (d) ENABLE CONSTRAINT x DROP COLUMN v;\n", "DROP COLUMN v"),
    "index-dropped": (PLAIN + "CREATE UNIQUE INDEX i ON emp (d);\nDROP INDEX legacy.i;\n", "also dropped"),
    "partition-system": ("CREATE TABLE emp (id NUMBER(4)) PARTITION BY SYSTEM;\n", "PARTITION BY SYSTEM"),
    "partition-reference": ("CREATE TABLE emp (id NUMBER(4)) PARTITION BY REFERENCE (k);\n", "PARTITION BY REFERENCE"),
    "partition-hash": ("CREATE TABLE emp (id NUMBER(4)) TABLESPACE u PARTITION BY HASH (id);\n", "PARTITION BY HASH"),
    "partition-list": ("CREATE TABLE emp (id NUMBER(4)) PARTITION BY LIST (id);\n", "PARTITION BY LIST"),
    "partition": ("CREATE TABLE emp (id NUMBER(4)) PARTITION BY RANGE (id) (PARTITION p VALUES LESS THAN (5));\n", "PARTITION"),
}


@pytest.mark.parametrize("ddl, reason", list(NO_RULE.values()), ids=list(NO_RULE))
def test_what_has_no_rule_needs_a_person_and_stops_only_its_users(ddl, reason):
    result = offline(DEPT + LONE + ddl)
    assert result.status is RunStatus.COMPLETED and result.problems == []
    outcome = result.outcome(EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and reason in outcome.reason, outcome
    blocked(result, "cnt_emp")
    passed(result, "table:legacy.lone", CNT_LONE, "table:hr.dept")


def test_db_a_table_without_a_rule_never_stops_the_run():
    result = on_postgres(DEPT + LONE + NO_RULE["check-function"][0], target())
    assert result.status is RunStatus.COMPLETED
    assert result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    passed(result, CNT_LONE)


@pytest.mark.parametrize("change", [
    "ALTER TABLE emp ADD CONSTRAINT k FOREIGN KEY (d) REFERENCES finance.dept (id);\n",
    "ALTER TABLE emp ADD FOREIGN KEY (d) REFERENCES hr.ghost (id);\n",
    'ALTER TABLE emp ADD FOREIGN KEY (d) REFERENCES"Hr".dept (id);\n',
    'ALTER TABLE emp ADD FOREIGN KEY (d) REFERENCES "MY DEPT" (id);\n',
])
def test_a_key_given_later_blocks_like_one_in_the_create_table(change):
    result = offline(DEPT + LONE + PLAIN + change)
    assert result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    blocked(result, "cnt_emp")
    passed(result, CNT_LONE)


def test_a_key_given_in_another_file_is_a_dependency():
    objects = {o.object_id: o for o in parse_sources({
        "1.sql": PLAIN, "2.sql": CODE + "\n\nALTER TABLE emp ADD FOREIGN KEY (d) REFERENCES hr.dept;\n", "3.sql": DEPT})}
    assert objects[EMP].depends_on == ["table:hr.dept"]
    assert [(k.columns, k.target) for k in foreign_keys(objects[EMP])] == [(("d",), "hr.dept")]
    assert "ALTER TABLE" not in objects["table:hr.dept"].source_code


def test_a_change_of_another_table_is_not_taken():
    """hr.emp, "Emp" and a table no file defines are not emp; a change in a string or a comment is none."""
    ddl = (PLAIN + "ALTER TABLE hr.emp ADD UNIQUE (d);\nALTER TABLE \"Emp\" ADD UNIQUE (d);\nALTER TABLE empx ADD UNIQUE (d);\n"
           "-- ALTER TABLE emp ADD UNIQUE (d);\nALTER TRIGGER emp DISABLE;\nCREATE OR REPLACE PROCEDURE p AS BEGIN\n"
           "  EXECUTE IMMEDIATE 'ALTER TABLE emp ADD UNIQUE (d)'; END;\n/\n")
    table = oracle_tables_by_schema([ddl])["legacy", "emp"]
    assert not table.unique and not table.problems()


def test_a_change_without_a_schema_that_can_only_mean_another_schemas_table_needs_a_person():
    result = offline(DEPT + LONE + "ALTER TABLE dept ADD UNIQUE (id);\n", count("cnt_lone", "lone"))
    assert result.outcome("table:hr.dept").status is ObjectStatus.NEEDS_HUMAN
    assert "without naming its schema" in result.outcome("table:hr.dept").reason


def keys(*sources: str):
    table = oracle_tables_by_schema(sources)["legacy", "emp"]
    return table.unique, table.problems()


@pytest.mark.parametrize("line", [
    "REM ALTER TABLE emp ADD UNIQUE (d);", "remark ALTER TABLE emp ADD UNIQUE (d)", "PROMPT CREATE UNIQUE INDEX i ON emp (d);",
    "PROMPT don't", "REM a /* b", 'PRO say "hi', "SET SQLPROMPT 'a;b'", "SPOOL it's.log", "@run don't.sql", "HOST echo 'x",
    "PROMPT a -\nb don't", "REM x;\nREM ALTER TABLE emp ADD UNIQUE (d);\nPROMPT y", "EXEC p('ALTER TABLE emp ADD UNIQUE (d)');",
])
@pytest.mark.parametrize("ends", ["\n", "\r\n"])
def test_a_sqlplus_command_is_no_sql_and_hides_none(line, ends):
    source = PLAIN + line + "\nALTER TABLE emp ADD UNIQUE (v);\n" + line + "\n"
    assert keys(source.replace("\n", ends)) == ({("v",)}, [])
    emp = {o.object_id: o for o in parse_sources({"1.sql": PLAIN, "2.sql": source.removeprefix(PLAIN)})}[EMP]
    assert keys(emp.source_code) == ({("v",)}, [])


def test_a_comment_opened_in_a_sqlplus_line_hides_no_key_from_what_it_blocks():
    """emp needs a person (LONG RAW) and loses rows when par does: what deletes from par must wait for emp."""
    ddl = ("CREATE TABLE par (id NUMBER(4) PRIMARY KEY);\nCREATE TABLE emp (id NUMBER(4), w LONG RAW);\nREM a /* b\n"
           "ALTER TABLE emp ADD CONSTRAINT k FOREIGN KEY (id) REFERENCES par (id) ON DELETE CASCADE;\n/* note */\n")
    code = "CREATE OR REPLACE FUNCTION del RETURN NUMBER AS BEGIN DELETE FROM par WHERE id = 1; RETURN 0; END;\n/\n"
    result = offline(ddl, code)
    assert result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    assert result.outcome("function:legacy.del").status is ObjectStatus.NOT_CONVERTED


def test_a_sqlplus_word_inside_a_statement_is_a_name():
    ddl = "CREATE TABLE emp (\nid NUMBER(4),\nrem VARCHAR2(9) DEFAULT 'a;\nPROMPT b',\nset_ NUMBER\n);\n"
    ddl += "ALTER TABLE emp ADD UNIQUE\n(\nrem\n);\n"
    assert keys(ddl) == ({("rem",)}, []) and len(oracle_tables_by_schema([ddl])["legacy", "emp"].columns) == 3
    unit = "CREATE OR REPLACE PROCEDURE p AS\nrem VARCHAR2(9);\nBEGIN\nrem := 'a\n;\n'; -- don't\nEND;\n/\n"
    assert keys(PLAIN + unit + "REM don't\nALTER TABLE emp ADD UNIQUE (d);\n") == ({("d",)}, [])


def test_a_dropped_index_is_not_demanded_and_one_made_again_is():
    create, drop = 'CREATE UNIQUE INDEX i ON emp (d);\n', 'DROP INDEX "I";\n'
    assert keys(PLAIN + drop + create) == ({("d",)}, [])
    for sources in [(PLAIN + create + drop,), (PLAIN + create, drop), (drop, create, PLAIN)]:
        assert "also dropped" in keys(*sources)[1][0]
    emp = {o.object_id: o for o in parse_sources({"1.sql": PLAIN + create, "2.sql": drop})}[EMP]
    assert "also dropped" in keys(emp.source_code)[1][0]


def test_an_index_dropped_under_a_later_name_is_not_demanded():
    create, rename, drop = "CREATE UNIQUE INDEX i ON emp (d);\n", 'ALTER INDEX legacy.i RENAME TO "J";\n', "DROP INDEX j;\n"
    assert keys(PLAIN + create + rename) == ({("d",)}, [])
    assert keys(PLAIN + rename + drop + create) == ({("d",)}, [])
    again = "ALTER INDEX j RENAME TO k;\nDROP INDEX k;\n"
    for sources in [(PLAIN + create + rename + drop,), (PLAIN + create + rename, drop), (PLAIN + create, rename + drop),
                    (PLAIN + create + drop, rename), (PLAIN + create + rename + again,), (PLAIN, create, rename, again)]:
        assert any("also dropped" in p for p in keys(*sources)[1]), sources
        files = {f"{n}.sql": s for n, s in enumerate(sources)}
        emp = {o.object_id: o for o in parse_sources(files)}[EMP]
        assert any("also dropped" in p for p in keys(emp.source_code)[1]), sources


def test_only_a_statement_read_to_its_end_is_complete():
    """What the list of unread statements must ask before it leaves one out."""
    read = "ALTER TABLE emp ENABLE CONSTRAINT k ADD UNIQUE (d) ADD CHECK (d > 0) RENAME CONSTRAINT a TO b;"
    assert statements(read)[0].complete
    for text in ["ALTER TABLE emp ADD c NUMBER;", "ALTER TABLE emp ADD UNIQUE (d) CACHE;", "ALTER TABLE emp DROP CONSTRAINT k;",
                 "ALTER TABLE emp ENABLE ROW MOVEMENT;", "ALTER TABLE emp MODIFY (v VARCHAR2(20));"]:
        assert not statements(text)[0].complete
    assert statements("ALTER TABLE IF EXISTS emp ADD UNIQUE (d);")[0].table == ("emp",)


@pytest.mark.parametrize("name", ["exclude", "like", "period", "foreign_id", "references_id", "primary_id", '"CHECK"', "check_no"])
def test_no_column_is_lost_or_taken_for_a_constraint(name):
    declared = oracle_tables_by_schema([f"CREATE TABLE emp (id NUMBER(4), {name} NUMBER(4));"])["legacy", "emp"]
    assert list(declared.columns) == ["id", name.strip('"').lower()] and not declared.problems()
    alone = oracle_tables_by_schema([f"CREATE TABLE emp (id NUMBER(4), {name});"])["legacy", "emp"]
    assert list(alone.columns) == ["id", name.strip('"').lower()] and "without a type" in alone.problems()[0]


def test_one_table_or_routine_does_not_hide_the_others_of_its_file():
    """SQLGlot reads a whole file or nothing: ENABLE, LONG RAW or a PL/SQL body lost every table beside it."""
    ddl = CODE + LONE + PLAIN.replace("NOT NULL", "NOT NULL ENABLE") + "CREATE TABLE odd (r LONG RAW);\n"
    tables = oracle_tables_by_schema([ddl])
    assert {name for _, name in tables} == {"lone", "emp", "odd"}
    assert tables["legacy", "emp"].columns["id"].not_null and not tables["legacy", "emp"].problems()
    assert column_types_from_ddl([ddl])["emp.w"] == "DATE"


def test_what_oracle_exports_is_read():
    """DBMS_METADATA's own spelling."""
    table = oracle_tables_by_schema(['''
      CREATE TABLE "LEGACY"."EMP" ("ID" NUMBER(4,0) NOT NULL ENABLE, "V" VARCHAR2(9 CHAR) DEFAULT 'a,)' NOT NULL ENABLE,
        CONSTRAINT "EMP_PK" PRIMARY KEY ("ID") USING INDEX PCTFREE 10 INITRANS 2 MAXTRANS 255
        STORAGE(INITIAL 65536 NEXT 1048576 FREELISTS 1 BUFFER_POOL DEFAULT) TABLESPACE "USERS"  ENABLE,
        SUPPLEMENTAL LOG DATA (PRIMARY KEY) COLUMNS
       ) SEGMENT CREATION IMMEDIATE PCTFREE 10 PCTUSED 40 INITRANS 1 MAXTRANS 255 NOCOMPRESS LOGGING
        STORAGE(INITIAL 65536 NEXT 1048576 BUFFER_POOL DEFAULT) TABLESPACE "USERS" ;
      CREATE UNIQUE INDEX "LEGACY"."EMP_V" ON "LEGACY"."EMP" ("V") PCTFREE 10 TABLESPACE "USERS" ;
      ALTER TABLE "LEGACY"."EMP" ADD CONSTRAINT "C" CHECK ("ID" > 0) ENABLE;'''])["legacy", "emp"]
    assert table.problems() == [] and table.primary_key == ["id"] and table.unique == {("v",)}
    assert table.columns["v"].default == "'a,)'" and [check_rules.shown(r) for r in table.checks] == ["id > 0"]


def test_the_planned_target_holds_every_constraint_and_passes_its_own_check():
    ddl = DEPT + LONE + with_item("CHECK (d BETWEEN -1 AND 5 OR v IN ('A', 'it''s')), CHECK (NOT d = 3)") + (
        "ALTER TABLE emp ADD PRIMARY KEY (id);\nCREATE UNIQUE INDEX i ON emp (v);\n"
        "ALTER TABLE emp ADD FOREIGN KEY (d) REFERENCES hr.dept;\n")
    plan = planned(ddl)
    assert not plan.refused
    result = on_postgres(ddl, " ".join(f"{s};" for s in plan.statements))
    assert result.status is RunStatus.COMPLETED, (result.problems, result.outcome(EMP).reason)
    passed(result, EMP, CNT_EMP)


def test_the_plan_refuses_what_has_no_rule():
    for ddl, reason in NO_RULE.values():
        if "NOVALIDATE" not in ddl:              # D8: a foreign key is created NOT VALID
            assert reason in planned(DEPT + LONE + ddl).refused[EMP]


# ================================================================== CHECK rules on both sides

KINDS = {"a": "number", "b": "number", "s": "string", "t": "string", "c": "char", "w": "date", "x": "date", "z": "other"}


@pytest.mark.parametrize("text", [
    "a = NULL", "a > 5 OR", "(a > 5", "a > b + 1", "-a > 5", "s LIKE 'A%'", "s || t = 'A'", "s = t || 'A'", "z = z",
    "w = '2020-01-01'", "w > 5", "w < a", "w < SYSDATE", "a = s", "c = s",
    "s < t", "c >= 'A'", "a IN (1, NULL)", "s IN ('A', '')", "s = q'[A]'", "a = 5 AND ghost = 1", '"a" = 5', "a = 1 = 1", "1 = 1",
    "a IS NULL IS NULL", "a > ALL (1, 2)", "a = :x", "TRUNC(a) = a", "(" * 13 + "a = 1" + ")" * 13, "NOT " * 5000 + "a = 1", "",
    "(a, b) IN ((1, 2))", "a BETWEEN 1", "a::numeric = 5", "a = 5d", "a = 1e999999999",
])
def test_an_expression_that_is_not_understood_has_no_rule(text):
    assert check_rules.oracle_rules(text, KINDS) is None


@pytest.mark.parametrize("one, other", [
    ("a > 5", "5 < a"), ("a > b", "b < a"), ("a BETWEEN 1 AND 5", "a <= 5.0 AND (a >= 1)"), ("a NOT BETWEEN 1 AND 5", "a > 5 OR a < 1"),
    ("s IN ('A', 'B')", "s = 'B' OR 'A' = s"), ("s NOT IN ('A', 'B')", "s != 'A' AND s ^= 'B'"), ("a = -1", "(((a))) = -(1)"),
    ('"A" = .5', "a = 0.50"), ("a = 1 AND a = 1", "a = 1"),
])
def test_two_ways_to_write_one_rule_are_one(one, other):
    assert check_rules.oracle_rules(one, KINDS) == check_rules.oracle_rules(other, KINDS) is not None


@pytest.mark.parametrize("one, other", [
    ("a > 5", "a >= 5"), ("a > 5", "a < 5"), ("a > b", "b > a"), ("s = 'A'", "s = 'a'"),
    ("s = 'A'", "s = 'A '"), ("a = 1 OR b = 1", "a = 1 AND b = 1"),
    ("a = 1 OR b = 1 AND s = 'A'", "(a = 1 OR b = 1) AND s = 'A'"),
    ("NOT a = 1", "a = 1"), ("a IS NULL", "a IS NOT NULL"),
    ("s IN ('A', 'B')", "s IN ('A')"), ("a = 1", "b = 1"),
])
def test_different_rules_stay_different(one, other):
    assert check_rules.oracle_rules(one, KINDS) != check_rules.oracle_rules(other, KINDS)


def _random_rule(rng: random.Random, depth: int = 0) -> str:
    if depth < 3 and rng.random() < 0.5:
        parts = [_random_rule(rng, depth + 1) for _ in range(rng.randint(1, 3))]
        return rng.choice(["({})", "NOT ({})"]).format(rng.choice([" AND ", " OR "]).join(parts))
    number = rng.choice(["1", "-2", "0.5", "+3", "1e3", "12345678901234567890", "-0.10"])
    text = rng.choice(["'A'", "'it''s'", "'a b'", "'1'", "'x)'"])
    return rng.choice([
        f"{rng.choice('ab')} {rng.choice(['<', '>', '=', '<>', '!=', '<=', '>='])} {rng.choice([number, 'a', 'b'])}",
        f"{number} < {rng.choice('ab')}", f"a {rng.choice(['', 'NOT '])}BETWEEN {number} AND b",
        f"b {rng.choice(['', 'NOT '])}IN ({number}, 7)", f"b IN ({number})", f"{rng.choice('stc')} {rng.choice(['=', '<>'])} {text}",
        f"w {rng.choice(['<', '<=', '='])} x", f"{rng.choice('stc')} {rng.choice(['', 'NOT '])}IN ({text}, 'Z')",
        f"s {rng.choice(['=', '<>'])} t",
        f"{rng.choice('abstcw')} IS {rng.choice(['', 'NOT '])}NULL"])


def test_db_postgresql_shows_each_rule_as_the_one_it_was_given():
    """Random rules: what pg_get_constraintdef makes of a rule reads as that rule, and as no other one of them."""
    psycopg = pytest.importorskip("psycopg")
    from tests.target_pg import _admin_connect

    try:
        server = _admin_connect()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    rng = random.Random(29)
    rules = [_random_rule(rng) for _ in range(400)]
    with server:
        server.execute("CREATE TEMP TABLE t (a numeric(9,2), b numeric, s varchar(9), t varchar(9), c char(3), w timestamp(0), "
                       "x timestamp(0))")
        for number, rule in enumerate(rules):
            server.execute(f"ALTER TABLE pg_temp.t ADD CONSTRAINT r{number} CHECK ({rule})")
        shown = dict(server.execute("SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                                    "WHERE conrelid = 'pg_temp.t'::regclass AND contype = 'c'").fetchall())
    for number, rule in enumerate(rules):
        expected = check_rules.oracle_rules(rule, KINDS)
        assert expected is not None, rule
        assert check_rules.postgres_rules(shown[f"r{number}"], KINDS) == expected, (rule, shown[f"r{number}"])
        again = " AND ".join(f"({check_rules.shown(r)})" for r in expected)
        assert check_rules.oracle_rules(again, KINDS) == expected, again


def test_reading_a_large_file_is_not_quadratic():
    import time

    source = "".join(f"CREATE TABLE t{i} (id NUMBER(4) PRIMARY KEY, v VARCHAR2(9) CHECK (v IN ('A')));\n"
                     f"PROMPT table {i} isn't new\nALTER TABLE t{i} ADD UNIQUE (v);\n" for i in range(3000))
    started = time.perf_counter()
    assert len(list(statements(source))) == 6000
    assert time.perf_counter() - started < 10
