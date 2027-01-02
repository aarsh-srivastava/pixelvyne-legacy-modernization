"""Code that reads a sequence's number back from a table never ends plain ``passed`` (the GPT's limit 1 for #94, 1 Jan).

The number can reach a table where a copied row already has it, and no test of the object shows that. The object and
what depends on it end ``passed_needs_review`` at best (app/migration/number_read_back.py). Also here: limit 2, a trigger
that renames NEW. No Oracle and no Gemini ran: a stand-in returns what Gemini could.
"""

from __future__ import annotations

import pytest

from app.contracts import SourceFile
from app.contracts.statuses import SIGN_OFF
from app.migration.converter import OracleToPostgresConverter
from app.migration.llm_fallback import GeminiFallback
from app.orchestration.pipeline import analyse
from app.schema.active import schema_map_in_use
from tests.test_converter import FakeDeployer
from tests.test_llm_fallback import FakeGenerate, answer
from tests.test_pipeline_engine import FakeStages, run, statuses

TABLES = """CREATE TABLE a (id NUMBER, n NUMBER);
CREATE TABLE b (id NUMBER, a_id NUMBER, n NUMBER);
CREATE TABLE plain (id NUMBER, n NUMBER);
CREATE SEQUENCE s;
"""
WRITER = "CREATE PROCEDURE w IS BEGIN INSERT INTO a (id, n) VALUES (s.NEXTVAL, 1); END;\n/\n"
PROC = "CREATE PROCEDURE p(x NUMBER) IS\n v NUMBER; rec a%%ROWTYPE;\nBEGIN\n%s\nEND;\n/\n"
VIEW = "CREATE VIEW v_a AS SELECT n, id AS num FROM a;\n/\n"


def _read(*code: str) -> dict[str, str]:
    with schema_map_in_use({"legacy": "public"}):
        found = analyse([SourceFile.of("a.sql", TABLES + WRITER + "".join(code))]).read_back
    return {i.split(".", 1)[1]: columns for i, columns in found.items()}


@pytest.mark.parametrize("body", [
    "SELECT id INTO v FROM a WHERE n = x; INSERT INTO b (id) VALUES (v);", "SELECT MAX(id) INTO v FROM a;",
    "SELECT NVL(MAX(t.id), 0) + 1 INTO v FROM a t;", "select legacy.a.id into v from legacy.a;", 'SELECT "ID" INTO v FROM "A";',
    "SELECT * INTO rec FROM a WHERE n = x;", "SELECT t.* INTO rec FROM a t;", "SELECT b.n, a.id INTO v, v FROM b JOIN a ON a.n = b.n;",
    "INSERT INTO b (id) SELECT id FROM a;", "INSERT INTO b SELECT id, n, n FROM a;",
    "INSERT INTO b (id) VALUES ((SELECT MAX(id) FROM a));",
    "FOR r IN (SELECT id FROM a) LOOP INSERT INTO b (id) VALUES (r.id); END LOOP;",
    "FOR r IN (SELECT n, id num FROM a ORDER BY n) LOOP INSERT INTO b (id) VALUES (r.num); END LOOP;",
    "UPDATE b SET a_id = (SELECT MAX(id) FROM a);", "UPDATE b SET (a_id, n) = (SELECT id, n FROM a WHERE n = 1);", "UPDATE a SET n = id;",
    "UPDATE a SET n = CASE WHEN n = 1 THEN id ELSE 0 END;", "UPDATE a SET n = 2 RETURNING id INTO v;",
    "DELETE FROM a WHERE n = 1 RETURNING id INTO v;",
    "MERGE INTO b USING a ON (b.n = a.n) WHEN NOT MATCHED THEN INSERT (id) VALUES (a.id);",
    "MERGE INTO b USING a t ON (b.n = t.n) WHEN MATCHED THEN UPDATE SET b.a_id = t.id;",
    "SELECT CASE WHEN n = 1 THEN 0 ELSE id END INTO v FROM a;", "IF x = 1 THEN SELECT id INTO v FROM a; END IF;",
    "SELECT q.num INTO v FROM (SELECT id num FROM a) q;", "SELECT id INTO v FROM plain, a;", "OPEN c FOR SELECT id FROM a;",
    "SELECT y.id INTO v FROM (SELECT MAX(n) q FROM plain) x, a y WHERE y.n = x.q;",
    "SELECT y.id INTO v FROM plain x JOIN plain w ON w.id = x.id, a y;", "SELECT y.id INTO v FROM plain x JOIN plain w USING (id), a y;",
    "SELECT y.id INTO v FROM plain x JOIN plain w ON (w.id = x.id AND w.n IN (1, 2)), plain z, a y;",
    "SELECT y.id INTO v FROM plain x JOIN plain w ON w.id = CASE WHEN x.id = 1 THEN 1 ELSE 2 END, a y WHERE y.n = 1;",
    "FOR r IN (SELECT y.id FROM (SELECT 1 q FROM plain) x, a y) LOOP INSERT INTO b (id) VALUES (r.id); END LOOP;",
    "INSERT INTO b (id) SELECT y.id FROM (SELECT 1 q FROM plain) x, a y;", "SELECT id INTO v FROM (a);", "SELECT y.id INTO v FROM (a) y;",
    "SELECT y.id INTO v FROM ((a)) y;", "SELECT y.id INTO v FROM (plain x JOIN a y ON x.id = y.n);",
    "SELECT y.id INTO v FROM (plain x JOIN plain z ON x.id = z.n) JOIN a y ON y.n = x.n;", "SELECT y.id INTO v FROM ONLY (a) y;",
    "SELECT y.id INTO v FROM a SAMPLE (10) y;", "SELECT y.id INTO v FROM a SAMPLE BLOCK (10) SEED (1) y;",
    "SELECT y.id INTO v FROM a PARTITION (p1) y;", "SELECT y.id INTO v FROM plain PARTITION (p1) x, a y;",
    "MERGE INTO a USING plain q ON (a.n = q.n) WHEN MATCHED THEN UPDATE SET a.n = a.id;", "DELETE a WHERE n = 1 RETURNING id INTO v;",
    "DELETE a y WHERE y.n = 1 RETURNING y.id INTO v;", "SELECT CONNECT_BY_ROOT id INTO v FROM a CONNECT BY PRIOR id = n;",
])
def test_a_number_that_is_read_back_is_found(body):
    assert _read(PROC % body) == {"p": "a.id"}


@pytest.mark.parametrize("body", [
    "SELECT n INTO v FROM a WHERE id = x;", "UPDATE a SET n = 2 WHERE id = x;", "DELETE FROM a WHERE id IN (1, 2);",
    "SELECT COUNT(id) INTO v FROM a;",
    "SELECT COUNT(*) INTO v FROM a;", "SELECT n INTO v FROM b WHERE EXISTS (SELECT 1 FROM a WHERE a.id = b.a_id);",
    "SELECT n INTO v FROM b WHERE a_id IN (SELECT id FROM a);", "SELECT n INTO v FROM a WHERE id = (SELECT MAX(id) FROM a);",
    "SELECT b.n INTO v FROM b JOIN a ON a.id = b.a_id ORDER BY a.id;", "SELECT COUNT(*) INTO v FROM a GROUP BY id;",
    "SELECT id INTO v FROM plain;",
    "INSERT INTO a (id, n) VALUES (s.NEXTVAL, x);", "INSERT INTO a (id, n) SELECT s.NEXTVAL, id FROM plain;",
    "INSERT INTO a (id, n) SELECT s.NEXTVAL, n FROM b;",
    "UPDATE a SET id = s.NEXTVAL, n = 1;", "SELECT b.id INTO v FROM a, b;",
    "SELECT x.id INTO v FROM plain x JOIN a y ON y.id = x.id, b;",
    "SELECT x.id INTO v FROM (plain) x, a y;", "SELECT n id INTO v FROM a;", "SELECT n AS id INTO v FROM a;",
    "SELECT CASE WHEN id = 1 THEN n ELSE 0 END INTO v FROM a;", "UPDATE a SET n = 2 RETURNING n INTO v;",
    "v := x; -- SELECT id INTO v FROM a",
    "INSERT INTO b (id) VALUES (x);",
])
def test_a_number_that_is_only_compared_counted_or_filled_is_not(body):
    assert _read(PROC % body) == {}


def test_a_column_that_no_sequence_fills_is_not_a_number_to_follow():
    with schema_map_in_use({"legacy": "public"}):
        assert analyse([SourceFile.of("a.sql", TABLES + PROC % "SELECT id INTO v FROM a;")]).read_back == {}


@pytest.mark.parametrize("body, taken", [
    ("INSERT INTO b (a_id) VALUES (:OLD.id);", True), ("IF :NEW.n = 1 THEN INSERT INTO b (a_id) VALUES (:OLD.id); END IF;", True),
    ("IF :OLD.id > 5 THEN INSERT INTO b (a_id) VALUES (1); END IF;", False), ("UPDATE b SET n = 1 WHERE a_id = :OLD.id;", False),
    ("INSERT INTO b (a_id) VALUES (:OLD.n);", False),
])
@pytest.mark.parametrize("head, name", [("", "OLD"), ("REFERENCING OLD AS o ", "o"), ("REFERENCING NEW AS x OLD AS o ", "o")])
def test_the_old_value_in_a_trigger(body, taken, head, name):
    body = body.replace(":OLD", f":{name}").replace(":NEW", ":x" if "NEW AS x" in head else ":NEW")
    trigger = f"CREATE TRIGGER g AFTER DELETE ON a {head}FOR EACH ROW BEGIN {body} END;\n/\n"
    assert _read(trigger) == ({"g": "a.id"} if taken else {})


@pytest.mark.parametrize("view, body, found", [
    (VIEW, "SELECT num INTO v FROM v_a;", "v_a.num"), (VIEW, "SELECT n INTO v FROM v_a;", None),
    (VIEW + "CREATE VIEW v_b AS SELECT num + 1 more FROM v_a;\n/\n", "SELECT more INTO v FROM v_b;", "v_b.more"),
    ("CREATE VIEW v_a (k, num) AS SELECT n, id FROM a;\n/\n", "SELECT num INTO v FROM v_a;", "v_a.num"),
    ("CREATE VIEW v_a AS SELECT * FROM a;\n/\n", "SELECT id INTO v FROM v_a;", "v_a.id"),
    ("CREATE VIEW v_a AS SELECT n FROM plain UNION SELECT id FROM a;\n/\n", "SELECT n INTO v FROM v_a;", "v_a.n"),
    ("CREATE VIEW v_a AS SELECT q.num k FROM (SELECT id num FROM a) q;\n/\n", "SELECT k INTO v FROM v_a;", "v_a.k"),
    ("CREATE VIEW v_a AS WITH q AS (SELECT id num FROM a) SELECT num k FROM q;\n/\n", "SELECT k INTO v FROM v_a;", "v_a.k"),
    ("CREATE VIEW v_a AS SELECT y.id FROM (SELECT 1 q FROM plain) x, a y;\n/\n", "SELECT id INTO v FROM v_a;", "v_a.id"),
])
def test_through_a_view(view, body, found):
    """The view stores nothing and gets no sign-off; the code that takes the number from it does."""
    assert _read(view, PROC % body) == ({"p": found} if found else {})


def test_through_a_cursor_of_its_own_or_of_a_package():
    own = "CREATE PROCEDURE p IS\n CURSOR c IS SELECT id FROM a;\nBEGIN\n" \
        " FOR r IN c LOOP INSERT INTO b (id) VALUES (r.id); END LOOP;\nEND;\n/\n"
    assert _read(own) == {"p": "a.id"}
    package = ("CREATE PACKAGE k IS CURSOR c IS SELECT id FROM a; PROCEDURE m; PROCEDURE o; END;\n/\nCREATE PACKAGE BODY k IS\n"
               " PROCEDURE m IS BEGIN FOR r IN c LOOP INSERT INTO b (id) VALUES (r.id); END LOOP; END;\n"
               " PROCEDURE o IS BEGIN UPDATE b SET n = 1; END;\nEND;\n/\n")
    outside = PROC % "FOR r IN k.c LOOP INSERT INTO b (id) VALUES (r.id); END LOOP;"
    assert _read(package, outside) == {"k.m": "a.id", "p": "a.id"}


def test_the_object_and_what_depends_on_it_need_a_sign_off_and_nothing_else_does():
    code = {"1.sql": TABLES + WRITER, "2.sql": PROC % "SELECT id INTO v FROM a; INSERT INTO b (id) VALUES (v);",
            "3.sql": "CREATE PROCEDURE calls IS BEGIN p(1); END;\n/\nCREATE PROCEDURE other IS BEGIN UPDATE a SET n = 1; END;\n/\n"}
    result = run(code, stages=FakeStages())
    after = {i.split(".", 1)[1]: s for i, s in statuses(result).items()}
    assert after == {"p": "passed_needs_review", "calls": "passed_needs_review", "other": "passed", "w": "passed", "a": "passed",
                     "b": "passed", "plain": "passed", "s": "passed"}
    said = {o.object_id.split(".", 1)[1]: o.reason for o in result.objects}
    assert said["p"].startswith(SIGN_OFF) and "back from a table (a.id)" in said["p"]
    assert said["calls"].startswith(SIGN_OFF) and "procedure:legacy.p (a.id)" in said["calls"]
    failed = statuses(run(code, stages=FakeStages(fail={"procedure:legacy.p"})))       # a sign-off is never a way through
    assert failed["procedure:legacy.p"] == "needs_human" and failed["procedure:legacy.calls"] == "not_converted"


RENAMED = "CREATE TRIGGER g BEFORE INSERT OR UPDATE ON a REFERENCING NEW AS x FOR EACH ROW BEGIN %s END;\n/\n"


@pytest.mark.parametrize("trigger", ["%s.n := s.NEXTVAL;", "SELECT s.NEXTVAL INTO %s.n FROM dual;"])
@pytest.mark.parametrize("new", [":x", ':"X"', ": x "])
@pytest.mark.parametrize("statement", ["INSERT INTO a (id) VALUES (x)", "UPDATE a SET id = x"])
def test_a_number_from_a_trigger_that_renames_new_never_reaches_gemini(trigger, new, statement):
    """Limit 2. The rules refuse both parts, but with Gemini on an object with a MERGE goes there. What it returned could pass:
    the number that RETURNING passes on was not seen, because the trigger says :x and not :NEW."""
    body = f"{statement} RETURNING n INTO v; MERGE INTO b USING plain q ON (b.id = q.id) WHEN NOT MATCHED THEN INSERT (id) VALUES (v);"
    with schema_map_in_use({"legacy": "public"}):
        found = analyse([SourceFile.of("a.sql", TABLES + RENAMED % (trigger % new) + PROC % body)])
        objects = {o.object_id: o for o in found.objects}
        gemini = FakeGenerate(answer(postgresql="CREATE PROCEDURE p(x numeric) LANGUAGE plpgsql AS $$ BEGIN END; $$;"))
        converter = OracleToPostgresConverter(FakeDeployer(), list(objects.values()), llm=GeminiFallback(gemini))
        result = converter.convert(objects["procedure:legacy.p"])
    assert gemini.calls == [] and result.failure_code == "review_required"
    assert "RETURNING n INTO, a number from a sequence" in result.compile_error
    assert found.routes["procedure:legacy.p"].value == "review"
