"""OC-35: a trigger the upload leaves disabled is never created switched on."""

from __future__ import annotations

import pytest

from app.contracts import Route
from app.migration.converter import OracleToPostgresConverter
from app.orchestration.pipeline import analyse
from app.orchestration.run_result import routes_for
from app.contracts.pipeline import SourceFile
from app.parsers.oracle_parser import parse_sources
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
    ([trigger() + "ALTER TRIGGER hr.emp_trg DISABLE;"], False),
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


def test_only_the_named_trigger_or_table_is_affected():
    two = trigger() + trigger("dept_trg", "dept", column="dname") + trigger("emp_two")
    assert stopped(two + OFF) == {"emp_trg"}
    assert stopped(two + ALL_OFF) == {"emp_trg", "emp_two"}
    assert stopped(trigger() + ALL_OFF + trigger("emp_two")) == {"emp_trg"}       # created after it


def test_an_alter_after_a_missing_slash_is_seen():
    """The statement is part of the text of the unit before it."""
    other = "CREATE OR REPLACE FUNCTION one RETURN NUMBER IS\nBEGIN\n  RETURN 1;\nEND one;\n" + OFF
    objects = parse_sources({"1.sql": TABLES, "2.sql": trigger(), "3.sql": other})
    assert "disabled" in routing_reasons(objects)["trigger:legacy.emp_trg"]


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
