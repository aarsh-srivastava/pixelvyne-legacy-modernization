"""Parser correctness: removed comments keep tokens apart, and every table of a FROM list is read.

1. ``remove_comments`` used to delete a one-line block comment without leaving anything in its place,
   so ``FROM/*x*/emp`` became ``FROMemp`` and ``EXECUTE/*c*/IMMEDIATE`` became ``EXECUTEIMMEDIATE``.
   Oracle reads a comment as a separator, so the parser now leaves one space where a comment touched
   code on both sides, and keeps every line break a comment held, so line numbers stay the same. It
   also skips q-quoted strings (``q'[it's]'``), where an apostrophe inside used to end the string
   early and the rest of the line could be taken for a comment and deleted.
2. ``FROM a, b, c`` used to record only ``a``. Every table of the list is recorded now, also inside a
   bracketed join (``FROM (emp e JOIN dept d ON ...)``) and after a quote with no space
   (``FROM"EMP"``, ``JOIN"Dept"``). A subquery (``FROM (SELECT ...)``) is not a table; the tables inside
   it are found as before.
"""

from __future__ import annotations

import time

import pytest

from app.migration.features import mask_oracle, runs_sql_text
from app.parsers.oracle_parser import (
    extract_table_references,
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


@pytest.mark.parametrize("text", [
    "".join(f" q'{chr(c)} " for c in range(0x20000, 0x20000 + 200_000)),      # each searched to the end: 95 s
    " q'[ " * 200_000,
    "/* " * 300_000,
    "'" + "'' " * 300_000,
], ids=["distinct-q-delimiters", "one-q-delimiter", "block-comments", "doubled-quotes"])
def test_removing_comments_stays_linear_when_nothing_is_closed(text):
    started = time.perf_counter()
    assert remove_comments(text) == text
    assert time.perf_counter() - started < 5


# ================================================================== 2. FROM lists

@pytest.mark.parametrize("sql, reads", [
    ("SELECT * FROM a, b, c WHERE 1 = 1", ["a", "b", "c"]),
    ("SELECT * FROM emp e, dept d, hr.loc l", ["dept", "emp", "hr.loc"]),
    ("SELECT * FROM emp e , hr . loc", ["emp", "hr.loc"]),
    ('SELECT * FROM "Emp" e, "DEPT", hr."Loc" l', ["dept", "emp", "hr.loc"]),
    ("SELECT * FROM a /* x */ ,\n  -- c, d\n  b\nWHERE 1 = 1", ["a", "b"]),
    ("SELECT * FROM a,b,c", ["a", "b", "c"]),
    ("SELECT * FROM (emp e JOIN dept d ON e.d = d.d)", ["dept", "emp"]),
    ("SELECT * FROM ((emp e JOIN dept d ON e.d = d.d) JOIN loc l ON l.id = d.loc)", ["dept", "emp", "loc"]),
    ("SELECT * FROM a JOIN (b JOIN c ON b.x = c.x) ON a.x = b.x", ["a", "b", "c"]),
    ("SELECT * FROM x, (emp e LEFT JOIN dept d ON e.d = d.d), y", ["dept", "emp", "x", "y"]),
    ('SELECT * FROM"EMP"', ["emp"]),
    ('SELECT * FROM a JOIN"Dept" d ON a.x = d.x', ["a", "dept"]),
    ('SELECT * FROM a,"B"', ["a", "b"]),
    ("SELECT * FROM (SELECT x FROM inner_t) s, other o", ["inner_t", "other"]),
    ("SELECT * FROM ((SELECT x FROM inner_t)) s", ["inner_t"]),
    ("SELECT * FROM ((SELECT x FROM i1) s JOIN i2 ON s.x = i2.x)", ["i1", "i2"]),
    ("SELECT * FROM a, TABLE(f(1, 2)) t, LATERAL (SELECT y FROM c WHERE c.x = a.x) l", ["a", "c"]),
    ("SELECT * FROM a, b@remote_link, c", ["a", "b", "c"]),
    ("SELECT * FROM a PARTITION (p1), b SAMPLE (10), c", ["a", "b", "c"]),
    ("SELECT * FROM a JOIN b ON a.x = b.x, c", ["a", "b", "c"]),
    ("SELECT * FROM a JOIN b USING (x, y), c", ["a", "b", "c"]),
    ("MERGE INTO t USING (SELECT * FROM a, b) s ON (t.id = s.id) WHEN MATCHED THEN UPDATE SET t.v = s.v",
     ["a", "b"]),
    ("INSERT INTO t (x, y) SELECT a.x, b.y FROM a, b", ["a", "b"]),
    ("SELECT * FROM a, b START WITH a.p IS NULL CONNECT BY PRIOR a.id = a.p", ["a", "b"]),
    ("WITH w AS (SELECT * FROM a, b) SELECT * FROM w", ["a", "b", "w"]),      # w: as before (first word)
])
def test_every_table_of_a_from_list_is_read(sql, reads):
    assert extract_table_references(sql)[0] == reads


@pytest.mark.parametrize("sql, reads", [
    ("SELECT x, y FROM a WHERE x IN (1, 2) AND y = f(3, 4)", ["a"]),
    ("SELECT x FROM a ORDER BY x, y", ["a"]),
    ("SELECT x FROM a GROUP BY x, y HAVING COUNT(*) > 1", ["a"]),
    ("SELECT x FROM a FOR UPDATE OF x, y", ["a"]),
    ("SELECT x FROM a UNION SELECT y FROM b, c", ["a", "b", "c"]),
    ("SELECT x FROM a MINUS SELECT y FROM b", ["a", "b"]),
    ("SELECT x FROM a OFFSET 1 ROWS FETCH NEXT 2 ROWS ONLY", ["a"]),
    ("SELECT x FROM a, b WHERE a.x = b.x ORDER BY a.x, b.y", ["a", "b"]),
    ("SELECT EXTRACT(YEAR FROM d), x, y FROM a", ["a", "d"]),             # "d": as before (first word)
    ("SELECT TRIM(LEADING '0' FROM v), w FROM a", ["a", "v"]),
    ("SELECT a.x, 'from p, q' FROM a, b", ["a", "b"]),
    ("SELECT * FROM a PIVOT (SUM(v) FOR k IN (1, 2))", ["a"]),
    ("BEGIN SELECT x INTO v1 FROM a; v2 := f(1, 2); END;", ["a"]),
    ("CURSOR c IS SELECT x FROM a; v1 NUMBER, v2 NUMBER", ["a"]),
    ("FOR r IN (SELECT x FROM a) LOOP p(r.x, 1); END LOOP;", ["a"]),
    ("OPEN c FOR SELECT x FROM a USING v1, v2;", ["a"]),                  # bind values, not tables
    ("SELECT x FROM a WINDOW w1 AS (ORDER BY x), w2 AS (ORDER BY y)", ["a"]),
    ("SELECT x FROM a log, b window, c", ["a", "b", "c"]),                # clause words used as aliases
])
def test_a_from_list_ends_where_the_clause_ends(sql, reads):
    assert extract_table_references(sql)[0] == reads


@pytest.mark.parametrize("sql, reads", [
    ('SELECT * FROM a, "b', ["a"]),                  # a stray quote is not a name
    ('SELECT * FROM a, "" x, c', ["a", "c"]),
    ("SELECT 'x FROM a, b", ["a"]),                  # unreadable, goes to review: read as before
    ("SELECT 'x FROM a, \"any words\"", ["a"]),
])
def test_malformed_text_adds_no_empty_or_stray_names(sql, reads):
    assert extract_table_references(sql)[0] == reads


@pytest.mark.parametrize("name", ["tabl\u00e9", "1abc"])       # a quoted one: test_unsupported_names.py
def test_a_later_table_whose_name_cannot_be_an_id_is_refused_with_the_reason(name):
    # leaving it out would hide a dependency; as the first table of the list it already stopped the parse
    from app.contracts import MigrationInputError

    with pytest.raises(MigrationInputError, match="Not a supported identifier"):
        parsed({"v.sql": f"CREATE OR REPLACE VIEW v AS SELECT 1 x FROM emp, {name} t;\n"})
    with pytest.raises(ValueError, match="Not a supported identifier"):
        parsed({"v.sql": f"CREATE OR REPLACE VIEW v AS SELECT 1 x FROM {name} t;\n"})


def test_the_refusal_names_the_file_line_and_object_but_not_the_name():
    from app.contracts import MigrationInputError

    body = ("CREATE OR REPLACE PACKAGE pk AS\n  PROCEDURE p;\nEND pk;\n/\n"
            "/* two\n lines */\nCREATE OR REPLACE PACKAGE BODY pk AS\n  PROCEDURE p IS\n    v NUMBER;\n  BEGIN\n"
            "    SELECT 1 INTO v\n      FROM emp e,\n           pa55\u00e9 t;\n  END p;\nEND pk;\n/\n")
    with pytest.raises(MigrationInputError) as info:
        parsed({"ok.sql": "CREATE TABLE emp (id NUMBER);\n", "code/pk.sql": body})
    assert "code/pk.sql line 13: a FROM list in package:legacy.pk" in str(info.value)
    assert "pa55" not in str(info.value)


@pytest.mark.parametrize("sql, reads", [
    ("WITH w AS (SELECT id FROM plain) SELECT e.id FROM emp2 e, w c", ["emp2", "plain"]),
    ("WITH w AS (SELECT id FROM plain) SELECT e.id FROM emp2 e, W c", ["emp2", "plain"]),
    ('WITH w AS (SELECT id FROM plain) SELECT e.id FROM emp2 e, "W" c', ["emp2", "plain"]),
    ('WITH "My Cte" AS (SELECT id FROM plain) SELECT e.id FROM emp2 e, "My Cte" c', ["emp2", "plain"]),
    ("WITH größe AS (SELECT id FROM plain) SELECT e.id FROM emp2 e, größe c", ["emp2", "plain"]),
    ("WITH w (a, b) AS (SELECT 1, 2 FROM t) SELECT 1 FROM e, w", ["e", "t"]),
    ("WITH w AS (SELECT 1 FROM t), x AS (SELECT 1 FROM u, w) SELECT 1 FROM e, x, w", ["e", "t", "u"]),
    ("WITH w AS (SELECT 1 FROM t) SELECT 1 FROM a, w UNION SELECT 1 FROM b, w", ["a", "b", "t"]),
    ("WITH w AS (SELECT 1 FROM t) SELECT 1 FROM a WHERE EXISTS (SELECT 1 FROM b, w)", ["a", "b", "t"]),
    ("WITH w AS (SELECT 1 FROM t) (SELECT 1 FROM a, w)", ["a", "t"]),
    ("WITH w AS (SELECT 1 FROM t) SELECT 1 FROM (w JOIN a ON 1 = 1)", ["a", "t"]),
    ("SELECT 1 FROM a, (WITH w AS (SELECT 1 FROM t) SELECT 1 FROM b, w) s, c", ["a", "b", "c", "t"]),
    ("WITH w (n) AS (SELECT 1 FROM t UNION ALL SELECT n FROM a, w) SELECT 1 FROM b, w", ["a", "b", "t"]),   # recursive
    ("WITH w (n) AS (SELECT 1 FROM t UNION ALL SELECT n FROM a, w) SEARCH DEPTH FIRST BY n, m SET o, "
     "x AS (SELECT 1 FROM u, w) SELECT 1 FROM b, w, x", ["a", "b", "t", "u"]),
    ("INSERT INTO z WITH w AS (SELECT 1 FROM t) SELECT 1 FROM a, w", ["a", "t"]),
])
def test_a_name_a_with_clause_defines_is_not_a_later_table(sql, reads):
    assert extract_table_references(sql)[0] == reads


@pytest.mark.parametrize("sql, reads", [
    ("WITH w AS (SELECT 1 FROM a, w) SELECT 1 FROM b", ["a", "b", "w"]),                       # its own query
    ("WITH w (n) AS (SELECT 1 FROM a, w) SELECT 1 FROM b", ["a", "b", "w"]),                   # no UNION ALL
    ("WITH w (n) AS (SELECT 1 FROM a, w UNION ALL SELECT 1 FROM c) SELECT 1 FROM b", ["a", "b", "c", "w"]),
    ("WITH x AS (SELECT 1 FROM a, w), w AS (SELECT 1 FROM t) SELECT 1 FROM b", ["a", "b", "t", "w"]),   # earlier
    ("BEGIN WITH w AS (SELECT 1 FROM t) SELECT 1 INTO v FROM a; SELECT 1 INTO v FROM b, w; END;",
     ["a", "b", "t", "w"]),                                                                    # another statement
    ("SELECT 1 FROM (WITH w AS (SELECT 1 FROM t) SELECT 1 FROM a) s, w", ["a", "t", "w"]),      # outer query
    ("SELECT 1 FROM a, w WHERE x IN (WITH w AS (SELECT 1 FROM t) SELECT 1 FROM b)", ["a", "b", "t", "w"]),
    ("WITH w AS (WITH i AS (SELECT 1 FROM t) SELECT 1 FROM a, i) SELECT 1 FROM b, i", ["a", "b", "i", "t"]),
    ("WITH w AS (SELECT 1 FROM t) SELECT 1 FROM a, hr.w", ["a", "hr.w", "t"]),                 # qualified
    ("WITH w AS (SELECT 1 FROM t) SELECT 1 FROM a, w@remote", ["a", "t", "w"]),                # at a link
    ('WITH w AS (SELECT 1 FROM t) SELECT 1 FROM a, "w"', ["a", "t", "w"]),                     # another name
    ('WITH "w" AS (SELECT 1 FROM t) SELECT 1 FROM a, w', ["a", "t", "w"]),
    ("WITH FUNCTION f RETURN NUMBER IS BEGIN RETURN 1; END; w AS (SELECT 1 FROM t) SELECT 1 FROM a, w",
     ["a", "t", "w"]),                                                                         # not certain
    ("SELECT 1 FROM a, w START WITH w = 1 CONNECT BY PRIOR x = y", ["a", "w"]),
    ("WITH w AS (SELECT 1 FROM t) SELECT 1 FROM w", ["t", "w"]),                               # first name: as before
    ("WITH w AS (SELECT 1 FROM t) SELECT 1 FROM a JOIN w ON 1 = 1", ["a", "t", "w"]),
])
def test_outside_its_scope_the_same_name_is_still_a_table(sql, reads):
    assert extract_table_references(sql)[0] == reads


def test_a_view_using_its_with_name_later_in_the_list_can_proceed():
    view = by_id(parsed({"a.sql": "CREATE TABLE plain (id NUMBER);\nCREATE TABLE emp2 (id NUMBER);\n"
                                  "CREATE OR REPLACE VIEW v AS WITH w AS (SELECT id FROM plain)\n"
                                  "SELECT e.id FROM emp2 e, w c WHERE e.id = c.id;\n"}))["view:legacy.v"]
    assert view.depends_on == ["table:legacy.emp2", "table:legacy.plain"]


def test_with_clauses_are_read_in_linear_time():
    chain = "WITH " + ", ".join(f"w{i} (a, b) AS (SELECT 1 FROM t, w{i - 1})" for i in range(1, 30_000))
    nested = "SELECT 1 FROM a, (WITH w AS (" * 30_000
    broken = "WITH w (a, b, " * 60_000 + "WITH " * 200_000
    started = time.perf_counter()
    assert extract_table_references(chain + " SELECT 1 FROM a, w5")[0] == ["a", "t", "w0"]
    extract_table_references(nested + " FROM ")
    extract_table_references(broken + " FROM ")
    assert time.perf_counter() - started < 15


def test_delete_from_returning_reads_only_the_table():
    assert extract_table_references("DELETE FROM t RETURNING a, b INTO x, y;") == (["t"], ["t"])


def test_every_table_of_a_from_list_becomes_a_dependency():
    files = {
        "t.sql": 'CREATE TABLE emp (id NUMBER);\nCREATE TABLE dept (id NUMBER);\nCREATE TABLE "Loc" (id NUMBER);\n'
                 "CREATE TABLE grades (id NUMBER);\n",
        "v.sql": 'CREATE OR REPLACE VIEW v AS\nSELECT e.id\n  FROM emp e,\n       dept d, /* x */ "Loc" l,\n'
                 "       (grades g JOIN emp e2 ON e2.id = g.id)\n WHERE e.id = d.id;\n",
    }
    result = parsed(files)
    view = by_id(result)["view:legacy.v"]
    assert view.depends_on == ["table:legacy.dept", "table:legacy.emp", "table:legacy.grades", "table:legacy.loc"]
    assert view.reads_tables == ["dept", "emp", "grades", "loc"]
    assert result.locations["view:legacy.v"].line == 1


def test_an_unknown_table_later_in_the_list_is_kept_unresolved():
    files = {"a.sql": "CREATE TABLE emp (id NUMBER);\n"
                      "CREATE OR REPLACE VIEW v AS SELECT e.id FROM emp e, missing_t m WHERE e.id = m.id;\n"}
    view = by_id(parsed(files))["view:legacy.v"]
    assert view.depends_on == ["table:legacy.emp", "unresolved:legacy.missing_t"]


def test_line_references_find_the_later_tables_of_a_list():
    from app.parsers.dependency_analyzer import analyze_dependencies
    from app.parsers.references import references_by_line

    files = {"a.sql": "CREATE TABLE emp (id NUMBER);\nCREATE TABLE dept (id NUMBER);\n"
                      "CREATE OR REPLACE VIEW v AS\nSELECT e.id\n  FROM emp e,\n       dept d;\n"}
    result = parsed(files)
    graph = analyze_dependencies(result.objects)
    refs = references_by_line(result.objects, graph, result.locations, result.declared_names,
                              result.declared_schemas)["view:legacy.v"]
    assert {(r.line, r.target, r.kind) for r in refs.references} == {
        (3, "table:legacy.emp", "reads"), (4, "table:legacy.dept", "reads")}


def test_scanning_from_lists_stays_linear():
    # FROM clauses that never end (no WHERE, no semicolon, open brackets) must not be walked once per FROM
    nasty = "SELECT * FROM a (" * 60_000
    flat = "SELECT * FROM " + ", ".join(f"t{i} a{i}" for i in range(60_000))
    started = time.perf_counter()
    extract_table_references(nasty)
    reads, _ = extract_table_references(flat)
    assert len(reads) == 60_000
    assert time.perf_counter() - started < 15    # 2 s alone; a busy CI machine needs room


# ================================================================== 3. a comment in a foreign key

_KEY_COLUMNS = "id NUMBER(6) PRIMARY KEY, dept_id NUMBER(4)"
#: (the parent's CREATE TABLE, the child's columns and keys with ``{c}`` right after REFERENCES, the parent's
#: object_id, whether the DDL plan can create both tables: it refuses a case-sensitive parent)
FOREIGN_KEYS = {
    "inline column key": (
        "dept", "id NUMBER(6) PRIMARY KEY, dept_id NUMBER(4) REFERENCES{c}dept (id)", "table:legacy.dept", True),
    "inline key without columns": (
        "dept", "id NUMBER(6) PRIMARY KEY, dept_id NUMBER(4) REFERENCES{c}dept", "table:legacy.dept", True),
    "table-level key": (
        "dept", _KEY_COLUMNS + ", CONSTRAINT emp_fk FOREIGN KEY (dept_id) REFERENCES{c}dept (id)",
        "table:legacy.dept", True),
    "key into another schema": (
        "hr.dept", _KEY_COLUMNS + ", CONSTRAINT emp_fk FOREIGN KEY (dept_id) REFERENCES{c}hr.dept (id)", "table:hr.dept", True),
    "quoted name": (
        '"DEPT"', _KEY_COLUMNS + ', CONSTRAINT emp_fk FOREIGN KEY (dept_id) REFERENCES{c}"DEPT" (id)', "table:legacy.dept", True),
    "quoted mixed-case name": (
        '"Dept"', _KEY_COLUMNS + ', CONSTRAINT emp_fk FOREIGN KEY (dept_id) REFERENCES{c}"Dept" (id)', "table:legacy.dept", False),
}


def _key_results(parent: str | None, child: str, comment: str) -> dict:
    """What the parser, the readiness report and the DDL plan say about the child table."""
    from dataclasses import asdict

    from app.orchestration.readiness import build_readiness
    from app.orchestration.run_result import routes_for
    from app.parsers.dependency_analyzer import analyze_dependencies
    from app.parsers.references import references_by_line
    from app.schema.ddl import plan_schema

    files = {"b_child.sql": f"CREATE TABLE emp ({child.format(c=comment)});\n"}
    if parent is not None:
        files["a_parent.sql"] = f"CREATE TABLE {parent} (id NUMBER(4) PRIMARY KEY);\n"
    with schema_map_in_use({"legacy": "public", "hr": "hr_target"}):
        result = parse_sources_detailed(files)
        graph = analyze_dependencies(result.objects)
        refs = references_by_line(result.objects, graph, result.locations, result.declared_names,
                                  result.declared_schemas)
        readiness = build_readiness(result.objects, routes_for(result.objects), graph, refs, result.locations)
        plan = plan_schema(files.values(), expected_tables=sorted(o.object_id for o in result.objects),
                           expected_sequences=[])
    return {"parser": asdict(result) | {"objects": [o.model_dump(mode="json") for o in result.objects]},
            "readiness": readiness.model_dump(mode="json"), "plan": asdict(plan)}


@pytest.mark.parametrize("comment", ["/*c*/", "/* REFERENCES other */", "/*a*//*b*/"])
@pytest.mark.parametrize("key", FOREIGN_KEYS)
def test_a_comment_after_references_changes_no_result(key, comment):
    parent, child, parent_id, planned = FOREIGN_KEYS[key]
    plain, commented = _key_results(parent, child, " "), _key_results(parent, child, comment)
    for part in plain:
        assert commented[part] == plain[part], part
    # ... and the shared result is the right one, not the same mistake twice
    emp = next(o for o in commented["parser"]["objects"] if o["object_id"] == "table:legacy.emp")
    assert emp["depends_on"] == [parent_id]
    if planned:
        assert not commented["plan"]["refused"]
        assert commented["plan"]["references"] == [("table:legacy.emp", parent_id)]
    else:
        assert "table:legacy.emp" in commented["plan"]["refused"]       # refused, the key is not dropped


@pytest.mark.parametrize("key", FOREIGN_KEYS)
def test_a_comment_after_references_does_not_hide_a_missing_table(key):
    _, child, parent_id, _ = FOREIGN_KEYS[key]
    plain, commented = _key_results(None, child, " "), _key_results(None, child, "/*c*/")
    assert commented == plain
    missing = parent_id.replace("table:", "unresolved:")
    entry = next(e for e in commented["readiness"]["objects"] if e["object_id"] == "table:legacy.emp")
    assert missing in entry["blocked_by"]
    assert "table:legacy.emp" in commented["plan"]["refused"]
