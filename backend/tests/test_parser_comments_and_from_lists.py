"""Parser correctness: removed comments keep tokens apart.

1. ``remove_comments`` used to delete a one-line block comment without leaving anything in its place,
   so ``FROM/*x*/emp`` became ``FROMemp`` and ``EXECUTE/*c*/IMMEDIATE`` became ``EXECUTEIMMEDIATE``.
   Oracle reads a comment as a separator, so the parser now leaves one space where a comment touched
   code on both sides, and keeps every line break a comment held, so line numbers stay the same. It
   also skips q-quoted strings (``q'[it's]'``), where an apostrophe inside used to end the string
   early and the rest of the line could be taken for a comment and deleted.
"""

from __future__ import annotations

import pytest

from app.migration.features import mask_oracle, runs_sql_text
from app.parsers.oracle_parser import (
    parse_sources_detailed,
    remove_comments,
)
from app.schema.active import schema_map_in_use


def parsed(files: dict[str, str]):
    with schema_map_in_use({"legacy": "public"}):
        return parse_sources_detailed(files)


def by_id(result):
    return {o.object_id: o for o in result.objects}


# ================================================================== 1. comments

@pytest.mark.parametrize("sql, kept", [
    ("OPEN rc FOR/*c*/v_sql", "FOR v_sql"),
    ("EXECUTE/*c*/IMMEDIATE v_sql", "EXECUTE IMMEDIATE"),
    ("SELECT 1 FROM/*x*/emp", "FROM emp"),
    ("OPEN/*a*/rc/*b*/FOR/*c*/v_sql", "OPEN rc FOR v_sql"),
    ("a/*x*//*y*/b", "a b"),
    ('SELECT 1 FROM/*x*/"Emp"', 'FROM "Emp"'),
])
def test_a_one_line_comment_leaves_a_space_between_tokens(sql, kept):
    assert kept in remove_comments(sql)


def test_a_comment_between_two_minus_signs_does_not_make_a_line_comment():
    # 5-/*c*/-3 is 5 - (-3); glued, it became 5--3, and "--3;" then read as a comment
    cleaned = remove_comments("v := 5-/*c*/-3;\nw := 1;")
    assert "5- -3;" in cleaned
    assert "-3;" in mask_oracle(cleaned)


@pytest.mark.parametrize("sql", [
    "FROM /*x*/ emp",
    "FROM /*x*/emp",
    "FROM/*x*/ emp",
    "x := 1; /* note */\ny := 2;",
    "/*a*/CREATE TABLE t (x NUMBER);",
    "CREATE TABLE t (x NUMBER);/*a*/",
    "CREATE TABLE t (x NUMBER);/*a*/\n",
])
def test_a_comment_already_beside_whitespace_is_removed_exactly_as_before(sql):
    # nothing is added where whitespace, or the start or end of the text, already separates the tokens
    before = sql.replace("/*x*/", "").replace("/* note */", "").replace("/*a*/", "")
    assert remove_comments(sql) == before


def test_line_numbers_stay_the_same():
    sql = ("CREATE TABLE a (x NUMBER);/* one\n two */CREATE TABLE b (y NUMBER);\n"
           "-- a line comment\n/* three\n\n lines */\nCREATE TABLE c (z NUMBER);/*e*/\n")
    cleaned = remove_comments(sql)
    assert cleaned.count("\n") == sql.count("\n")
    assert [i for i, line in enumerate(cleaned.splitlines()) if "CREATE TABLE c" in line] == [6]
    assert cleaned.splitlines()[:2] == ["CREATE TABLE a (x NUMBER);", "CREATE TABLE b (y NUMBER);"]


@pytest.mark.parametrize("literal", [
    "'a /* b */ c'",
    "'it''s -- not a comment'",
    "q'[it's -- not /* a */ comment]'",
    "Q'{don't -- stop}'",
    "nq'<it's /* x */ here>'",
    "q'!it's!'",
    "'--'",
    "'/*'",
    "''",
])
def test_string_literals_are_untouched(literal):
    sql = f"v := {literal}; w := 1; -- real comment\nz := 2;"
    cleaned = remove_comments(sql)
    assert f"v := {literal}; w := 1; " in cleaned
    assert "real comment" not in cleaned
    assert cleaned.endswith("\nz := 2;")


@pytest.mark.parametrize("name", ['"Quoted--Name"', '"a/*b*/c"', '"it\'s"'])
def test_quoted_identifiers_are_untouched(name):
    sql = f"SELECT {name} FROM t; -- gone\nSELECT 2 FROM u;"
    assert remove_comments(sql) == f"SELECT {name} FROM t; \nSELECT 2 FROM u;"


def test_a_q_quoted_string_with_an_apostrophe_no_longer_loses_code():
    # before: "q'[it's" ended the string at the apostrophe, the rest of the line became a comment
    sql = ("CREATE OR REPLACE PROCEDURE p AS\n  v VARCHAR2(40) := q'[it's -- fine]'; w NUMBER;\n"
           "BEGIN\n  SELECT COUNT(*) INTO w FROM emp;\nEND;\n/\n")
    obj = by_id(parsed({"p.sql": "CREATE TABLE emp (id NUMBER);\n" + sql}))["procedure:legacy.p"]
    assert "q'[it's -- fine]'; w NUMBER;" in obj.source_code
    assert obj.depends_on == ["table:legacy.emp"]


def test_objects_hidden_by_a_glued_comment_are_found():
    sql = ("CREATE/*c*/TABLE emp (id NUMBER);\n"
           "CREATE OR REPLACE/*c*/VIEW v_emp AS SELECT id FROM/*c*/emp;\n")
    result = parsed({"a.sql": sql})
    objects = by_id(result)
    assert set(objects) == {"table:legacy.emp", "view:legacy.v_emp"}
    assert objects["view:legacy.v_emp"].depends_on == ["table:legacy.emp"]
    assert result.locations["view:legacy.v_emp"].line == 2


def test_lines_of_objects_after_comments_are_unchanged():
    sql = ("/* header\n   over three\n   lines */\nCREATE TABLE emp (id NUMBER); /* x */\n"
           "-- note\nCREATE OR REPLACE FUNCTION f RETURN NUMBER AS/*c*/v NUMBER;\nBEGIN\n"
           "  SELECT/*c*/COUNT(*) INTO v FROM emp;/* multi\n line */RETURN v;\nEND;\n/\n"
           "CREATE TABLE dept (id NUMBER);\n")
    result = parsed({"a.sql": sql})
    assert {k: v.line for k, v in result.locations.items()} == {
        "table:legacy.emp": 4, "function:legacy.f": 6, "table:legacy.dept": 12}


_QUOTED = {"t.sql": 'CREATE TABLE "Emp" (id NUMBER PRIMARY KEY);\nCREATE TABLE plain (id NUMBER);\n'}


def _routine(body: str, declare: str = "rc SYS_REFCURSOR; v_sql VARCHAR2(400);"):
    code = f"CREATE OR REPLACE FUNCTION f_x RETURN NUMBER AS {declare} BEGIN {body}; RETURN 1; END;\n/\n"
    return parsed({**_QUOTED, "x.sql": code}).objects


@pytest.mark.parametrize("body", [
    "OPEN/*c*/rc/*c*/FOR/*c*/v_sql",          # three comments: missed before (two glued in one word)
    "OPEN rc/*c*/FOR/*c*/v_sql",
    "EXECUTE/*c*/IMMEDIATE/*c*/v_sql",
])
def test_sql_text_counts_however_many_comments_fall_in_it(body):
    from app.orchestration.human_fix import _quoted_reach
    from app.orchestration.run_result import routes_for

    objects = _routine(body)
    assert _quoted_reach(objects)["function:legacy.f_x"].startswith("has dynamic SQL (")
    with schema_map_in_use({"legacy": "public"}):
        assert routes_for(objects)["function:legacy.f_x"].value == "review"


@pytest.mark.parametrize("body, declare", [
    ("OPEN rc_for FOR/*c*/SELECT id FROM plain; CLOSE rc_for", "rc_for SYS_REFCURSOR;"),
    ("OPEN rc_for/*c*/FOR SELECT id FROM plain; CLOSE rc_for", "rc_for SYS_REFCURSOR;"),
])
def test_a_static_cursor_named_like_for_with_a_comment_is_static(body, declare):
    # Oracle reads the comment as a space: OPEN rc_for FOR SELECT, a static cursor (was a cautious refusal)
    from app.orchestration.human_fix import _quoted_reach

    assert "function:legacy.f_x" not in _quoted_reach(_routine(body, declare))


@pytest.mark.parametrize("glued", [
    "BEGIN EXECUTEIMMEDIATE v_sql; END;",
    "BEGIN OPEN rc FORv_sql; END;",
    "BEGIN OPENrc FOR v_sql; END;",
    "BEGIN BEGINOPEN rc FOR v_sql; END; END;",
])
def test_glued_forms_from_older_parsers_still_count(glued):
    # the glue-tolerant checks of #53 stay: source text kept from before this change still counts
    assert runs_sql_text(glued) is not None
