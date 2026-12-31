"""An unread statement never turns a blocker into ``passed_needs_review``: the sign-off is a ceiling, not a way through.

To add when #79 and #80 meet. Each upload is run with and without the statement, and only a plain pass may change.
"""

from __future__ import annotations

import pytest

from tests.test_pipeline_engine import statuses
from tests.test_unread_statement_sign_off import CNT, CODE, HUMAN, LONE, OTHER, REVIEW, TABLES, T, count, result_of

NOT_CONVERTED = "not_converted"
BLOCK = "BEGIN\n  p;\nEND;\n/\n"
UNREAD = {
    "column": "ALTER TABLE t DROP COLUMN note;\n", "block": BLOCK, "exec": "EXEC p\n", "script": "@missing.sql\n",
    "trigger": "ALTER TRIGGER trg DISABLE;\n", "all": "ALTER TABLE t DROP COLUMN note;\nEXEC p\n@missing.sql\n" + BLOCK,
}
ODD = "CREATE TABLE t (id NUMBER(4), body XMLTYPE);\nCREATE TABLE lone (id NUMBER(4) PRIMARY KEY);\n"
VIEW = "CREATE VIEW v_t AS SELECT id FROM t;\n/\n" + count("cnt_view", "v_t")
TRG = "CREATE OR REPLACE TRIGGER trg BEFORE INSERT ON t FOR EACH ROW BEGIN :NEW.id := 1; END;\n/\n"
V, CNT_V, TRIGGER = "view:legacy.v_t", "function:legacy.cnt_view", "trigger:legacy.trg"
KEEP = "CREATE OR REPLACE FUNCTION keep(p NUMBER) RETURN NUMBER IS v NUMBER;\nBEGIN\n  %s\n  RETURN v;\nEND;\n/\n" \
    "CREATE OR REPLACE FUNCTION uses_keep(p NUMBER) RETURN NUMBER IS\nBEGIN\n  RETURN keep(p);\nEND;\n/\n"
PASSES_ON = KEEP % "v := s.NEXTVAL; UPDATE t SET id = v;"
BUILT = KEEP % "DBMS_UTILITY.EXEC_DDL_STATEMENT('ALTER TABLE t ADD x NUMBER'); SELECT COUNT(*) INTO v FROM t;"
KEEPS, USES_KEEP = "function:legacy.keep", "function:legacy.uses_keep"
#: {what blocks: (tables, code, objects that fail, what must stay as it is)}
BLOCKERS = {
    "table without a rule": (ODD, CODE + VIEW + TRG, (), {T: HUMAN, CNT: NOT_CONVERTED, V: NOT_CONVERTED,
                                                         CNT_V: NOT_CONVERTED, TRIGGER: NOT_CONVERTED}),
    "failing routine": (TABLES, CODE, (CNT,), {CNT: HUMAN}),
    "failing view": (TABLES, CODE + VIEW, (V,), {V: HUMAN, CNT_V: NOT_CONVERTED}),
    "sequence number passed on": (TABLES + "CREATE SEQUENCE s;\n", CODE + PASSES_ON, (KEEPS,), {KEEPS: HUMAN, USES_KEEP: NOT_CONVERTED}),
    "SQL built when it runs": (TABLES, CODE + BUILT, (KEEPS,), {KEEPS: HUMAN, USES_KEEP: NOT_CONVERTED}),
}


@pytest.mark.parametrize("statement", UNREAD.values(), ids=UNREAD)
@pytest.mark.parametrize("ddl, code, fail, stay", BLOCKERS.values(), ids=BLOCKERS)
def test_a_blocker_stays_a_blocker(ddl, code, fail, stay, statement):
    before = statuses(result_of(ddl, code, fail=set(fail)))
    result = result_of(ddl + statement, code, fail=set(fail))
    after = statuses(result)
    assert {o: before[o] for o in stay} == stay
    assert {o: after[o] for o in stay} == stay
    for object_id, status in after.items():
        assert status == before[object_id] or (before[object_id], status) == ("passed", REVIEW), object_id
    for o in result.objects:
        if o.object_id in stay and stay[o.object_id] == NOT_CONVERTED:
            assert o.blocked_by
    assert {LONE, OTHER} <= set(after)
