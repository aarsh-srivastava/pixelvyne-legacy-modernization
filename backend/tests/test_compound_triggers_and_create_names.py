"""Two gaps the review of PR 63 confirmed (28 Dec), both also on main.

1. A compound trigger, and an INSTEAD OF trigger on a nested table of a view, were not tied to their table or
   view: a routine that fires one passed although the trigger is not converted.
2. ``CREATE TRIGGER"T"`` (no space before a quoted name) was not found as an object at all, and
   ``CREATE TABLE IF NOT EXISTS t`` became an object called ``if``.

Whole-engine tests without a database: Oracle's answers are stood in.
"""

from __future__ import annotations

import pytest

from app.contracts import SourceFile
from app.migration.features import quoted_case_declarations
from app.migration.prepared_target import oracle_sequences
from app.orchestration.pipeline import analyse
from app.parsers.oracle_parser import parse_sources
from tests.test_foreign_key_isolation import blocked, offline, passed, routine

DDL = ("CREATE TABLE lone (id NUMBER(4) PRIMARY KEY, n NUMBER(4));\n"
       "CREATE TABLE child (id NUMBER(4) PRIMARY KEY, l NUMBER(4) REFERENCES lone (id) ON DELETE CASCADE);\n")
VIEW = "CREATE OR REPLACE VIEW vl AS SELECT id, n FROM lone;\n/\n"


def compound(header: str, body: str = "INSERT INTO audit_log (id) VALUES (1);", section: str = "AFTER STATEMENT") -> str:
    return (f"CREATE OR REPLACE TRIGGER {header} COMPOUND TRIGGER\n  seen NUMBER;\n"
            f"  BEFORE EACH ROW IS BEGIN seen := 1; END BEFORE EACH ROW;\n"
            f"  {section} IS BEGIN {body} END {section};\nEND trg;\n/\n")


def the_trigger(source: str):
    return next(o for o in parse_sources({"1.sql": DDL + VIEW + source}) if o.type.value == "trigger").trigger


# ================================================================== 1. the table or view a trigger is on

@pytest.mark.parametrize("header, events, columns", [
    ("trg FOR DELETE ON lone", ["delete"], []),
    ('trg FOR DELETE ON"LONE"', ["delete"], []),
    ("trg FOR INSERT OR UPDATE OF n, id OR DELETE ON legacy.lone", ["insert", "update", "delete"], ["n", "id"]),
    ("trg FOR UPDATE ON lone REFERENCING NEW AS x FOLLOWS other", ["update"], []),
    ("trg SHARING = NONE FOR DELETE ON lone", ["delete"], []),
])
def test_a_compound_trigger_is_tied_to_its_table(header, events, columns):
    found = the_trigger(compound(header))
    assert found is not None, header
    assert (found.table, found.events, found.update_columns) == ("table:legacy.lone", events, columns)
    assert (found.timing, found.for_each_row) == ("before", True)     # its first section; a row section exists


def test_a_compound_trigger_without_a_row_section_is_a_statement_trigger():
    source = ("CREATE TRIGGER trg FOR DELETE ON lone COMPOUND TRIGGER\n"
              "  AFTER STATEMENT IS BEGIN NULL; END AFTER STATEMENT;\nEND;\n/\n")
    assert (the_trigger(source).timing, the_trigger(source).for_each_row) == ("after", False)


@pytest.mark.parametrize("on", ["NESTED TABLE items OF vl", 'NESTED TABLE"ITEMS"OF"VL"', "nested table items of legacy.vl"])
def test_a_trigger_on_a_nested_table_is_tied_to_its_view(on):
    found = the_trigger(f"CREATE TRIGGER trg INSTEAD OF INSERT OR DELETE ON {on} BEGIN NULL; END;\n/\n")
    assert found is not None and (found.table, found.events) == ("view:legacy.vl", ["insert", "delete"])


def test_a_table_called_nested_is_still_a_table():
    source = "CREATE TABLE nested (id NUMBER(4));\nCREATE TRIGGER trg AFTER DELETE ON nested BEGIN NULL; END;\n/\n"
    assert the_trigger(source).table == "table:legacy.nested"


@pytest.mark.parametrize("header, statement", [
    ("trg FOR DELETE ON lone", "DELETE FROM lone;"),
    ('trg FOR DELETE ON"LONE"', "DELETE FROM lone;"),
    ("trg FOR UPDATE OF n ON lone", "UPDATE lone SET n = 1;"),
    ("trg FOR DELETE ON child", "DELETE FROM lone;"),
    ("trg FOR DELETE ON lone", "DELETE FROM vl;"),
], ids=["direct", "quoted", "update-of", "cascade", "view"])
def test_what_fires_a_stopped_compound_trigger_never_passes(header, statement):
    result = offline(DDL, VIEW + compound(header) + routine("f", statement)
                     + routine("g", "SELECT COUNT(*) INTO v FROM lone;", "v NUMBER;"))
    blocked(result, "trigger:legacy.trg", "f")
    passed(result, "function:legacy.g", "table:legacy.lone", "table:legacy.child")


@pytest.mark.parametrize("statement", ["DELETE FROM TABLE(SELECT items FROM vl);",
                                       "INSERT INTO TABLE(SELECT items FROM vl) VALUES (1);"])
def test_what_fires_a_stopped_nested_table_trigger_never_passes(statement):
    code = ("CREATE TRIGGER trg INSTEAD OF INSERT OR DELETE ON NESTED TABLE items OF vl BEGIN\n"
            "  INSERT INTO audit_log (id) VALUES (1);\nEND;\n/\n")
    result = offline(DDL, VIEW + code + routine("f", statement))
    blocked(result, "trigger:legacy.trg")
    assert not result.outcome("function:legacy.f").status.value.startswith("passed")


@pytest.mark.parametrize("source", [
    compound("trg FOR DELETE ON lone", "NULL;"),
    compound("trg FOR DELETE ON lone", "MERGE INTO lone l USING child c ON (l.id = c.id) WHEN MATCHED THEN UPDATE SET n = 1;"),
    "CREATE TRIGGER trg INSTEAD OF DELETE ON NESTED TABLE items OF vl BEGIN NULL; END;\n/\n",
], ids=["compound", "compound-with-merge", "nested-table"])
def test_no_automatic_route_takes_a_trigger_form_without_a_rule(source):
    """Knowing the table must not make the trigger eligible for Gemini: one PostgreSQL trigger is not a
    compound trigger."""
    found = analyse([SourceFile.of("1.sql", DDL + VIEW + source)])
    assert found.routes["trigger:legacy.trg"].value == "review"
    if "COMPOUND" in source:
        assert any(f.detail.startswith("COMPOUND_TRIGGER") for f in found.readiness.findings_for("trigger:legacy.trg"))


# ================================================================== 2. names after CREATE

BODY = {
    "TABLE": "(id NUMBER(4) PRIMARY KEY);\n", "VIEW": " AS SELECT id FROM lone;\n/\n",
    "SEQUENCE": " START WITH 5;\n", "FUNCTION": " RETURN NUMBER AS BEGIN RETURN 1; END;\n/\n",
    "PROCEDURE": "(a NUMBER) AS BEGIN NULL; END;\n/\n", "TRIGGER": " AFTER DELETE ON lone BEGIN NULL; END;\n/\n",
    "PACKAGE": " AS PROCEDURE p; END;\n/\n",
}


@pytest.mark.parametrize("name", ['"THING"', '"LEGACY"."THING"', '"LEGACY".thing'])
@pytest.mark.parametrize("kind", list(BODY))
def test_a_quoted_name_needs_no_space_after_the_kind(kind, name):
    """The same object, with the same metadata, as with a space."""
    replace = "" if kind in ("TABLE", "SEQUENCE") else "OR REPLACE "
    glued, spaced = (parse_sources({"1.sql": DDL + f"CREATE {replace}{kind}{gap}{name}{BODY[kind]}"}) for gap in ("", " "))
    assert f"{kind.lower()}:legacy.thing" in {o.object_id for o in glued}
    assert [o.model_dump() for o in glued] == [o.model_dump() for o in spaced]


def test_a_glued_name_is_found_where_the_sources_are_read_as_text():
    assert oracle_sequences(['CREATE SEQUENCE"S" START WITH 5;']) == oracle_sequences(['CREATE SEQUENCE "S" START WITH 5;'])
    assert quoted_case_declarations(['CREATE TABLE"Emp" (id NUMBER);']) == {"table:legacy.emp": '"Emp"'}


def test_objects_with_glued_names_take_part_in_a_run():
    code = ('CREATE OR REPLACE TRIGGER"TRG" AFTER DELETE ON lone BEGIN\n  INSERT INTO audit_log (id) VALUES (1);\nEND;\n/\n'
            'CREATE OR REPLACE VIEW"W" AS SELECT id FROM lone;\n/\n' + routine("f", "DELETE FROM lone;")
            + routine("g", "SELECT COUNT(*) INTO v FROM w;", "v NUMBER;"))
    result = offline(DDL + 'CREATE TABLE"T"(id NUMBER(4) PRIMARY KEY);\n', code)
    blocked(result, "trigger:legacy.trg", "f")
    passed(result, "table:legacy.t", "view:legacy.w", "function:legacy.g")


@pytest.mark.parametrize("kind", [k for k in BODY if k != "PACKAGE"])       # refused: test_create_package_options.py
def test_if_not_exists_is_not_the_name(kind):
    objects = parse_sources({"1.sql": DDL + f"CREATE {kind} IF NOT EXISTS thing {BODY[kind]}"})
    assert f"{kind.lower()}:legacy.thing" in {o.object_id for o in objects}
    assert not any(o.object_id.endswith(".if") for o in objects)
    if kind == "TRIGGER":
        assert next(o for o in objects if o.type.value == "trigger").trigger.table == "table:legacy.lone"
