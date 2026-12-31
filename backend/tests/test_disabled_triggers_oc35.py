"""OC-35: a trigger the upload leaves disabled is never created switched on."""

from __future__ import annotations

import random

import pytest

from app.contracts import MigrationInputError, Route
from app.migration.converter import OracleToPostgresConverter
from app.orchestration.pipeline import analyse
from app.orchestration.run_result import routes_for
from app.contracts.pipeline import SourceFile
from app.contracts.readiness import Severity
from app.parsers.oracle_parser import parse_sources
from app.parsers.trigger_state import trigger_states
from app.reporting.run_report import readiness_html
from app.validation.triage import routing_reasons

TABLES = """CREATE TABLE emp (emp_id NUMBER(6) PRIMARY KEY, ename VARCHAR2(40));
CREATE TABLE dept (dept_id NUMBER(6) PRIMARY KEY, dname VARCHAR2(40));
"""


def trigger(name="emp_trg", table="emp", option="", column="ename", end="\n/\n"):
    return (f"CREATE OR REPLACE TRIGGER {name}\nBEFORE INSERT ON {table}\nFOR EACH ROW\n{option}\nBEGIN\n"
            f"  :NEW.{column} := LOWER(:NEW.{column});\nEND;{end}")


def stopped(*files: str) -> set[str]:
    """The triggers stopped because they are disabled, whatever the order of the files."""
    results = []
    for order in (files, files[::-1]):
        objects = parse_sources({"00.sql": TABLES, **{f"{i}.sql": text for i, text in enumerate(order, 1)}})
        routes, reasons = routes_for(objects), routing_reasons(objects)
        found = {o.name for o in objects if "disabled" in reasons.get(o.object_id, "")}
        assert all(routes[o.object_id] is Route.REVIEW for o in objects if o.name in found)
        assert all(routes[o.object_id] is Route.RULES for o in objects if o.type.value == "trigger"
                   and o.name not in found)
        results.append(found)
    assert results[0] == results[1]
    return results[0]


OFF = "ALTER TRIGGER emp_trg DISABLE;\n"
ON = "ALTER TRIGGER emp_trg ENABLE;\n"
ALL_OFF = "ALTER TABLE emp DISABLE ALL TRIGGERS;\n"
ALL_ON = "ALTER TABLE emp ENABLE ALL TRIGGERS;\n"


@pytest.mark.parametrize("files, off", [
    ([trigger()], False),
    ([trigger() + OFF], True),
    ([trigger() + ALL_OFF], True),
    ([trigger(option="DISABLE")], True),
    ([trigger(option="ENABLE")], False),
    ([trigger(option="DISABLE\nWHEN (NEW.emp_id > 0)")], True),
    # the last statement of a file wins
    ([trigger() + OFF + ON], False),
    ([trigger() + ON + OFF], True),
    ([trigger() + ALL_OFF + ALL_ON], False),
    ([trigger() + ALL_OFF + ON], False),
    ([trigger() + OFF + ALL_ON], False),
    ([trigger(option="DISABLE") + ON], False),
    ([OFF + trigger()], False),                       # CREATE OR REPLACE enables it again
    ([ALL_OFF + trigger()], False),
    # nothing says which file runs first
    ([trigger(), OFF], True),
    ([trigger(), ALL_OFF], True),
    ([trigger(), ALL_OFF + "INSERT INTO emp (emp_id) VALUES (1);\n" + ALL_ON], False),
    ([trigger(), OFF, ON], True),
    ([trigger(option="DISABLE"), ON], True),
    # names
    ([trigger() + "ALTER TRIGGER legacy.emp_trg DISABLE;"], True),
    ([trigger() + 'alter trigger "LEGACY" . "EMP_TRG" disable;'], True),
    ([trigger("legacy.emp_trg", "legacy.emp") + OFF], True),
    ([trigger('"EMP_TRG"') + OFF], True),
    ([trigger() + "ALTER TRIGGER hr.emp_trg DISABLE;"], True),       # maybe HR's own: a person looks
    ([trigger() + "ALTER TABLE hr.emp DISABLE ALL TRIGGERS;"], True),
    ([trigger("legacy.emp_trg", "legacy.emp") + "ALTER TRIGGER hr.emp_trg DISABLE;"], False),
    ([trigger() + OFF + "ALTER TRIGGER hr.emp_trg ENABLE;"], True),
    ([trigger() + "ALTER TRIGGER other_trg DISABLE;"], False),
    ([trigger() + 'ALTER TABLE LEGACY."EMP" DISABLE ALL TRIGGERS;'], True),
    ([trigger() + "ALTER TABLE dept DISABLE ALL TRIGGERS;"], False),
    ([trigger() + 'ALTER TRIGGER "emp_trg" DISABLE;'], True),        # not EMP_TRG for Oracle: a person looks
    ([trigger() + OFF + 'ALTER TRIGGER "emp_trg" ENABLE;'], True),
    ([trigger() + "ALTER TRIGGER emp_trg RENAME TO t2;\nALTER TRIGGER t2 DISABLE;"], True),
    # how it is written
    ([trigger() + "ALTER TRIGGER emp_trg\n  DISABLE\n/\n"], True),
    ([trigger() + "ALTER/* a */TRIGGER emp_trg/* b */DISABLE; -- off"], True),
    ([trigger() + "-- ALTER TRIGGER emp_trg DISABLE;\n/* ALTER TRIGGER emp_trg DISABLE; */"], False),
    ([trigger() + "ALTER TRIGGER emp_trg COMPILE;"], False),
    ([trigger() + "BEGIN\n  EXECUTE IMMEDIATE 'ALTER TRIGGER emp_trg DISABLE';\nEND;\n/\n"], True),
    ([trigger() + "BEGIN\n  EXECUTE IMMEDIATE 'ALTER TABLE ' || t || ' DISABLE ALL TRIGGERS';\nEND;\n/\n"], True),
])
def test_the_last_state_decides(files, off):
    assert stopped(*files) == ({"emp_trg"} if off else set())


@pytest.mark.parametrize("script, off", [
    (OFF + "REM ALTER TRIGGER emp_trg ENABLE;\n", True),
    (OFF + "  remark ALTER TRIGGER emp_trg ENABLE;\n", True),
    (OFF + "PROMPT ALTER TRIGGER emp_trg ENABLE;\n", True),
    (OFF + "pro\nPROMPT enabling\nALTER TABLE dept ENABLE ALL TRIGGERS;\n", True),
    ("REM ALTER TRIGGER emp_trg DISABLE;\n", False),
    ("PROMPT ALTER TABLE emp DISABLE ALL TRIGGERS;\n", False),
    ("REM it's a note\n" + OFF + "PROMPT don't\n", True),
    ("PROMPT /* not a comment\n" + OFF, True),
    (OFF + "PROMPT -----\n" + ON, True),                   # a trailing hyphen: the next line is text too
    (OFF + "PROMPT done\n" + ON, False),
    ("REM ALTER TRIGGER emp_trg DISABLE;\n" + OFF + "SET DEFINE OFF\n" + ON, False),
    (OFF + "EXIT\n" + ON, True),
    (OFF + "CONNECT hr\n" + ON, True),
    (OFF + "ALTER SESSION SET CURRENT_SCHEMA = hr;\n" + ON, True),
    ("ALTER TRIGGER &trg DISABLE;\n", True),
    ("ALTER TABLE &1 DISABLE ALL TRIGGERS;\n", True),
    ("ALTER TABLE &1 DISABLE CONSTRAINT emp_fk;\n", False),
    ("ALTER TABLE emp RENAME TO staff;\nALTER TABLE staff DISABLE ALL TRIGGERS;\n", True),
    ("RENAME emp TO staff;\nALTER TABLE staff DISABLE ALL TRIGGERS;\n", True),
])
def test_script_lines(script, off):
    assert stopped(trigger() + script) == ({"emp_trg"} if off else set())


def block(body: str, declared: str = "") -> str:
    return f"{declared}BEGIN\n{body}\nEND;\n/\n"


RUN = "EXECUTE IMMEDIATE "
LOAD = "INSERT INTO emp (emp_id) VALUES (1);\n"


@pytest.mark.parametrize("script, off", [
    # text in pieces
    (block(f"a := 'DISABLE';\n{RUN}'ALTER TRIGGER emp_trg ' || a;", "DECLARE a VARCHAR2(9);\n"), True),
    (block(f"{RUN}'ALTER TRIGGER emp_trg ' || a;", "DECLARE a VARCHAR2(9) := 'DISABLE';\n"), True),
    (block(f"{RUN}'ALTER TRIGGER emp_trg ' || a;", "DECLARE a CONSTANT VARCHAR2(9) := 'COMPILE';\n"), False),
    (block(f"{RUN}'ALTER TABLE emp DISABLE ' || 'ALL TRIGGERS';"), True),
    (block(f"{RUN}'ALTER TABLE dept DISABLE ' || 'ALL TRIGGERS';"), False),
    (block(f"{RUN}'ALTER TRI' || 'GGER emp_trg DIS' || 'ABLE';"), True),
    (block(f"{RUN}'ALTER TRIGGER emp_trg ' || CASE WHEN x = 1 THEN 'ENABLE' ELSE 'DISABLE' END;"), True),
    (block(f"FOR r IN (SELECT trigger_name n FROM user_triggers) LOOP\n{RUN}'ALTER TRIGGER ' || r.n || ' DISABLE';\n"
           "END LOOP;"), True),
    (block(f"FOR r IN (SELECT trigger_name n FROM user_triggers) LOOP\ns := 'ALTER TRIGGER ' || r.n || ' ' || m;\n"
           f"{RUN}s;\nEND LOOP;", "DECLARE s VARCHAR2(99); m VARCHAR2(9) := 'DISABLE';\n"), True),
    (block(f"FOR r IN (SELECT table_name n FROM user_tables) LOOP\n{RUN}'ALTER TABLE \"' || r.n || '\" DISABLE ALL "
           "TRIGGERS';\nEND LOOP;"), True),
    (block(f"{RUN}v_sql;", "DECLARE v_sql VARCHAR2(99);\n"), True),
    (block(f"SELECT txt INTO a FROM cfg;\n{RUN}'ALTER TRIGGER emp_trg ' || a;",
           "DECLARE a VARCHAR2(9) := 'COMPILE';\n"), True),
    (block(f"set_it(a);\n{RUN}'ALTER TRIGGER emp_trg ' || a;", "DECLARE a VARCHAR2(9) := 'COMPILE';\n"), True),
    (block(f"{RUN}REPLACE('ALTER TRIGGER emp_trg XABLE', 'X', 'DIS');"), True),
    (block(f"{RUN}q'[ALTER TRIGGER emp_trg DISABLE]';"), True),
    (block("DBMS_UTILITY.EXEC_DDL_STATEMENT('ALTER TRIGGER emp_trg ' || 'DISABLE');"), True),
    (block("DBMS_SQL.PARSE(c, 'ALTER TRIGGER emp_trg ' || 'DISABLE', DBMS_SQL.NATIVE);"), True),
    ("EXEC DBMS_UTILITY.EXEC_DDL_STATEMENT('ALTER TRIGGER emp_trg DISABLE');\n", True),
    (block(f"{RUN}'BEGIN EXECUTE IMMEDIATE ''ALTER TRIGGER emp_trg DISABLE''; END;';"), True),
    (block("run_ddl('ALTER TRIGGER emp_trg DISABLE');"), True),
    ("SELECT 'ALTER TRIGGER ' || trigger_name || ' DISABLE;' FROM user_triggers;\n", True),
    ("INSERT INTO ddl_queue VALUES ('ALTER TRIGGER emp_trg DISABLE');\n", True),
    ("CALL DBMS_UTILITY.EXEC_DDL_STATEMENT('ALTER TRIGGER emp_trg DISABLE');\n", True),
    (block(f"run('ALTER TRIGGER emp_trg DISABLE');\n{LOAD}", f"DECLARE\nPROCEDURE run(s VARCHAR2) IS BEGIN {RUN}s; END;\n"),
     True),
    (block("NULL;", f"DECLARE\nPROCEDURE on_again IS BEGIN {RUN}'ALTER TRIGGER emp_trg ENABLE'; END;\n"), False),
    (OFF + block("NULL;", f"DECLARE\nPROCEDURE on_again IS BEGIN {RUN}'ALTER TRIGGER emp_trg ENABLE'; END;\n"), True),
    # text that is about something else
    (block(f"{RUN}'DROP TABLE ' || t;"), False),
    (block(f"{RUN}'ALTER TABLE ' || t || ' DISABLE CONSTRAINT ' || c;"), False),
    (block(f"{RUN}'ALTER TABLE ' || t || ' ADD (x NUMBER)';"), False),
    (block(f"{RUN}'ALTER TRIGGER ' || t || ' ENABLE';"), False),
    (block(f"{RUN}'ALTER INDEX ' || t || ' REBUILD';"), False),
    # off, load, on
    (block(f"{RUN}'ALTER TRIGGER emp_trg DISABLE';\n{LOAD}{RUN}'ALTER TRIGGER emp_trg ENABLE';"), False),
    (block(f"{RUN}'ALTER TABLE emp DISABLE ALL TRIGGERS';\nFOR i IN 1..3 LOOP\n{LOAD}END LOOP;\n"
           f"{RUN}'ALTER TABLE emp ENABLE ALL TRIGGERS';"), False),
    (block(f"{RUN}'ALTER TRIGGER emp_trg ENABLE';\n{LOAD}{RUN}'ALTER TRIGGER emp_trg DISABLE';"), True),
    (block(f"{RUN}'ALTER TRIGGER emp_trg DISABLE';\nIF x = 1 THEN\n{RUN}'ALTER TRIGGER emp_trg ENABLE';\nEND IF;"), True),
    (block(f"{RUN}'ALTER TRIGGER emp_trg DISABLE';\n{LOAD}{RUN}'ALTER TRIGGER emp_trg ENABLE';\n"
           "EXCEPTION WHEN OTHERS THEN NULL;"), True),
    (block(f"{RUN}'ALTER TRIGGER emp_trg DISABLE';\nIF x = 1 THEN RETURN; END IF;\n"
           f"{RUN}'ALTER TRIGGER emp_trg ENABLE';"), True),
    (block(f"{RUN}'ALTER TRIGGER emp_trg DISABLE';\n{RUN}'ALTER TRIGGER ' || t || ' ENABLE';"), True),
    (block(f"{RUN}'ALTER TRIGGER emp_trg DISABLE';") + ON, False),
])
def test_statements_run_as_text(script, off):
    assert stopped(trigger() + script) == ({"emp_trg"} if off else set())


def loop(verb: str, query: str = "SELECT trigger_name FROM user_triggers", record: str = "r") -> str:
    return (f"FOR {record} IN ({query}) LOOP\n{RUN}'ALTER TRIGGER \"' || {record}.trigger_name || '\" {verb}';\n"
            "END LOOP;\n")


ON_TEXT = f"{RUN}'ALTER TRIGGER emp_trg ENABLE';"
WHERE = "SELECT trigger_name FROM user_triggers WHERE "
S = "DECLARE s VARCHAR2(99);\n"


@pytest.mark.parametrize("script, off", [
    # substitution variables
    ("DEFINE act = DISABLE\n" + block(f"{RUN}'ALTER TRIGGER emp_trg &act';"), True),
    (block(f"{RUN}'ALTER TRIGGER emp_trg &&act.';"), True),
    (block(f"s := 'ALTER TRIGGER emp_trg &act';\n{RUN}s;", S), True),
    (block(f"{RUN}'&stmt';"), True),
    (block(f"{RUN}&stmt;"), True),
    (block("&stmt;"), True),
    ("EXEC DBMS_UTILITY.EXEC_DDL_STATEMENT('ALTER TRIGGER emp_trg &1')\n", True),
    ("ALTER TRIGGER emp_trg &act;\n", True),
    ("&stmt;\n", True),
    ("SET DEFINE ^\n" + block(f"{RUN}'ALTER TRIGGER emp_trg ^act';"), True),
    ("SET ECHO ON DEFINE OFF\nSET DEFINE ON\n" + block(f"{RUN}'ALTER TRIGGER emp_trg &act';"), True),
    ("INSERT INTO emp (emp_id, ename) VALUES (1, 'R&D');\n", False),
    (block("INSERT INTO emp (emp_id, ename) VALUES (1, 'A&B');"), False),
    (block(f"{RUN}'INSERT INTO emp (ename) VALUES (''A&B'')';"), False),
    (block(f"{RUN}'A&B';"), True),
    ("SET DEFINE OFF\n" + block(f"{RUN}'A&B';"), False),
    # an error before ENABLE leaves the trigger off
    (OFF + block(LOAD + ON_TEXT), True),
    (OFF + block(ON_TEXT), False),
    (OFF + block(f"NULL;\n{RUN}'ALTER TABLE dept ENABLE ALL TRIGGERS';\n{ON_TEXT}"), True),   # no trigger there
    (OFF + block(f"{RUN}'ALTER TABLE emp ENABLE ALL TRIGGERS';\n{ON_TEXT}"), False),
    (OFF + block(ON_TEXT, "DECLARE n NUMBER(1) := 10;\n"), True),
    # one variable, read where it is used
    (block(f"s := 'ALTER TRIGGER emp_trg DISABLE';\n{RUN}s;\n{LOAD}s := 'ALTER TRIGGER emp_trg ENABLE';\n{RUN}s;", S),
     False),
    (block(f"s := 'ALTER TRIGGER emp_trg ENABLE';\n{RUN}s;\ns := 'ALTER TRIGGER emp_trg DISABLE';\n{RUN}s;", S), True),
    (block(f"s := 'DROP TABLE a';\n{RUN}s;\ns := 'DROP TABLE b';\n{RUN}s;", S), False),
    (block(f"s := 'ALTER TRIGGER emp_trg DISABLE';\nIF x = 1 THEN s := 'ALTER TRIGGER emp_trg ENABLE'; END IF;\n{RUN}s;",
           S), True),
    (block("s := 'ALTER TRIGGER emp_trg DISABLE';\nDECLARE s VARCHAR2(99) := 'ALTER TRIGGER emp_trg ENABLE';\n"
           f"BEGIN NULL; END;\n{RUN}s;", S), True),
    # a loop that disables, and the same loop that enables
    (block(loop("DISABLE") + LOAD + loop("ENABLE")), False),
    (block(loop("DISABLE")) + LOAD + block(loop("ENABLE", record="t")), False),
    (block(loop("DISABLE")), True),
    (block(loop("ENABLE") + loop("DISABLE")), True),
    (block(loop("DISABLE")) + block(LOAD + loop("ENABLE")), True),
    (OFF + block(loop("DISABLE") + loop("ENABLE")), True),                     # the loop may leave it out
    (block(loop("DISABLE") + loop("ENABLE", WHERE + "table_name = 'DEPT'")), True),
    (block(loop("DISABLE", WHERE + "status = 'ENABLED'") + loop("ENABLE", WHERE + "status = 'ENABLED'")), True),
    (block(loop("DISABLE") + f"IF x = 1 THEN\n{loop('ENABLE')}END IF;"), True),
    # the second loop runs in another schema
    (block(loop("DISABLE")) + "CONNECT other/x\n" + block(loop("ENABLE")), True),
    (block(loop("DISABLE")) + "ALTER SESSION SET CURRENT_SCHEMA = other;\n" + block(loop("ENABLE")), True),
    (block(loop("DISABLE") + f"{RUN}'ALTER SESSION SET CURRENT_SCHEMA = other';\n" + loop("ENABLE")), True),
    (OFF + block(f"{RUN}'ALTER SESSION SET CURRENT_SCHEMA = other';") + ON, True),
    (block(f"FOR t IN (SELECT st FROM todo) LOOP\n{RUN}t.st;\nEND LOOP;"), True),
])
def test_substitution_errors_and_reused_variables(script, off):
    assert stopped(trigger() + script) == ({"emp_trg"} if off else set())


def test_a_query_that_calls_a_function_that_disables_counts():
    function = ("CREATE OR REPLACE FUNCTION off_f(t IN VARCHAR2) RETURN NUMBER IS\n  PRAGMA AUTONOMOUS_TRANSACTION;\n"
                f"BEGIN\n  {RUN}'ALTER TABLE ' || t || ' DISABLE ALL TRIGGERS';\n  RETURN 1;\nEND off_f;\n/\n")
    for script in ("SELECT off_f('emp') FROM dual;\n", "INSERT INTO dept (dept_id) VALUES (off_f('emp'));\n",
                   "CALL off_f('emp') INTO :x;\n", "UPDATE dept SET dept_id = legacy.off_f('emp');\n"):
        assert stopped(trigger() + function + script) == {"emp_trg"}, script
    view = "CREATE OR REPLACE VIEW vv AS SELECT off_f('emp') AS x FROM dual;\n"
    outer = "CREATE VIEW v2 AS SELECT x FROM vv;\n"
    assert stopped(trigger() + function + view + outer) == set()
    assert stopped(trigger() + function + view + outer + "SELECT x FROM vv;\n") == {"emp_trg"}
    assert stopped(trigger() + function + view + outer + "SELECT x FROM v2;\n") == {"emp_trg"}
    assert stopped(trigger() + function + "GRANT EXECUTE ON off_f TO hr;\nSELECT dept_id FROM dept;\n") == set()


def test_text_in_random_pieces_is_never_missed():
    """ALTER ... DISABLE cut at random places into literals, constants, variables, CASE and calls."""
    for seed in range(1500):
        rng = random.Random(seed)
        sql = rng.choice(["ALTER TRIGGER emp_trg DISABLE", 'alter  trigger "EMP_TRG" disable',
                          "ALTER TABLE emp DISABLE ALL TRIGGERS", "ALTER TABLE LEGACY.EMP disable all triggers"])
        cuts = sorted(rng.randint(0, len(sql)) for _ in range(rng.randint(0, 4)))
        declared, before, pieces = [], [], []
        for i, (a, b) in enumerate(zip([0, *cuts], [*cuts, len(sql)], strict=True)):
            text = f"'{sql[a:b]}'"
            how = rng.choice(("literal", "literal", "constant", "variable", "reset", "case", "query", "call", "field"))
            if how in ("constant", "variable", "reset"):
                declared.append(f"v{i} VARCHAR2(99)" + {"constant": f" := {text};", "variable": ";",
                                                        "reset": " := 'x';"}[how])
                before += [f"v{i} := {text};"] * (how != "constant")
            elif how == "query":
                declared.append(f"v{i} VARCHAR2(99);")
                before.append(f"SELECT {text} INTO v{i} FROM dual;")
            pieces.append({"literal": text, "case": f"CASE WHEN x = 1 THEN {text} ELSE 'x' END", "call": f"UPPER({text})",
                           "field": f"r.c{i}"}.get(how, f"v{i}"))
        value = " || ".join(pieces)
        run = rng.choice([f"EXECUTE IMMEDIATE {value};", f"s := {value};\nEXECUTE IMMEDIATE s;",
                          f"DBMS_UTILITY.EXEC_DDL_STATEMENT({value});", f"DBMS_SQL.PARSE(c, {value}, 1);"])
        script = block("\n".join([*before, run]), "DECLARE\ns VARCHAR2(99);\n" + "\n".join(declared) + "\n")
        state = trigger_states({"1.sql": trigger() + script}, ["trigger:legacy.emp_trg"])
        assert state == {"trigger:legacy.emp_trg": False}, f"seed {seed}:\n{script}"


def test_a_stored_routine_that_disables_counts_when_the_script_calls_it():
    routine = ("CREATE OR REPLACE PROCEDURE all_off(t IN VARCHAR2) IS\nBEGIN\n"
               f"  {RUN}'ALTER TABLE ' || t || ' DISABLE ALL TRIGGERS';\nEND all_off;\n/\n")
    outer = "CREATE OR REPLACE PROCEDURE prepare IS\nBEGIN\n  all_off('emp');\nEND prepare;\n/\n"
    assert stopped(trigger() + routine + outer) == set()
    for call in ("EXEC all_off('emp')\n", "BEGIN\n  prepare;\nEND;\n/\n", "CALL all_off('emp');\n"):
        assert stopped(trigger() + routine + outer + call) == {"emp_trg"}, call


def test_a_line_before_the_trigger_does_not_hide_the_option():
    source = "PROMPT creating\n" + trigger(option="DISABLE")
    objects = parse_sources({"1.sql": TABLES, "2.sql": source})
    assert "disabled" in routing_reasons(objects)["trigger:legacy.emp_trg"]


def test_only_the_named_trigger_or_table_is_affected():
    two = trigger() + trigger("dept_trg", "dept", column="dname") + trigger("emp_two")
    assert stopped(two + OFF) == {"emp_trg"}
    assert stopped(two + ALL_OFF) == {"emp_trg", "emp_two"}
    assert stopped(trigger() + ALL_OFF + trigger("emp_two")) == {"emp_trg"}       # created after it


def test_an_alter_after_a_missing_slash_is_seen():
    """The statement is part of the text of the unit before it."""
    other = "CREATE OR REPLACE FUNCTION one RETURN NUMBER IS\nBEGIN\n  RETURN 1;\nEND one;\n" + OFF
    with pytest.raises(MigrationInputError, match='without a "/"'):
        parse_sources({"1.sql": TABLES, "2.sql": trigger(), "3.sql": other})


def test_a_table_or_column_called_disable_is_not_the_option():
    table = "CREATE TABLE disable (id NUMBER(3) PRIMARY KEY, disable NUMBER(1));\n"
    code = ("CREATE OR REPLACE TRIGGER d_trg BEFORE INSERT ON disable\nBEGIN\n  NULL;\nEND;\n/\n")
    objects = parse_sources({"1.sql": table, "2.sql": code})
    assert "disabled" not in routing_reasons(objects).get("trigger:legacy.d_trg", "")


def test_the_reader_gets_a_finding_and_nothing_is_deployed():
    found = analyse([SourceFile.of("1.sql", TABLES), SourceFile.of("2.sql", trigger() + ALL_OFF)])
    finding = next(f for f in found.readiness.findings if f.detail.startswith("DISABLED_TRIGGER"))
    assert finding.object_id == "trigger:legacy.emp_trg" and "ALTER TABLE ... DISABLE ALL TRIGGERS" in finding.detail

    class NoDeploy:
        def deploy(self, *a, **k):
            raise AssertionError("must not be deployed")

    obj = next(o for o in found.objects if o.name == "emp_trg")
    result = OracleToPostgresConverter(objects=found.objects, deployer=NoDeploy()).convert(obj)
    assert result.failure_code == "review_required" and result.needs_review and not result.compiled_ok


def test_a_trigger_the_rules_cannot_convert_is_not_sent_to_gemini():
    body = trigger(option="DISABLE").replace("BEGIN\n", "BEGIN\n  DBMS_OUTPUT.PUT_LINE('x');\n")
    assert stopped(body) == {"emp_trg"}


def test_nothing_else_about_the_trigger_changes():
    plain = parse_sources({"1.sql": TABLES, "2.sql": trigger()})
    off = parse_sources({"1.sql": TABLES, "2.sql": trigger() + OFF})
    a, b = (next(o for o in objects if o.name == "emp_trg") for objects in (plain, off))
    assert b.source_code.startswith(a.source_code)
    assert a.model_dump(exclude={"source_code"}) == b.model_dump(exclude={"source_code"})


def reenabled(*files: str) -> list[str]:
    """What the readiness report says about triggers the script switched off and on again."""
    found = analyse([SourceFile.of("0.sql", TABLES)] + [SourceFile.of(f"{i}.sql", t) for i, t in enumerate(files, 1)])
    return [f.object_id for f in found.readiness.findings if "assuming the script ran without errors" in f.detail]


NOTE = "this script disables and re-enables the trigger. It is created enabled, assuming the script ran without errors"


@pytest.mark.parametrize("files, said", [
    ([trigger() + OFF + LOAD + ON], True),
    ([trigger() + ALL_OFF + LOAD + ALL_ON], True),
    ([trigger(option="DISABLE") + ON], True),
    ([trigger(), OFF + LOAD + ON], True),
    ([trigger() + block(f"{RUN}'ALTER TRIGGER emp_trg DISABLE';\n{LOAD}{RUN}'ALTER TRIGGER emp_trg ENABLE';")], True),
    ([trigger() + block(f"FOR r IN (SELECT trigger_name n FROM user_triggers) LOOP\n{RUN}'ALTER TRIGGER ' || r.n || ' DISABLE';\n"
                        f"END LOOP;\n{LOAD}FOR r IN (SELECT trigger_name n FROM user_triggers) LOOP\n"
                        f"{RUN}'ALTER TRIGGER ' || r.n || ' ENABLE';\nEND LOOP;")], True),
    # nothing was switched off, or not since the trigger was created
    ([trigger()], False),
    ([trigger() + ON], False),
    ([OFF + trigger() + ON], False),
    ([trigger() + "ALTER TABLE dept DISABLE ALL TRIGGERS;\nALTER TABLE dept ENABLE ALL TRIGGERS;\n"], False),
    # it stays disabled: DISABLED_TRIGGER says so instead
    ([trigger() + OFF + ON + OFF], False),
    ([trigger() + OFF + ON, OFF], False),
])
def test_the_report_says_that_an_enable_is_assumed_to_have_run(files, said):
    assert reenabled(*files) == (["trigger:legacy.emp_trg"] if said else [])


def test_the_note_is_in_the_migration_report_and_stops_nothing():
    found = analyse([SourceFile.of("1.sql", TABLES), SourceFile.of("2.sql", trigger() + OFF + LOAD + ON)])
    assert NOTE in readiness_html(found.readiness)
    finding = next(f for f in found.readiness.findings if f.detail == NOTE)
    assert finding.severity is Severity.WARNING and not finding.blocks
    assert found.routes["trigger:legacy.emp_trg"] is Route.RULES
    assert "trigger:legacy.emp_trg" in found.readiness.can_proceed
