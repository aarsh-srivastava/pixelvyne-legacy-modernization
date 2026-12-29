"""Two reading errors found by the review of PR 58 (28 Dec).

1. A trigger written ``ON"LONE"`` or ``ON/*c*/lone`` was not tied to its table, so a routine that fires it
   could pass although the trigger is not converted.
2. A column, parameter or query named like a set-aside table (or a longer name starting like one) blocked a
   routine that does not use the table.

Whole-engine tests without a database: Oracle's answers are stood in.
"""

from __future__ import annotations

import random
import re

import pytest

from app.parsers import oracle_parser
from app.parsers.oracle_parser import joined_words, parse_sources, remove_comments
from tests.test_foreign_key_isolation import blocked, offline, passed, routine

LONE = "CREATE TABLE lone (id NUMBER(4) PRIMARY KEY, n NUMBER(4), onhand NUMBER(4));\n"


# ================================================================== 1. the table a trigger is on

def fired_on(header: str):
    source = LONE + f"CREATE OR REPLACE TRIGGER {header}\nBEGIN\n  NULL;\nEND;\n/\n"
    return next(o for o in parse_sources({"1.sql": source}) if o.type.value == "trigger").trigger


@pytest.mark.parametrize("header, events, columns", [
    ('trg AFTER DELETE ON"LONE" FOR EACH ROW', ["delete"], []),
    ('trg AFTER DELETE ON "LONE" FOR EACH ROW', ["delete"], []),
    ("trg AFTER DELETE ON/*c*/lone FOR EACH ROW", ["delete"], []),
    ('trg AFTER DELETE ON/*c*/"LONE"FOR EACH ROW', ["delete"], []),
    ('trg AFTER DELETE ON"LEGACY"."LONE" FOR EACH ROW', ["delete"], []),
    ("trg AFTER DELETE ON/*c*/legacy.lone FOR EACH ROW", ["delete"], []),
    ("trg AFTER DELETE/*c*/ON lone FOR EACH ROW", ["delete"], []),
    ("trg AFTER/*c*/DELETE/*c*/ON/*c*/lone FOR EACH ROW", ["delete"], []),
    ("trg/*c*/AFTER DELETE ON lone FOR EACH ROW", ["delete"], []),
    ("trg INSTEAD/*c*/OF DELETE ON lone", ["delete"], []),
    ("trg AFTER INSERT/*c*/OR/*c*/DELETE ON/*c*/lone", ["insert", "delete"], []),
    ('trg BEFORE UPDATE OF n, onhand OR DELETE ON"LONE"', ["update", "delete"], ["n", "onhand"]),
    ("trg BEFORE UPDATE OF onhand ON/*c*/lone", ["update"], ["onhand"]),
    ("trg BEFORE DELETE OR UPDATE OF onhand, n ON lone", ["delete", "update"], ["onhand", "n"]),
    ("trg BEFORE UPDATE OF/*c*/onhand ON lone", ["update"], ["onhand"]),
    ('trg BEFORE UPDATE OF"ONHAND"ON"LONE"', ["update"], ["onhand"]),
    ("tafterdeleteonhand BEFORE INSERT ON lone", ["insert"], []),
])
def test_a_trigger_is_tied_to_its_table_however_its_header_is_spaced(header, events, columns):
    found = fired_on(header)
    assert found is not None, header
    assert (found.table, found.events, found.update_columns) == ("table:legacy.lone", events, columns)


CHILD = ("CREATE TABLE lone (id NUMBER(4) PRIMARY KEY);\n"
         "CREATE TABLE child (id NUMBER(4) PRIMARY KEY, l NUMBER(4) REFERENCES lone (id) ON DELETE CASCADE);\n")


@pytest.mark.parametrize("on, statement", [
    ('ON"LONE"', "DELETE FROM lone;"), ("ON/*comment*/lone", "DELETE FROM lone;"),
    ('ON"CHILD"', "DELETE FROM lone;"), ("ON/*comment*/child", "DELETE FROM lone;"),
], ids=["quoted", "comment", "quoted-by-cascade", "comment-by-cascade"])
def test_what_fires_a_stopped_trigger_never_passes(on, statement):
    code = (f"CREATE OR REPLACE TRIGGER trg AFTER DELETE {on} FOR EACH ROW BEGIN\n"
            "  INSERT INTO audit_log (id) VALUES (:OLD.id);\nEND;\n/\n")
    result = offline(CHILD, code + routine("f", statement) + routine("g", "SELECT COUNT(*) INTO v FROM lone;", "v NUMBER;"))
    blocked(result, "trigger:legacy.trg", "f")
    passed(result, "function:legacy.g", "table:legacy.lone", "table:legacy.child")
    (finding,) = result.readiness.findings_for("trigger:legacy.trg")
    assert "legacy.audit_log" in finding.detail and "function:legacy.f" in finding.blocks


# ================================================================== 2. names that are no table

TABLES = ("CREATE TABLE lone (id NUMBER(4) PRIMARY KEY, n NUMBER(4), status VARCHAR2(5), dept NUMBER(4), valid_from DATE);\n"
          "CREATE TABLE status (code VARCHAR2(5) PRIMARY KEY, x XMLTYPE);\n"
          "CREATE TABLE dept (id NUMBER(4) PRIMARY KEY, x XMLTYPE);\n"
          "CREATE TABLE d (id NUMBER(4) PRIMARY KEY, x XMLTYPE);\n")


@pytest.mark.parametrize("statement, declare", [
    ("SELECT COUNT(*) INTO v FROM (SELECT status FROM lone);", ""),
    ("SELECT COUNT(*) INTO v FROM (SELECT id, status, COUNT(*) c FROM lone GROUP BY id, status);", ""),
    ("SELECT COUNT(*) INTO v FROM (SELECT id FROM lone WHERE status = 'A' AND dept = 1);", ""),
    ("SELECT COUNT(*) INTO v FROM (SELECT NVL(status, 'A') s FROM lone);", ""),
    ("SELECT COUNT(*) INTO v FROM lone a JOIN lone b ON (status = 'A');", ""),
    ("SELECT COUNT(*) INTO v FROM lone a JOIN lone b ON status = 'A' JOIN lone c ON (1 = dept);", ""),
    ("SELECT COUNT(*) INTO v FROM lone a JOIN lone b ON NVL(dept, status) = 1;", ""),
    ("SELECT COUNT(*) INTO v FROM lone a JOIN lone b USING (id, dept);", ""),
    ("SELECT 1 INTO v FROM dual;", ""),
    ("SELECT 1 INTO v FROM lone, dual;", ""),
    ("WITH dept_x AS (SELECT 1 a FROM dual) SELECT COUNT(*) INTO v FROM lone, dept_x;", ""),
    ("SELECT COUNT(*) INTO v FROM lone WHERE valid_from >= datefrom AND dept = 1;", "datefrom DATE;"),
    ("v := NVL(datefrom, dept);", "datefrom NUMBER; dept NUMBER;"),
    ("MERGE INTO lone l USING (SELECT id, status FROM lone) s ON (l.id = s.id) WHEN MATCHED THEN UPDATE SET l.n = 1;", ""),
    ("INSERT INTO lone (id, status) SELECT id, status FROM (SELECT id, status FROM lone);", ""),
    ("UPDATE (SELECT status, dept, n FROM lone) SET n = 1;", ""),
    ("DELETE FROM (SELECT status FROM lone WHERE dept = 1);", ""),
])
def test_a_name_that_is_no_table_blocks_nothing(statement, declare):
    passed(offline(TABLES, routine("f", statement, "v NUMBER; " + declare)), "function:legacy.f")


@pytest.mark.parametrize("statement", [
    "SELECT COUNT(*) INTO v FROM lone a JOIN lone b ON a.id = b.id, dept;",
    "SELECT COUNT(*) INTO v FROM lone a JOIN lone b ON (a.id = b.id), dept;",
    "SELECT COUNT(*) INTO v FROM lone a JOIN lone b ON a.id = b.id CROSS JOIN dept;",
    "SELECT COUNT(*) INTO v FROM lone a JOIN lone b ON a.id = b.id JOIN (dept c JOIN lone l ON 1 = 1) ON 1 = 1;",
    "SELECT COUNT(*) INTO v FROM lone a JOIN lone b USING (id), dept;",
    "SELECT COUNT(*) INTO v FROM lone a JOIN lone b USING (id) JOIN (lone c CROSS JOIN dept) ON 1 = 1;",
    "SELECT COUNT(*) INTO v FROM lone a JOIN lone b ON a.id IN (SELECT id FROM lone, dept);",
    "SELECT COUNT(*) INTO v FROM (SELECT status FROM lone, dept);",
    "SELECT COUNT(*) INTO v FROM (SELECT status FROM (lone CROSS JOIN dept));",
    "SELECT COUNT(*) INTO v FROM (SELECT status, (SELECT MAX(1) FROM lone, dept) m FROM lone);",
    "SELECT COUNT(*) INTO v FROM (SELECT 1FROM lone, dept);",
    "SELECT COUNT(*) INTO v FROM CONTAINERS(dept);",
    "SELECT COUNT(*) INTO v FROM lone, pick_rows(dept);",
    "UPDATE (SELECT l.n FROM lone l, dept x) SET n = 1;",
    "DELETE FROM (SELECT status FROM (lone CROSS JOIN dept));",
    "WITH a AS (SELECT 1 x FROM lone, dept) SELECT COUNT(*) INTO v FROM a;",
])
def test_a_set_aside_table_next_to_such_names_still_blocks(statement):
    blocked(offline(TABLES, routine("f", statement, "v NUMBER;")), "f")


@pytest.mark.parametrize("statement", [
    "SELECT 1 INTO v FROM lone, d/*c*/ual;", "SELECT 1 INTO v FROM d/*c*/ual;",
    "SELECT 1 INTO v FROM lone, dept/*c*/_x;",
    "SELECT COUNT(*) INTO v FROM (SELECT id, id_/*c*/FROM lone, dept);",
    "SELECT COUNT(*) INTO v FROM (SELECT status/*c*/FROM/*c*/lone, dept);",
])
def test_words_a_removed_comment_joined_still_block(statement):
    """The parser deletes the comment, so d/*c*/ual reads dual: only the upload's text still tells them apart."""
    blocked(offline(TABLES, routine("f", statement, "v NUMBER;")), "f")


def test_joined_words_follows_what_the_parser_does_with_a_comment(monkeypatch):
    """A parser that keeps the two words apart (#60) joins nothing: listing the word anyway would read the code
    the wide way for no reason."""
    monkeypatch.setattr(oracle_parser, "remove_comments", lambda sql: re.sub(r"/\*.*?\*/", " ", sql, flags=re.S))
    assert joined_words("FROM d/*c*/ual, a/*x*//*y*/b") == frozenset()
    monkeypatch.setattr(oracle_parser, "remove_comments", lambda sql: re.sub(r"/\*.*?\*/", "", sql, flags=re.S))
    assert joined_words("FROM d/*c*/ual, a/*x*//*y*/b") == {"dual", "ab"}


def test_joined_words_names_every_word_a_removed_comment_made():
    """Against the parser's own remove_comments: a word that is not in the text with each comment read as a
    space, but is there once the comments are removed, is always listed."""
    # none once the parser puts a space where the comment was (#60)
    made = {"dual", "ab"} if remove_comments("a/*c*/b") == "ab" else set()
    assert joined_words("FROM d/*c*/ual, a/*x*//*y*/b c /*z*/ e 'q/*c*/r' f/*\n*/g") == made
    rng = random.Random(59)
    for _ in range(3000):
        text = "".join(rng.choice(["a", "b1", "$c", " ", "\n", "/*x*/", "/*x\ny*/", "--z\n", "'s'", "'/*x*/'", '"Q"',
                                   '"/*x*/"', ",", "(", "''", "/", "*"]) for _ in range(rng.randrange(12)))
        apart = re.sub(r"('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")|--[^\n]*|/\*.*?\*/", lambda m: m.group(1) or " ", text,
                       flags=re.S)
        made = {w.lower() for w in re.findall(r"[\w$#]+", remove_comments(text))}
        made -= {w.lower() for w in re.findall(r"[\w$#]+", apart)}
        assert made <= joined_words(text), text
