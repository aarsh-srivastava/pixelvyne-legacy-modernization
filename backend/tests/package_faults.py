"""Puts faults into packages: what Oracle refuses must stop every routine of the package (test_package_faults.py).

Two modes. ``with_fault`` puts one known fault at one of several places of a valid package; the code around it never
runs it (IF 1 = 2 THEN ... END IF;), so nothing but reading the code can find it. ``mutated`` deletes, repeats or
swaps random words of the package. No database and no Oracle: that these statements are refused is taken from
Oracle's documented rules. Everything is fixed by the seed."""

from __future__ import annotations

import random
import re
from pathlib import Path

SAMPLE = {p.name: p.read_text(encoding="utf-8")
          for p in sorted((Path(__file__).resolve().parents[2] / "samples" / "oracle").glob("*.sql"))}
PACKAGE_FILE = "03_payroll_pkg.sql"

#: A second valid package, with more kinds of statements than the sample's.
SHOP = """CREATE TABLE item (id NUMBER(6) PRIMARY KEY, name VARCHAR2(30) NOT NULL, price NUMBER(8,2), kind VARCHAR2(5));
CREATE TABLE sale (id NUMBER(6) PRIMARY KEY, item_id NUMBER(6), units NUMBER(5), sold DATE);
CREATE SEQUENCE sale_seq;
CREATE OR REPLACE PACKAGE shop AS
  e_none EXCEPTION;
  c_max CONSTANT NUMBER := 100;
  FUNCTION total (p_item IN NUMBER, p_from IN DATE DEFAULT SYSDATE) RETURN NUMBER;
  PROCEDURE sell (p_item IN NUMBER, p_units IN NUMBER, p_id OUT NUMBER);
  PROCEDURE discount (p_kind IN VARCHAR2, p_percent IN NUMBER);
END shop;
/
CREATE OR REPLACE PACKAGE BODY shop AS
  g_count NUMBER := 0;
  FUNCTION price_of (p_item IN NUMBER) RETURN NUMBER IS
    v_price item.price%TYPE;
  BEGIN
    SELECT price INTO v_price FROM item WHERE id = p_item;
    RETURN NVL(v_price, 0);
  EXCEPTION
    WHEN NO_DATA_FOUND THEN
      RETURN 0;
  END price_of;

  FUNCTION total (p_item IN NUMBER, p_from IN DATE DEFAULT SYSDATE) RETURN NUMBER IS
    v_total NUMBER := 0;
  BEGIN
    FOR r IN (SELECT s.units, i.price FROM sale s JOIN item i ON i.id = s.item_id WHERE s.sold >= p_from) LOOP
      v_total := v_total + r.units * r.price;
    END LOOP;
    RETURN ROUND(v_total, 2);
  END total;

  PROCEDURE sell (p_item IN NUMBER, p_units IN NUMBER, p_id OUT NUMBER) IS
  BEGIN
    IF p_units <= 0 OR p_units > c_max THEN
      RAISE e_none;
    END IF;
    SELECT sale_seq.NEXTVAL INTO p_id FROM dual;
    INSERT INTO sale (id, item_id, units, sold) VALUES (p_id, p_item, p_units, SYSDATE);
    g_count := g_count + 1;
  END sell;

  PROCEDURE discount (p_kind IN VARCHAR2, p_percent IN NUMBER) IS
    v_new NUMBER(8,2);
  BEGIN
    FOR r IN (SELECT id FROM item WHERE kind = p_kind) LOOP
      v_new := price_of(r.id) * (1 - p_percent / 100);
      UPDATE item SET price = v_new WHERE id = r.id;
    END LOOP;
  END discount;
BEGIN
  g_count := 1;
END shop;
/
"""

#: name -> (declarations, statement). {t} is a table, {c} a column of it, {f} a public function of the package.
#: q is a NUMBER, b a BOOLEAN, p_in an IN parameter of the block's own routine, pout(x OUT NUMBER) a procedure.
FAULTS = {
    # found by the review of 44173f1
    "empty if": ("", "IF 1 = 2 THEN END IF;"),
    "empty block": ("", "BEGIN END;"),
    "query as a value": ("", "q := (SELECT 1 FROM dual);"),
    "exists outside SQL": ("", "IF EXISTS (SELECT 1 FROM dual) THEN NULL; END IF;"),
    "decode outside SQL": ("", "q := DECODE(q, 1, 2, 3);"),
    "aggregate outside SQL": ("", "q := SUM(1);"),
    "limit": ("", "SELECT {c} INTO q FROM {t} LIMIT 1;"),
    "as before a table alias": ("", "SELECT COUNT(*) INTO q FROM {t} AS e;"),
    "nvl with one argument": ("", "q := NVL(1);"),
    "loop variable assigned": ("", "FOR i IN 1..2 LOOP i := 1; END LOOP;"),
    "raise outside a handler": ("", "RAISE;"),
    "too few values": ("", "INSERT INTO {t} ({c}, {d}) VALUES (1);"),
    "column written twice": ("", "INSERT INTO {t} ({c}, {c}) VALUES (1, 2);"),
    "group by missing": ("", "SELECT {c}, COUNT(*) INTO q, q FROM {t};"),
    "varchar2 without length": ("s VARCHAR2;", "NULL;"),
    "constant without value": ("k CONSTANT NUMBER;", "NULL;"),
    "in parameter as out argument": ("", "pout(p_in);"),
    "select into an in parameter": ("", "SELECT 1 INTO p_in FROM dual;"),
    "parameter with a size": ("PROCEDURE sized (x NUMBER(5)) IS BEGIN NULL; END;", "NULL;"),
    "exception_init of nothing": ("PRAGMA EXCEPTION_INIT(nope, -20001);", "NULL;"),
    "one end too many": ("", "NULL; END;"),
    # and more of the same kinds
    "undeclared name": ("", "q := nope + 1;"),
    "undeclared column": ("", "SELECT nope INTO q FROM {t};"),
    "undeclared column of an alias": ("", "SELECT x.nope INTO q FROM {t} x;"),
    "undeclared table after a comma": ("", "SELECT COUNT(*) INTO q FROM {t} a, nope b;"),
    "undeclared function": ("", "q := nope(1);"),
    "undeclared exception": ("", "RAISE nope;"),
    "undeclared type": ("x nope;", "NULL;"),
    "name of an inner block": ("", "BEGIN DECLARE z NUMBER; BEGIN z := 1; END; z := 2; END;"),
    "loop variable after the loop": ("", "BEGIN FOR i IN 1..2 LOOP NULL; END LOOP; q := i; END;"),
    "declared twice": ("x NUMBER; x NUMBER;", "NULL;"),
    "wrong number of arguments": ("", "pout(q, q);"),
    "procedure as a function": ("", "q := pout(q);"),
    "function as a statement": ("", "ABS(1);"),
    "expression as out argument": ("", "pout(q + 1);"),
    "constant assigned": ("k CONSTANT NUMBER := 1;", "k := 2;"),
    "number as a condition": ("", "IF q THEN NULL; END IF;"),
    "condition as a number": ("", "q := (q = 1);"),
    "condition in a query": ("", "SELECT q = 1 INTO q FROM dual;"),
    "true in a query": ("", "SELECT COUNT(*) INTO q FROM {t} WHERE TRUE;"),
    "boolean in a query": ("", "SELECT COUNT(*) INTO q FROM {t} WHERE b;"),
    "aggregate in where": ("", "SELECT COUNT(*) INTO q FROM {t} WHERE COUNT(*) > 1;"),
    "aggregate of an aggregate": ("", "SELECT SUM(COUNT(*)) INTO q FROM {t};"),
    "aggregate with a function": ("", "SELECT TRUNC({c}) INTO q FROM {t} HAVING COUNT(*) > 1;"),
    "rownum in values": ("", "INSERT INTO {t} ({c}) VALUES (ROWNUM);"),
    "rownum outside SQL": ("", "q := ROWNUM;"),
    "sqlcode in a query": ("", "SELECT SQLCODE INTO q FROM dual;"),
    "into too many": ("", "SELECT {c} INTO q, q FROM {t};"),
    "into too few": ("", "SELECT {c}, {c} INTO q FROM {t};"),
    "select without into": ("", "SELECT {c} FROM {t};"),
    "select without from": ("", "SELECT 1 INTO q;"),
    "ambiguous column": ("", "SELECT {c} INTO q FROM {t} a JOIN {t} b ON a.{c} = b.{c};"),
    "one alias twice": ("", "SELECT 1 INTO q FROM {t} a, {t} a;"),
    "table name behind its alias": ("", "SELECT {t}.{c} INTO q FROM {t} a;"),
    "join without on": ("", "SELECT 1 INTO q FROM {t} a JOIN {t} b;"),
    "union of different widths": ("", "FOR r IN (SELECT {c} FROM {t} UNION SELECT {c}, {d} FROM {t}) LOOP NULL; END LOOP;"),
    "order by a missing column": ("", "FOR r IN (SELECT {c} FROM {t} ORDER BY 2) LOOP NULL; END LOOP;"),
    "order by in a condition": ("", "SELECT 1 INTO q FROM dual WHERE 1 IN (SELECT {c} FROM {t} ORDER BY {c});"),
    "two columns in a condition": ("", "SELECT 1 INTO q FROM dual WHERE 1 IN (SELECT {c}, {d} FROM {t});"),
    "field a loop row lacks": ("", "FOR r IN (SELECT {c} FROM {t}) LOOP q := r.nope; END LOOP;"),
    "row as a value": ("", "FOR r IN (SELECT {c} FROM {t}) LOOP q := r; END LOOP;"),
    "update of a missing column": ("", "UPDATE {t} SET nope = 1;"),
    "update of a column twice": ("", "UPDATE {t} SET {c} = 1, {c} = 2;"),
    "update without set": ("", "UPDATE {t} {c} = 1;"),
    "update with from": ("", "UPDATE {t} SET {c} = 1 FROM dual;"),
    "delete with two tables": ("", "DELETE FROM {t}, dual;"),
    "exit outside a loop": ("", "EXIT;"),
    "exit to an unknown label": ("", "LOOP EXIT nope; END LOOP;"),
    "end if as endif": ("", "IF 1 = 2 THEN NULL; ENDIF;"),
    "else if": ("", "IF 1 = 2 THEN NULL; ELSE IF 1 = 3 THEN NULL; END IF;"),
    "missing then": ("", "IF 1 = 2 NULL; END IF;"),
    "missing semicolon": ("", "q := 1 q := 2;"),
    "missing operand": ("", "q := 1 + ;"),
    "double operator": ("", "q := 1 * / 2;"),
    "equals for assignment": ("", "q = 1;"),
    "assignment in a condition": ("", "IF q := 1 THEN NULL; END IF;"),
    "percent operator": ("", "q := 5 % 2;"),
    "postgres cast": ("", "q := '1'::NUMBER;"),
    "elsif after else": ("", "IF 1 = 2 THEN NULL; ELSE NULL; ELSIF 1 = 3 THEN NULL; END IF;"),
    "others is not last": ("", "BEGIN NULL; EXCEPTION WHEN OTHERS THEN NULL; WHEN NO_DATA_FOUND THEN NULL; END;"),
    "handler without a statement": ("", "BEGIN NULL; EXCEPTION WHEN OTHERS THEN END;"),
    "size out of range": ("s VARCHAR2(40000);", "NULL;"),
    "precision out of range": ("x NUMBER(50);", "NULL;"),
    "reserved word as a name": ("level NUMBER;", "NULL;"),
    "bind variable": ("", "q := :x;"),
    "date that is none": ("", "IF SYSDATE > DATE '2024-13-01' THEN NULL; END IF;"),
    "private function in a query": ("FUNCTION own RETURN NUMBER IS BEGIN RETURN 1; END;", "SELECT own INTO q FROM dual;"),
    "not null without value": ("x NUMBER NOT NULL;", "NULL;"),
    "cursor with too few targets": ("CURSOR c IS SELECT {c}, {d} FROM {t};", "OPEN c; FETCH c INTO q; CLOSE c;"),
    "unknown cursor": ("", "OPEN nope;"),
    "default of the wrong kind": ("x BOOLEAN := 1;", "NULL;"),
    "nextval in where": ("", "SELECT 1 INTO q FROM dual WHERE {s}.NEXTVAL > 1;"),
    "function result dropped": ("", "{f}(1);"),
    # found by the review of ba78d2b
    "null for not null": ("n NUMBER NOT NULL := NULL;", "NULL;"),
    "empty text for not null": ("n VARCHAR2(5) NOT NULL := '';", "NULL;"),
    "null assigned to not null": ("n NUMBER NOT NULL := 1;", "n := NULL;"),
    "not null in brackets": ("n NUMBER NOT NULL := 1;", "n := (NULL);"),
    "not null read by into": ("n NUMBER NOT NULL := 1;", "SELECT {c} INTO n FROM {t};"),
    "cursor row with one name twice": ("", "FOR r IN (SELECT {c}, {c} FROM {t}) LOOP NULL; END LOOP;"),
    "cursor with one name twice": ("CURSOR c IS SELECT {c}, {c} FROM {t};", "FOR r IN c LOOP NULL; END LOOP;"),
    "for update after fetch first": ("", "FOR r IN (SELECT {c} FROM {t} FETCH FIRST 1 ROWS ONLY FOR UPDATE) LOOP NULL; END LOOP;"),
    "for update in insert": ("", "INSERT INTO {t} ({c}) SELECT {c} FROM {t} FOR UPDATE;"),
    "for update of an aggregate": ("", "SELECT COUNT(*) INTO q FROM {t} FOR UPDATE;"),
    "for update with distinct": ("", "SELECT DISTINCT {c} INTO q FROM {t} FOR UPDATE;"),
    "for update with group by": ("", "SELECT {c} INTO q FROM {t} GROUP BY {c} FOR UPDATE;"),
    "for update in a subquery": ("", "SELECT 1 INTO q FROM dual WHERE 1 IN (SELECT {c} FROM {t} FOR UPDATE);"),
    "for update in a from list": ("", "SELECT 1 INTO q FROM (SELECT {c} FROM {t} FOR UPDATE);"),
    "nextval with order by": ("", "SELECT {s}.NEXTVAL INTO q FROM {t} ORDER BY {c};"),
    "nextval with group by": ("", "SELECT {s}.NEXTVAL INTO q FROM {t} GROUP BY {c};"),
    "currval with distinct": ("", "SELECT DISTINCT {s}.CURRVAL INTO q FROM {t};"),
    "nextval in returning": ("", "UPDATE {t} SET {c} = 1 RETURNING {s}.NEXTVAL INTO q;"),
    "nextval in a subquery": ("", "SELECT (SELECT {s}.NEXTVAL FROM dual) INTO q FROM dual;"),
    "currval in where": ("", "DELETE FROM {t} WHERE {c} = {s}.CURRVAL;"),
    "subquery in group by": ("", "SELECT COUNT(*) INTO q FROM {t} GROUP BY (SELECT 1 FROM dual);"),
    "case of a record": ("r {t}%ROWTYPE;", "CASE r WHEN r THEN NULL; END CASE;"),
    "case value of a record": ("r {t}%ROWTYPE;", "q := CASE r WHEN r THEN 1 END;"),
    "records compared": ("r {t}%ROWTYPE;", "IF r = r THEN NULL; END IF;"),
    "record compared with null": ("r {t}%ROWTYPE;", "IF NULL = r THEN NULL; END IF;"),
    "collections compared": ("TYPE l IS TABLE OF NUMBER; a l;", "CASE a WHEN a THEN NULL; END CASE;"),
    "with name twice": ("", "FOR r IN (WITH w AS (SELECT 1 x FROM dual), w AS (SELECT 2 x FROM dual) SELECT x FROM w) LOOP NULL; "
                            "END LOOP;"),
    "local routine twice": ("PROCEDURE l IS BEGIN NULL; END; PROCEDURE l IS BEGIN NULL; END;", "NULL;"),
    "exception handled twice": ("", "BEGIN NULL; EXCEPTION WHEN e0 THEN NULL; WHEN {p}.e0 THEN NULL; END;"),
    "exception handled twice by number": (
        "e1 EXCEPTION; PRAGMA EXCEPTION_INIT(e1, -1);", "BEGIN NULL; EXCEPTION WHEN e1 THEN NULL; WHEN DUP_VAL_ON_INDEX THEN NULL; END;"),
    "two exceptions of one number": (
        "e1 EXCEPTION; e2 EXCEPTION; PRAGMA EXCEPTION_INIT(e1, -20001); PRAGMA EXCEPTION_INIT(e2, -20001);",
        "BEGIN NULL; EXCEPTION WHEN e1 THEN NULL; WHEN e2 THEN NULL; END;"),
    # found by the reviews of 1f61937: NULL and conditions in SQL
    "null as a condition": ("", "SELECT COUNT(*) INTO q FROM {t} WHERE NULL;"),
    "not null as a condition": ("", "SELECT COUNT(*) INTO q FROM {t} WHERE NOT NULL;"),
    "null in brackets as a condition": ("", "UPDATE {t} SET {c} = 1 WHERE (NULL);"),
    "or null": ("", "SELECT COUNT(*) INTO q FROM {t} WHERE {c} = 1 OR NULL;"),
    "null and": ("", "DELETE FROM {t} WHERE NULL AND {c} = 1;"),
    "join on null": ("", "SELECT COUNT(*) INTO q FROM {t} x JOIN {t} y ON NULL;"),
    "case when null in a query": ("", "SELECT CASE WHEN NULL THEN 1 ELSE 2 END INTO q FROM {t};"),
    "null as an inner condition": ("", "SELECT COUNT(*) INTO q FROM {t} WHERE EXISTS (SELECT 1 FROM {t} WHERE NULL);"),
    "cursor where null": ("CURSOR c IS SELECT {c} FROM {t} WHERE NULL;", "NULL;"),
    "condition is null in a query": ("", "SELECT COUNT(*) INTO q FROM {t} WHERE ({c} = 1) IS NULL;"),
    "condition is not null in a query": ("", "SELECT CASE WHEN ({c} IN (1, 2)) IS NOT NULL THEN 1 END INTO q FROM {t};"),
    # the third argument of RAISE_APPLICATION_ERROR is a BOOLEAN
    "error with a number": ("", "RAISE_APPLICATION_ERROR(-20001, 'x', 1);"),
    "error with a text": ("", "RAISE_APPLICATION_ERROR(-20001, 'x', 'TRUE');"),
    "error with a record": ("r {t}%ROWTYPE;", "RAISE_APPLICATION_ERROR(-20001, 'x', r);"),
    "error with a collection": ("TYPE l IS TABLE OF NUMBER; a l;", "RAISE_APPLICATION_ERROR(-20001, 'x', a);"),
    # BULK COLLECT needs whole numbers as the index
    "bulk collect by text": ("TYPE m IS TABLE OF NUMBER INDEX BY VARCHAR2(10); a m;", "SELECT {c} BULK COLLECT INTO a FROM {t};"),
    "bulk fetch by text": ("TYPE m IS TABLE OF NUMBER INDEX BY VARCHAR2(10); a m; CURSOR c IS SELECT {c} FROM {t};",
                           "OPEN c; FETCH c BULK COLLECT INTO a; CLOSE c;"),
    "bulk returning by text": ("TYPE m IS TABLE OF NUMBER INDEX BY VARCHAR2(10); a m;",
                               "DELETE FROM {t} RETURNING {c} BULK COLLECT INTO a;"),
    # RETURNING
    "subquery in returning": ("", "UPDATE {t} SET {c} = 1 RETURNING (SELECT 1 FROM dual) INTO q;"),
    "subquery in a function in returning": ("", "DELETE FROM {t} RETURNING NVL((SELECT 1 FROM dual), 2) INTO q;"),
    "exists in returning": ("", "DELETE FROM {t} RETURNING CASE WHEN EXISTS (SELECT 1 FROM dual) THEN 1 ELSE 0 END INTO q;"),
    # records
    "own record into a row": ("TYPE rt IS RECORD (a NUMBER, b NUMBER); u rt; CURSOR c IS SELECT {c}, {d} FROM {t}; r c%ROWTYPE;",
                              "r := u;"),
    "own record as a row argument": (
        "TYPE rt IS RECORD (a NUMBER, b NUMBER); u rt; CURSOR c IS SELECT {c}, {d} FROM {t}; "
        "PROCEDURE z (p c%ROWTYPE) IS BEGIN NULL; END;", "z(u);"),
    "row of other columns": ("CURSOR c IS SELECT {c} FROM {t}; r c%ROWTYPE; CURSOR e IS SELECT {d} FROM {t}; z e%ROWTYPE;", "r := z;"),
    "null for a record parameter": ("PROCEDURE z (p {t}%ROWTYPE) IS BEGIN NULL; END;", "z(NULL);"),
    # sizes
    "char too long for sql": ("", "SELECT LENGTH(CAST({c} AS CHAR(3000))) INTO q FROM {t};"),
    "varchar2 too long for sql": ("", "SELECT LENGTH(CAST({c} AS VARCHAR2(32767))) INTO q FROM {t};"),
    "number out of range": ("", "q := 1e200;"),
    "number too small": ("", "q := 1e-200;"),
    "text too long for sql": ("", "SELECT LENGTH('" + "a" * 4001 + "') INTO q FROM dual;"),
    "column_value as an alias": ("", "FOR r IN (SELECT {c} AS COLUMN_VALUE FROM {t}) LOOP NULL; END LOOP;"),
    "nested_table_id as an alias": ("", "FOR r IN (SELECT {c} NESTED_TABLE_ID FROM {t}) LOOP NULL; END LOOP;"),
    # not certain without Oracle: refused
    "to_char of null": ("s VARCHAR2(9);", "s := TO_CHAR(NULL);"),
    "trunc of null": ("", "q := TRUNC((NULL));"),
    "nvl of null": ("", "q := NVL(NULL, 1);"),
    "greatest of null": ("", "q := GREATEST(NULL, NULL);"),
    "nullif of null in brackets": ("", "q := NULLIF((NULL), 1);"),
    "coalesce of nulls": ("", "q := COALESCE(NULL, NULL);"),
    "extract from null": ("", "q := EXTRACT(YEAR FROM NULL);"),
    "minus null": ("", "q := -NULL;"),
    "null plus null": ("", "q := NULL + NULL;"),
    "date plus null": ("", "IF SYSDATE + NULL > SYSDATE THEN NULL; END IF;"),
    "null times": ("", "q := NULL * 2;"),
    "null compared with null": ("", "IF NULL = NULL THEN NULL; END IF;"),
    "null between": ("", "IF NULL BETWEEN 1 AND 2 THEN NULL; END IF;"),
    "loop to null": ("", "FOR i IN 1..NULL LOOP NULL; END LOOP;"),
    "null as a bind value": ("", "EXECUTE IMMEDIATE 'BEGIN NULL; END;' USING (NULL);"),
    "null run as sql": ("", "EXECUTE IMMEDIATE NULL;"),
    "autonomous twice": ("PRAGMA AUTONOMOUS_TRANSACTION; PRAGMA AUTONOMOUS_TRANSACTION;", "NULL;"),
    "column from two levels up": (
        "", "SELECT COUNT(*) INTO q FROM {t} o WHERE EXISTS (SELECT 1 FROM (SELECT x.{c} FROM {t} x WHERE x.{c} = o.{c}) i);"),
    "column from two queries up": (
        "", "SELECT COUNT(*) INTO q FROM {t} o WHERE EXISTS (SELECT 1 FROM {t} x WHERE EXISTS "
            "(SELECT 1 FROM {t} y WHERE y.{c} = o.{c}));"),
    "varray element deleted": ("TYPE v IS VARRAY(5) OF NUMBER; a v;", "a.DELETE(1);"),
    "case of records": ("r {t}%ROWTYPE; z {t}%ROWTYPE;", "z := CASE WHEN b THEN r ELSE r END;"),
    "record with a boolean as into target": ("TYPE x IS RECORD (a NUMBER, f BOOLEAN); r x;", "SELECT 1, 2 INTO r FROM dual;"),
}
#: Faults of the package itself: (pattern, replacement) on its text, {p} is its name.
PACKAGE_FAULTS = {
    "undeclared name in a declaration": (r"(PACKAGE BODY {p} AS\n)", r"\1  g_bad NUMBER := nope;\n"),
    "empty initialisation": (r"(END \w+;\n)(?:BEGIN\n  g_count := 1;\n)?(END {p};\n/\n)$", r"\1BEGIN\n\2"),
    "broken initialisation": (r"(END \w+;\n)(?:BEGIN\n  g_count := 1;\n)?(END {p};\n/\n)$", r"\1BEGIN\n  RAISE;\n\2"),
    "routine announced only": (r"(PACKAGE {p} AS\n)", r"\1  PROCEDURE missing;\n"),
    "parameter with a size": (r"(PACKAGE {p} AS\n)", r"\1  PROCEDURE sized (x IN VARCHAR2(5));\n"),
    "constant without value": (r"(PACKAGE {p} AS\n)", r"\1  k CONSTANT NUMBER;\n"),
    "exception_init of nothing": (r"(PACKAGE BODY {p} AS\n)", r"\1  PRAGMA EXCEPTION_INIT(nope, -1);\n"),
    "variable after a routine": (r"(END \w+;\n)((?:BEGIN\n  g_count := 1;\n)?END {p};\n/\n)$", r"\1  late NUMBER;\n\2"),
    "one end too many": (r"(END {p};\n)(/\n)$", r"\1END {p};\n\2"),
    "no end": (r"END {p};\n/\n$", "/\n"),
}
#: Where a statement goes: at the start or end of the first or last routine, or inside a nested block.
PLACES = ("first start", "last start", "last end", "nested")
UPLOADS = {
    "payroll": (SAMPLE, PACKAGE_FILE, "payroll_pkg", dict(t="payroll_runs", c="run_id", d="emp_id", f="net_pay", p="payroll_pkg",
                                                          s="payroll_run_seq")),
    "shop": ({"shop.sql": SHOP}, "shop.sql", "shop", dict(t="sale", c="id", d="units", f="total", p="shop", s="sale_seq")),
}
_NEVER = ("  DECLARE\n    q NUMBER; b BOOLEAN;\n    PROCEDURE pout (x OUT NUMBER) IS BEGIN x := 1; END pout;\n"
          "    PROCEDURE holder (p_in IN NUMBER) IS\n      {declare}\n    BEGIN\n      IF 1 = 2 THEN {statement} END IF;\n"
          "    END holder;\n  BEGIN\n    holder(1);\n  END;\n")


def _insert(text: str, package: str, place: str, code: str) -> str:
    """``text`` with ``code`` at ``place`` of the body of ``package``."""
    head = re.search(rf"PACKAGE BODY {package} ", text).start()
    begins = [m.end() for m in re.finditer(r"^  BEGIN\n", text[head:], re.M)]
    ends = [m.start() for m in re.finditer(r"^  END \w+;$", text[head:], re.M)]
    at = {"first start": begins[0], "last start": begins[-1], "nested": begins[-1], "last end": ends[-1]}[place] + head
    if place == "nested":
        code = f"  FOR n1 IN 1..2 LOOP\n    IF n1 = 1 THEN\n      NULL;\n    ELSE\n{code}    END IF;\n  END LOOP;\n"
    return text[:at] + code + text[at:]


def with_fault(upload: str, fault: str | None, place: str) -> dict[str, str]:
    """The files of ``upload`` with ``fault`` at ``place``; without one the same block holds NULL."""
    files, file, package, names = UPLOADS[upload]
    declare, statement = FAULTS[fault] if fault else ("", "NULL;")
    code = _NEVER.replace("{declare}", declare).replace("{statement}", statement)
    for key, value in names.items():
        code = code.replace("{" + key + "}", value)
    text = _insert(files[file], package, place, code)
    if "e0" in statement:
        text = text.replace(f"PACKAGE {package} AS\n", f"PACKAGE {package} AS\n  e0 EXCEPTION;\n")
    return {**files, file: text}


def with_package_fault(upload: str, fault: str) -> dict[str, str]:
    files, file, package, _ = UPLOADS[upload]
    pattern, replacement = (x.replace("{p}", package) for x in PACKAGE_FAULTS[fault])
    text, count = re.subn(pattern, replacement, files[file])
    assert count == 1, (upload, fault)
    return {**files, file: text}


_WORD = re.compile(r"'[^']*'|[\w$#.]+|:=|=>|\|\||<=|>=|<>|[^\w\s]")


def mutated(upload: str, seed: int) -> tuple[dict[str, str], str]:
    """The files with one random word of the package deleted, repeated or swapped with another, and what was done."""
    rng = random.Random(f"{upload} {seed}")
    files, file, package, _ = UPLOADS[upload]
    text = files[file]
    start = re.search(rf"^CREATE OR REPLACE PACKAGE {package} ", text, re.M).end()
    comments = [m.span() for m in re.finditer(r"--[^\n]*", text)]
    words = [m for m in _WORD.finditer(text, start) if not any(a <= m.start() < b for a, b in comments)
             and m.group() not in ("/", "CREATE", "OR", "REPLACE", "PACKAGE", "BODY", package)]
    how = rng.choice(("delete", "repeat", "swap"))
    a = rng.choice(words)
    line = text.count("\n", 0, a.start()) + 1
    if how == "delete":
        text, what = text[:a.start()] + text[a.end():], a.group()
    elif how == "repeat":
        text, what = text[:a.end()] + " " + a.group() + text[a.end():], a.group()
    else:
        a, b = sorted((a, rng.choice(words)), key=lambda m: m.start())
        if a.start() != b.start():
            text = text[:a.start()] + b.group() + text[a.end():b.start()] + a.group() + text[b.end():]
        what = f"{a.group()} and {b.group()}, line {text.count(chr(10), 0, b.start()) + 1}"
    return {**files, file: text}, f"{how} {what} (line {line})"
