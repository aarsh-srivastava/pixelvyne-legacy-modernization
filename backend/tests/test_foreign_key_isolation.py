"""Foreign keys to a table that cannot be migrated stop their own table, not the run (28 Dec audit).

FK-2  a table whose foreign key leads to an unmapped, missing or unsupported table needs a person and blocks
      only what uses it: every unrelated object is still converted and tested;
FK-3  a table the readiness report stops never ends ``passed``, and the run never crashes on it;
FK-7  the readiness report says so, for the table and for everything that uses it.

A supported table that is missing or different in the target still stops the run. PixelVyne creates no
foreign key in a run: it checks a target prepared beforehand, so that is what these tests check.
Oracle's answers are stood in (every table is empty). Database tests need PV_TEST_ADMIN_URL.
"""

from __future__ import annotations

import random
import uuid
from decimal import Decimal

import pytest

from app.contracts import MigrationOptions, ObjectStatus, RunStatus, SourceFile, TestCase
from app.schema.active import schema_map_in_use
from tests.test_pipeline_engine import FakeStages, run, statuses

psycopg = pytest.importorskip("psycopg")

MAP = {"legacy": "public", "hr": "hr_target"}          # finance is deliberately not in it
DEPT = "CREATE TABLE hr.dept (id NUMBER(4) PRIMARY KEY);\n"
FIN = "CREATE TABLE finance.dept (id NUMBER(4) PRIMARY KEY);\n"
LONE = "CREATE TABLE lone (id NUMBER(4) PRIMARY KEY);\n"
EMP, FIN_DEPT, HR_DEPT = "table:legacy.emp", "table:finance.dept", "table:hr.dept"
CNT_EMP, CNT_LONE = "function:legacy.cnt_emp", "function:legacy.cnt_lone"


def emp(reference: str) -> str:
    return f"CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4) REFERENCES {reference});\n"


def count(name: str, table: str) -> str:
    return (f"CREATE OR REPLACE FUNCTION {name} RETURN NUMBER AS v NUMBER; BEGIN\n"
            f"  SELECT COUNT(*) INTO v FROM {table}; RETURN v; END;\n/\n")


CODE = count("cnt_emp", "emp") + count("cnt_lone", "lone")


def files(ddl: str, code: str = CODE) -> dict[str, str]:
    return {"1.sql": ddl, "2.sql": code}


def offline(ddl: str, code: str = CODE):
    """The whole engine with a schema migrator that calls every table present: the worst case, because
    nothing but the engine's own rules can keep a table from passing."""
    with schema_map_in_use(MAP):
        return run(files(ddl, code), stages=FakeStages())


def details(result, object_id: str) -> str:
    return " | ".join(f.detail for f in result.readiness.findings_for(object_id))


# ================================================================== FK-2 and FK-3, without a database

@pytest.mark.parametrize("ddl, named", [
    (FIN + LONE + emp("finance.dept (id)"), "finance.dept"),
    (DEPT + LONE + emp("hr.ghost (id)"), "hr.ghost"),
    (LONE + emp("ghost (id)"), "legacy.ghost"),
    (LONE + emp("payroll.x (id)"), "payroll.x"),                                 # a schema nothing uploads
    ("CREATE TABLE hr.dept (id NUMBER(4) PRIMARY KEY, body XMLTYPE);\n" + LONE + emp("hr.dept (id)"),
     "hr.dept"),                                                                  # no rule for its column type
    (LONE + "CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4), FOREIGN KEY (d) REFERENCES hr.ghost (id));\n",
     "hr.ghost"),                                                                 # the unnamed form: it crashed
], ids=["unmapped", "missing-mapped-schema", "missing-same-schema", "external", "unsupported-type", "unnamed"])
def test_only_what_uses_the_table_is_stopped(ddl, named):
    result = offline(ddl)
    assert result.status is RunStatus.COMPLETED and result.problems == []
    outcome = result.outcome(EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and named in outcome.reason
    assert "seed_target" not in outcome.reason
    blocked = result.outcome(CNT_EMP)
    assert blocked.status is ObjectStatus.NOT_CONVERTED and blocked.blocked_by
    assert statuses(result)["table:legacy.lone"] == "passed" and statuses(result)[CNT_LONE] == "passed"
    assert EMP in {t.object_id for t in result.tickets}


def test_the_referenced_table_keeps_its_own_result():
    """hr.dept can be migrated; only the table with the bad key cannot."""
    ddl = DEPT + FIN + LONE + ("CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4) REFERENCES hr.dept (id), "
                               "x NUMBER(4) REFERENCES finance.dept (id));\n")
    result = offline(ddl, CODE + count("cnt_dept", "hr.dept"))
    got = statuses(result)
    assert got[HR_DEPT] == "passed" and got["function:legacy.cnt_dept"] == "passed"
    assert got[EMP] == "needs_human" and got[FIN_DEPT] == "needs_human"


def test_every_bad_key_of_a_table_is_named():
    ddl = FIN + LONE + ("CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4) REFERENCES finance.dept (id), "
                        "g NUMBER(4) REFERENCES hr.ghost (id));\n")
    reason = offline(ddl).outcome(EMP).reason
    assert "finance.dept" in reason and "hr.ghost" in reason


def test_a_chain_of_foreign_keys_stops_every_table_on_it():
    ddl = FIN + LONE + emp("finance.dept (id)") + "CREATE TABLE sub (id NUMBER(4) PRIMARY KEY REFERENCES emp (id));\n"
    result = offline(ddl, CODE + count("cnt_sub", "sub"))
    sub = result.outcome("table:legacy.sub")
    assert sub.status is ObjectStatus.NEEDS_HUMAN and "legacy.emp" in sub.reason
    assert result.outcome("function:legacy.cnt_sub").blocked_by == [FIN_DEPT]
    assert statuses(result)[CNT_LONE] == "passed"


def test_two_bad_keys_on_one_path_name_root_causes_only():
    """sub has its own missing table and reaches another through emp: its users are blocked by the first
    cause, never by a table that is itself blocked (the run's contract refuses that)."""
    ddl = LONE + emp("hr.ghost (id)") + ("CREATE TABLE sub (id NUMBER(4) PRIMARY KEY REFERENCES emp (id), "
                                         "g NUMBER(4) REFERENCES hr.ghost2 (id));\n")
    result = offline(ddl, CODE + count("cnt_sub", "sub"))
    assert result.status is RunStatus.COMPLETED
    assert result.outcome("function:legacy.cnt_sub").blocked_by == [EMP]
    assert result.readiness.entry("table:legacy.sub").blocked_by == ["unresolved:hr.ghost2", EMP]


def test_a_table_never_passes_when_readiness_stops_it_and_nothing_uses_it():
    result = offline(LONE + emp("hr.ghost (id)"), count("cnt_lone", "lone"))
    assert not result.readiness.entry(EMP).can_proceed
    assert result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN


def test_supported_keys_are_untouched():
    result = offline(DEPT + LONE + emp("hr.dept (id)"))
    assert set(statuses(result).values()) == {"passed"} and result.readiness.cannot_proceed == []


def test_a_table_that_refers_to_itself_is_untouched():
    ddl = LONE + "CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, boss NUMBER(4) REFERENCES emp (id));\n"
    assert set(statuses(offline(ddl)).values()) == {"passed"}


def test_the_tests_watch_no_table_that_is_not_in_the_target():
    from app.orchestration.pipeline import analyse
    from app.orchestration.stages import _tables

    ddl = (FIN + LONE + emp("finance.dept (id)") + "CREATE TABLE g (id NUMBER(4) REFERENCES hr.ghost (id));\n"
           "CREATE TABLE docs (id NUMBER(4), body XMLTYPE);\n")
    with schema_map_in_use(MAP):
        objects = analyse([SourceFile.of(n, t) for n, t in files(ddl).items()]).objects
        assert _tables(objects) == ["lone"]


# ================================================================== FK-7, the readiness report

def test_readiness_names_the_unmapped_schema_on_the_table_and_stops_its_users():
    report = offline(FIN + LONE + emp("finance.dept (id)")).readiness
    (finding,) = report.findings_for(EMP)
    assert finding.code.value == "EXTERNAL_REFERENCE" and finding.severity.value == "requires_decision"
    assert "finance.dept" in finding.detail and "not in the project's schema map" in finding.detail
    assert finding.blocks == [EMP, CNT_EMP]
    assert report.entry(EMP).blocked_by == [FIN_DEPT] and report.entry(CNT_EMP).blocked_by == [FIN_DEPT]
    assert report.entry(CNT_LONE).can_proceed


def test_readiness_points_at_the_line_of_the_key():
    ddl = FIN + LONE + "CREATE TABLE emp (\n  id NUMBER(4) PRIMARY KEY,\n  d NUMBER(4) REFERENCES finance.dept (id)\n);\n"
    (finding,) = offline(ddl).readiness.findings_for(EMP)
    assert finding.line == 5 and "finance.dept" in finding.text


def test_readiness_names_an_unsupported_table_and_what_references_it():
    ddl = "CREATE TABLE hr.dept (id NUMBER(4) PRIMARY KEY, body XMLTYPE);\n" + LONE + emp("hr.dept (id)")
    result = offline(ddl)
    assert "XMLTYPE" in details(result, HR_DEPT) and "hr.dept" in details(result, EMP)
    assert result.outcome(HR_DEPT).status is ObjectStatus.NEEDS_HUMAN


def test_a_cycle_through_an_unmapped_table_never_blocks_a_table_by_itself():
    ddl = ("CREATE TABLE finance.dept (id NUMBER(4) PRIMARY KEY, e NUMBER(4) REFERENCES legacy.emp (id));\n" + LONE
           + emp("finance.dept (id)"))
    result = offline(ddl)
    assert result.status is RunStatus.COMPLETED
    assert result.readiness.entry(EMP).blocked_by == [FIN_DEPT]
    assert result.outcome(CNT_EMP).blocked_by == [FIN_DEPT]


def test_no_mix_of_good_and_bad_keys_makes_a_run_contradict_itself():
    """Random uploads: every run ends without an exception (its contract checks each promise), a table
    passes only if every key it reaches can be migrated, and a table with no path to a bad one passes."""
    rng = random.Random(20281228)
    for _ in range(120):
        names = ["a", "b", "c", "finance.p", "finance.q", "hr.e", "hr.f"]
        keys = {n: rng.sample([x for x in [*names, "hr.ghost", "nowhere"] if x != n], rng.choice([0, 0, 1, 1, 2]))
                for n in names}

        def ref(n):
            return n if "." in n else f"legacy.{n}"

        ddl = "".join("CREATE TABLE {} (id NUMBER(4) PRIMARY KEY{});\n".format(
            n, "".join(f", k{i} NUMBER(4) REFERENCES {ref(k)} (id)" for i, k in enumerate(keys[n]))) for n in names)
        # A routine only where its table is in no key cycle: planning those is a separate defect (FK-6).
        def reach(n, seen=None):
            seen = set() if seen is None else seen
            for k in keys.get(n, ()):
                if k not in seen:
                    seen.add(k)
                    reach(k, seen)
            return seen

        clear = [n for n in names if not any(m in reach(m) for m in {n, *reach(n)})]
        code = "".join(count(f"f_{n.replace('.', '_')}", n) for n in clear) or count("f_dual", "dual")
        result = offline(ddl, code)
        assert result.status is RunStatus.COMPLETED, ddl
        for n in names:
            bad = any(k in ("hr.ghost", "nowhere") or k.startswith("finance.") for k in {n, *reach(n)})
            got = statuses(result)[f"table:{ref(n)}"]
            assert got == ("needs_human" if bad else "passed"), (n, ddl)
            if n in clear:
                assert (statuses(result)[f"function:legacy.f_{n.replace('.', '_')}"] == "not_converted") is bad, (n, ddl)


# ================================================================== what reaches a set-aside table without naming it
# (independent review of 28 Dec: findings 1 to 5). ``emp`` is set aside for each of the four reasons.

XML_EMP = "CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, sal NUMBER(8,2), l NUMBER(4){key}, x XMLTYPE);\n"
SET_ASIDE = {
    "unmapped-key": (FIN + "CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, sal NUMBER(8,2), l NUMBER(4){key}, "
                     "d NUMBER(4) REFERENCES finance.dept (id));\n", "emp", "legacy.emp"),
    "missing-key": ("CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, sal NUMBER(8,2), l NUMBER(4){key}, "
                    "d NUMBER(4) REFERENCES hr.ghost (id));\n", "emp", "legacy.emp"),
    "unsupported-type": (XML_EMP, "emp", "legacy.emp"),
    "quoted": ('CREATE TABLE "Emp" (id NUMBER(4) PRIMARY KEY, sal NUMBER(8,2), l NUMBER(4){key});\n', '"Emp"',
               "legacy.emp"),
    "unmapped-schema": ("CREATE TABLE finance.emp (id NUMBER(4) PRIMARY KEY, sal NUMBER(8,2), l NUMBER(4){key});\n",
                        "finance.emp", "finance.emp"),
}
BY_REASON = pytest.mark.parametrize("why", list(SET_ASIDE))
CASCADE = " REFERENCES legacy.lone (id) ON DELETE CASCADE"


def aside(why: str, key: str = "") -> str:
    return SET_ASIDE[why][0].replace("{key}", key)


def routine(name: str, body: str, declare: str = "") -> str:
    return f"CREATE OR REPLACE FUNCTION {name} RETURN NUMBER AS {declare} BEGIN\n  {body}\n  RETURN 0; END;\n/\n"


def trigger(name: str, when: str, body: str) -> str:
    return f"CREATE OR REPLACE TRIGGER {name} AFTER {when} FOR EACH ROW BEGIN\n  {body}\nEND;\n/\n"


def blocked(result, *names: str) -> None:
    for name in names:
        outcome = result.outcome(name if ":" in name else f"function:legacy.{name}")
        assert outcome.status is ObjectStatus.NOT_CONVERTED and outcome.blocked_by, (name, outcome)


def passed(result, *ids: str) -> None:
    for object_id in ids:
        assert result.outcome(object_id).status is ObjectStatus.PASSED, result.outcome(object_id)


@BY_REASON
def test_a_routine_typed_on_a_set_aside_table_is_blocked(why):
    """Finding 2: emp.sal%TYPE and emp%ROWTYPE are no dependency, so nothing linked the routine to emp."""
    name = SET_ASIDE[why][1]
    code = (routine("col", "v := 0;", f"v {name}.sal%TYPE;") + routine("wide", "v := NULL;", f"v {name} % ROWTYPE;")
            + f"CREATE OR REPLACE FUNCTION par(p {name}.sal%TYPE) RETURN NUMBER AS BEGIN RETURN 0; END;\n/\n"
            + routine("calls", "v := col();", "v NUMBER;") + routine("own", "v := 1;", "a NUMBER; v a%TYPE;"))
    result = offline(LONE + aside(why), code + count("cnt_lone", "lone"))
    blocked(result, "col", "wide", "par", "calls")
    passed(result, "function:legacy.own", CNT_LONE, "table:legacy.lone")


def test_a_routine_typed_on_a_view_of_a_set_aside_table_is_blocked():
    code = ("CREATE OR REPLACE VIEW v_emp AS SELECT id, sal FROM emp;\n/\n"
            + routine("wide", "v := NULL;", "v v_emp%ROWTYPE;"))
    blocked(offline(LONE + aside("unmapped-key"), code), "view:legacy.v_emp", "wide")


def test_a_package_that_types_its_state_on_a_set_aside_table_blocks_its_members():
    code = ("CREATE OR REPLACE PACKAGE pk AS\n  FUNCTION one RETURN NUMBER;\nEND pk;\n/\n"
            "CREATE OR REPLACE PACKAGE BODY pk AS\n  g emp%ROWTYPE;\n"
            "  FUNCTION one RETURN NUMBER IS\n  BEGIN\n    RETURN g.sal;\n  END one;\nEND pk;\n/\n"
            "CREATE OR REPLACE PACKAGE ok AS\n  FUNCTION one RETURN NUMBER;\n  FUNCTION two(p emp.sal%TYPE) RETURN "
            "NUMBER;\nEND ok;\n/\nCREATE OR REPLACE PACKAGE BODY ok AS\n"
            "  FUNCTION one RETURN NUMBER IS\n  BEGIN\n    RETURN 1;\n  END one;\n"
            "  FUNCTION two(p emp.sal%TYPE) RETURN NUMBER IS\n  BEGIN\n    RETURN 2;\n  END two;\nEND ok;\n/\n")
    result = offline(LONE + aside("unmapped-key"), code)
    blocked(result, "function:legacy.pk.one", "function:legacy.ok.two")
    passed(result, "function:legacy.ok.one")


@BY_REASON
@pytest.mark.parametrize("key", [CASCADE, " REFERENCES legacy.lone (id) ON DELETE SET NULL", " REFERENCES legacy.lone"],
                         ids=["cascade", "set-null", "no-action"])
def test_deleting_from_a_table_a_set_aside_table_references_is_blocked(why, key):
    """Finding 3: Oracle would delete, clear or refuse because of emp's rows; no target check covers that."""
    code = (routine("purge", "DELETE FROM lone WHERE id = 1;") + routine("short", "DELETE lone;")
            + routine("calls", "v := purge();", "v NUMBER;") + routine("adds", "INSERT INTO lone (id) VALUES (1);"))
    result = offline(LONE + aside(why, key), code + count("cnt_lone", "lone"))
    blocked(result, "purge", "short", "calls")
    passed(result, "function:legacy.adds", CNT_LONE, "table:legacy.lone")


PARENT = "CREATE TABLE lone (id NUMBER(4) PRIMARY KEY, note VARCHAR2(10), code NUMBER(4) UNIQUE);\n"


@pytest.mark.parametrize("statement, stopped", [
    ("UPDATE lone SET id = 2 WHERE id = 1;", True),
    ("UPDATE lone l SET note = 'x', l.id = l.id + 1;", True),
    ("UPDATE lone SET (note, id) = (SELECT 'x', 2 FROM dual);", True),
    ("MERGE INTO lone l USING dual ON (l.note = 'x') WHEN MATCHED THEN UPDATE SET l.id = 3;", True),
    ("MERGE INTO lone l USING dual ON (l.id = 1) WHEN MATCHED THEN UPDATE SET l.note = 'y' DELETE WHERE l.id = 1;", True),
    ("UPDATE (SELECT id FROM lone) SET id = 2;", True),
    ("UPDATE lone SET note = 'x' WHERE id = 1;", False),
    ("UPDATE lone SET code = 5, note = (SELECT 'x' FROM dual WHERE id = 1);", False),
    ("MERGE INTO lone l USING dual ON (l.id = 1) WHEN MATCHED THEN UPDATE SET l.note = 'y';", False),
])
@pytest.mark.parametrize("columns", [" (id)", ""], ids=["named-column", "primary-key"])
def test_only_a_change_of_the_referenced_key_is_blocked(statement, stopped, columns):
    result = offline(PARENT + aside("unmapped-key", f" REFERENCES legacy.lone{columns}"), routine("f", statement))
    assert (result.outcome("function:legacy.f").status is ObjectStatus.NOT_CONVERTED) is stopped


@pytest.mark.parametrize("why", ["unmapped-key", "unsupported-type", "quoted"])
def test_a_cascade_over_several_tables_is_followed(why):
    ddl = (LONE.replace("lone", "top") + "CREATE TABLE lone (id NUMBER(4) PRIMARY KEY, t NUMBER(4), "
           "FOREIGN KEY (t) REFERENCES top (id) ON DELETE CASCADE);\n" + aside(why, CASCADE)
           + "CREATE TABLE side (id NUMBER(4) PRIMARY KEY, t NUMBER(4) REFERENCES side2 (id));\n"
             "CREATE TABLE side2 (id NUMBER(4) PRIMARY KEY);\n")
    result = offline(ddl, routine("purge", "DELETE FROM top;") + routine("other", "DELETE FROM side2;"))
    blocked(result, "purge")
    passed(result, "function:legacy.other", "table:legacy.top", "table:legacy.lone")


def test_a_cascade_that_stops_before_the_set_aside_table_is_not_blocked():
    """top's rows can only go when no row of lone references them: emp is never touched."""
    ddl = (LONE.replace("lone", "top") + "CREATE TABLE lone (id NUMBER(4) PRIMARY KEY, t NUMBER(4) REFERENCES "
           "top (id));\n" + aside("unmapped-key", CASCADE))
    passed(offline(ddl, routine("purge", "DELETE FROM top;")), "function:legacy.purge")


def test_a_delete_through_a_view_or_a_trigger_is_followed():
    code = ("CREATE OR REPLACE VIEW v_lone AS SELECT id FROM lone;\n/\n"
            "CREATE OR REPLACE VIEW v2 AS SELECT id FROM v_lone;\n/\n" + routine("by_view", "DELETE FROM v2;")
            + trigger("trg", "INSERT ON other", "DELETE FROM lone WHERE id = :NEW.id;")
            + routine("fires", "INSERT INTO other (id) VALUES (1);") + count("reads", "other"))
    result = offline(LONE + LONE.replace("lone", "other") + aside("unmapped-key", CASCADE), code)
    blocked(result, "by_view", "trigger:legacy.trg", "fires")
    passed(result, "function:legacy.reads", "view:legacy.v2", "table:legacy.other")


@pytest.mark.parametrize("why", ["unmapped-key", "unsupported-type"])
def test_a_table_named_where_the_parser_does_not_look_still_blocks(why):
    """FROM lone, emp and INSERT ALL ... INTO emp: the parser links only the first table of each."""
    code = (routine("joins", "SELECT COUNT(*) INTO v FROM (SELECT 1 FROM dual) x, lone l, emp e WHERE l.id = e.id;",
                    "v NUMBER;")
            + routine("later", "SELECT COUNT(*) INTO v FROM lone WHERE id IN (SELECT 1 FROM lone a, emp b);", "v NUMBER;")
            + routine("fills", "INSERT ALL INTO lone (id) VALUES (1) INTO emp (id) VALUES (1) SELECT 1 FROM dual;")
            + "CREATE OR REPLACE VIEW both AS SELECT l.id FROM lone l, emp e;\n/\n"
            + routine("apart", "SELECT COUNT(*), MAX(emp) INTO v, emp FROM lone, dual WHERE emp = 1 GROUP BY emp, emp;",
                      "v NUMBER; emp NUMBER;"))
    result = offline(LONE + aside(why), code)
    blocked(result, "joins", "later", "fills", "view:legacy.both")
    passed(result, "function:legacy.apart")


def test_a_trigger_fired_by_a_cascade_is_followed():
    """Deleting from lone cascades to child, whose trigger writes emp: the trigger is not converted, so
    what fires it through the cascade is not checked either."""
    ddl = (LONE + "CREATE TABLE child (id NUMBER(4) PRIMARY KEY, l NUMBER(4) REFERENCES lone (id) ON DELETE CASCADE);\n"
           + aside("unsupported-type"))
    code = trigger("trg", "DELETE ON child", "INSERT INTO emp (id) VALUES (:OLD.id);") + routine("purge", "DELETE FROM lone;")
    result = offline(ddl, code + routine("adds", "INSERT INTO lone (id) VALUES (1);"))
    blocked(result, "trigger:legacy.trg", "purge")
    passed(result, "function:legacy.adds", "table:legacy.child")



def test_random_uploads_block_exactly_what_reaches_a_set_aside_table():
    """Random keys (cascade, set null, plain), views, triggers, deletes and %ROWTYPE, against a second,
    plain statement of the rule: nothing that reaches a set-aside table passes, and nothing else is stopped."""
    rng = random.Random(58)
    for _ in range(150):
        names = ["a", "b", "c", "d", "e"]
        why = {n: rng.choice([None, None, None, "xml", "ghost", "quoted"]) for n in names}
        keys = {n: [(k, rng.choice(["CASCADE", "SET NULL", ""])) for k in rng.sample(names[:i], min(i, rng.choice([0, 1, 1, 2])))]
                for i, n in enumerate(names)}
        written = {n: f'"{n.upper()}x"' if why[n] == "quoted" else n for n in names}
        ddl = ""
        for n in names:
            parts = "".join(f", k{i} NUMBER(4) REFERENCES {written[k]} (id)" + (f" ON DELETE {how}" if how else "")
                            for i, (k, how) in enumerate(keys[n]))
            parts += {"xml": ", x XMLTYPE", "ghost": ", g NUMBER(4) REFERENCES hr.ghost (id)"}.get(why[n], "")
            ddl += f"CREATE TABLE {written[n]} (id NUMBER(4) PRIMARY KEY{parts});\n"
        bad: set[str] = set()
        for n in names:                                    # keys only lead to earlier tables
            if why[n] or any(k in bad for k, _ in keys[n]):
                bad.add(n)

        def touched(table, event):
            """(table, event) for all a change reaches; event None: rows of that table can refuse it."""
            found = {(table, event)}
            for child in names if event == "DELETE" else ():
                for key, how in keys[child]:
                    if key == table:
                        found |= (touched(child, "DELETE") if how == "CASCADE" else
                                  {(child, "UPDATE" if how == "SET NULL" else None)})
            return found

        code, does = "", {}
        for i in range(2):
            on, to = rng.sample(names, 2)
            event, act = rng.choice(["INSERT", "DELETE", "UPDATE"]), rng.choice(["INSERT", "DELETE"])
            row = "OLD" if event == "DELETE" else "NEW"
            body = (f"INSERT INTO {written[to]} (id) VALUES (:{row}.id);" if act == "INSERT" else
                    f"DELETE FROM {written[to]} WHERE id = :{row}.id;")
            code += trigger(f"t{i}", f"{event} ON {written[on]}", body)
            does[f"trigger:legacy.t{i}"] = ("trigger", on, event, act, to)
        for i in range(6):
            act, to = rng.choice(["READ", "INSERT", "DELETE", "TYPE", "VIEW"]), rng.choice(names)
            if act == "VIEW":
                code += f"CREATE OR REPLACE VIEW v{i} AS SELECT id FROM {written[to]};\n/\n"
            code += (count(f"f{i}", written[to]) if act == "READ" else
                     routine(f"f{i}", "v := NULL;", f"v {written[to]}%ROWTYPE;") if act == "TYPE" else
                     routine(f"f{i}", {"INSERT": f"INSERT INTO {written[to]} (id) VALUES (1);",
                                       "DELETE": f"DELETE FROM {written[to]};", "VIEW": f"DELETE FROM v{i};"}[act]))
            does[f"function:legacy.f{i}"] = ("function", None, None, act, to)
        stopped: set[str] = set()
        while True:
            more = set()
            for object_id, (_, on, _, act, to) in does.items():
                reach = touched(to, {"VIEW": "DELETE"}.get(act, act))
                fires = {t for t, (kind, where, event, *_) in does.items() if kind == "trigger" and t != object_id and (
                    (act in ("INSERT", "DELETE") and where == to) or (where, event) in reach)}
                if on in bad or {t for t, _ in reach} & bad or fires & stopped:
                    more.add(object_id)
            if more <= stopped:
                break
            stopped |= more
        result = offline(ddl, code)
        assert result.status is RunStatus.COMPLETED, ddl + code
        for n in names:
            quoted = f"table:legacy.{n}x" if why[n] == "quoted" else f"table:legacy.{n}"
            assert (statuses(result)[quoted] == "needs_human") is (n in bad), (n, ddl + code)
        for object_id in does:
            assert (statuses(result)[object_id] == "not_converted") is (object_id in stopped), (object_id, ddl + code)


# ------------------------------------------------------------------ every way a statement can name a table

#: emp is set aside and lone is its parent. READS name emp; CHANGES delete from lone or change its key.
READS = [
    "SELECT COUNT(*) INTO v FROM emp;",
    "SELECT COUNT(*) INTO v FROM legacy . emp e;",
    "SELECT COUNT(*) INTO v FROM lone l , emp e WHERE l.id = e.id;",
    "SELECT COUNT(*) INTO v FROM ( emp );",
    "SELECT COUNT(*) INTO v FROM ( ( lone l JOIN emp e ON l.id = e.l ) );",
    "SELECT COUNT(*) INTO v FROM ( emp e JOIN lone l ON e.l = l.id );",
    "SELECT COUNT(*) INTO v FROM lone x , ( lone l LEFT OUTER JOIN emp e ON l.id = e.l );",
    "SELECT COUNT(*) INTO v FROM lone JOIN ( emp e JOIN lone l ON e.l = l.id ) ON 1 = 1;",
    "SELECT COUNT(*) INTO v FROM lone l INNER JOIN emp e ON l.id = e.l;",
    "SELECT COUNT(*) INTO v FROM lone l FULL OUTER JOIN emp e ON l.id = e.l;",
    "SELECT COUNT(*) INTO v FROM lone CROSS JOIN emp;",
    "SELECT COUNT(*) INTO v FROM lone NATURAL JOIN emp;",
    "SELECT COUNT(*) INTO v FROM lone l JOIN lone m USING ( id ) , emp e;",
    "SELECT COUNT(*) INTO v FROM lone a , lone b JOIN lone c ON a.id = c.id , emp e;",
    "SELECT COUNT(*) INTO v FROM lone l CROSS APPLY ( SELECT id FROM emp );",
    "SELECT COUNT(*) INTO v FROM lone l , LATERAL ( SELECT id FROM lone , emp ) e;",
    "SELECT COUNT(*) INTO v FROM ONLY ( emp );",
    "SELECT COUNT(*) INTO v FROM TABLE ( pick ( 1 ) ) t , emp;",
    "SELECT COUNT(*) INTO v FROM lone PARTITION ( p1 ) , emp PARTITION ( p2 ) e;",
    "SELECT COUNT(*) INTO v FROM lone PARTITION FOR ( 1 ) l , emp e;",
    "SELECT COUNT(*) INTO v FROM lone SAMPLE ( 10 ) l , emp e;",
    "SELECT COUNT(*) INTO v FROM lone AS OF TIMESTAMP SYSDATE l , emp e;",
    "SELECT COUNT(*) INTO v FROM lone VERSIONS BETWEEN SCN 1 AND 2 l , emp e;",
    "SELECT COUNT(*) INTO v FROM lone PIVOT ( COUNT(*) FOR id IN ( 1 ) ) , emp e;",
    "SELECT COUNT(*) INTO v FROM ( SELECT id FROM lone UNION SELECT id FROM lone , emp );",
    "SELECT COUNT(*) INTO v FROM lone WHERE id IN ( SELECT l FROM lone , emp );",
    "SELECT ( SELECT MAX ( e.id ) FROM lone , emp e ) INTO v FROM dual;",
    "SELECT COUNT(*) INTO v FROM lone GROUP BY id HAVING id = ( SELECT 1 FROM ( emp ) );",
    "WITH q AS ( SELECT 1 a FROM lone , emp ) SELECT COUNT(*) INTO v FROM q;",
    "FOR r IN ( SELECT e.id FROM lone , emp e ) LOOP NULL; END LOOP;",
    "INSERT INTO lone ( id ) SELECT e.id FROM ( emp e JOIN lone l ON e.l = l.id );",
    "INSERT INTO emp ( id ) VALUES ( 1 );",
    "INSERT INTO ( SELECT id FROM emp ) VALUES ( 1 );",
    "INSERT ALL INTO lone ( id ) VALUES ( 1 ) INTO emp ( id ) VALUES ( 1 ) SELECT 1 FROM dual;",
    "INSERT FIRST WHEN 1 = 1 THEN INTO lone ( id ) VALUES ( 1 ) ELSE INTO emp ( id ) VALUES ( 1 ) SELECT 1 FROM dual;",
    "UPDATE emp SET sal = 1;",
    "UPDATE ( SELECT e.sal FROM ( emp e JOIN lone l ON e.l = l.id ) ) SET sal = 1;",
    "UPDATE lone SET note = ( SELECT 'x' FROM lone , emp );",
    "DELETE FROM emp;",
    "DELETE emp e WHERE e.id = 1;",
    "DELETE FROM ONLY ( emp );",
    "DELETE FROM ( emp );",
    "MERGE INTO lone l USING emp e ON ( l.id = e.l ) WHEN NOT MATCHED THEN INSERT ( id ) VALUES ( 1 );",
    "MERGE INTO lone l USING ( SELECT e.l FROM lone , emp e ) s ON ( l.id = s.l ) WHEN NOT MATCHED THEN INSERT ( id ) "
    "VALUES ( 1 );",
    "MERGE INTO emp e USING lone l ON ( l.id = e.l ) WHEN MATCHED THEN UPDATE SET e.sal = 1;",
]
CHANGES = [
    "DELETE FROM lone;",
    "DELETE lone l WHERE l.id = 1;",
    "DELETE FROM legacy . lone;",
    "DELETE FROM ONLY ( lone );",
    "DELETE FROM lone PARTITION ( p1 ) WHERE id = 1;",
    "DELETE FROM ( SELECT id FROM ( lone ) );",
    "DELETE ( SELECT m.id FROM dual , lone m );",
    "UPDATE lone SET id = 2;",
    "UPDATE lone l SET l.note = 'x' , l.id = 2 WHERE l.id = 1;",
    "UPDATE lone PARTITION FOR ( 1 ) SET ( note , id ) = ( SELECT 'x' , 2 FROM dual );",
    "UPDATE ONLY ( lone ) SET id = 2;",
    "UPDATE ( SELECT id FROM dual , lone ) SET id = 2;",
    "MERGE INTO lone l USING dual ON ( l.note = 'x' ) WHEN MATCHED THEN UPDATE SET l.id = 3;",
    "MERGE INTO lone USING dual ON ( note = 'x' ) WHEN MATCHED THEN UPDATE SET note = 'y' DELETE WHERE id = 1;",
]


def spellings(statement: str) -> list[str]:
    """``statement`` with a comment for each of its spaces in turn (the parser removes it and joins the two
    words), with one for all of them, and with its names quoted and no space around them."""
    import re

    gaps = [i for i, ch in enumerate(statement) if ch == " "]
    found = [statement] + [f"{statement[:i]}/*c*/{statement[i + 1:]}" for i in gaps]
    quoted = re.sub(r"(?<![\w.])(emp|lone)\b(?!\.)", lambda m: f'"{m.group(1).upper()}"', statement)
    return [*found, quoted, re.sub(r'\s*("[^"]+")\s*', r"\1", quoted), statement.replace(" ", "\n--c\n")]


@pytest.mark.parametrize("statement", READS + CHANGES)
def test_every_way_to_name_a_table_blocks(statement):
    """Whatever the form and the spacing, the routine is never free to pass: it is linked to emp, or it has
    an unresolved reference of its own, which readiness stops."""
    from app.migration.table_reach import with_unseen_uses
    from app.orchestration.pipeline import analyse, failure_paths

    ddl = PARENT + aside("unsupported-type", CASCADE)
    result = offline(ddl, routine("f", statement, "v NUMBER;"))
    assert result.outcome("function:legacy.f").status is ObjectStatus.NOT_CONVERTED, statement
    for written in spellings(statement):
        with schema_map_in_use(MAP):
            parsed = analyse([SourceFile.of(n, t) for n, t in files(ddl, routine("f", written, "v NUMBER;")).items()])
            stopped = {i for ids in parsed.graph.blocked.values() for i in ids}
            stopped |= set(failure_paths(with_unseen_uses(parsed.objects, parsed.graph, parsed.parsed.joined_words), EMP))
        assert "function:legacy.f" in stopped, written


@pytest.mark.parametrize("statement", [
    "SELECT COUNT(*) INTO v FROM lone emp;", "SELECT COUNT(*) INTO v FROM (lone emp JOIN lone l ON emp.id = l.id);",
    "SELECT COUNT(*) INTO v FROM lone l JOIN lone m USING (id), lone WHERE emp = 1;",
    "SELECT COUNT(*) INTO v FROM lone l WHERE l.emp = 1 ORDER BY id, emp;",
    "WITH emp_x AS (SELECT 1 a FROM dual) SELECT COUNT(*) INTO v FROM lone, emp_x;",
    "INSERT INTO lone (id, note) VALUES (1, 'emp');", "UPDATE lone SET note = 'DELETE FROM lone', code = emp;",
    "UPDATE lone PARTITION (p1) SET note = 'x' WHERE id = 1;", "v := deleted_emp + emp;",
    "MERGE INTO lone l USING lone m ON (l.id = m.id) WHEN MATCHED THEN UPDATE SET l.note = 'x';",
])
def test_a_word_that_is_plainly_no_table_blocks_nothing(statement):
    code = routine("f", statement, "v NUMBER; emp NUMBER; deleted_emp NUMBER;")
    passed(offline(PARENT + aside("unsupported-type", CASCADE), code), "function:legacy.f")


def test_a_key_column_that_looks_like_two_keywords_is_still_the_key():
    """asset is not AS SET, nor isin IS IN: only a joined word that is no name of the upload is set apart."""
    ddl = LONE.replace("(id ", "(asset ") + aside("unsupported-type", " REFERENCES legacy.lone (asset)")
    blocked(offline(ddl, routine("f", "UPDATE lone SET asset = 2;")), "f")


def test_a_new_value_under_another_name_and_a_key_without_a_space_count():
    changes = ("CREATE OR REPLACE TRIGGER trg BEFORE UPDATE ON lone REFERENCING NEW AS n FOR EACH ROW BEGIN\n"
               "  :n.id := 9;\nEND;\n/\n")
    result = offline(PARENT + aside("unsupported-type", CASCADE), changes + routine("f", "UPDATE lone SET note = 'x';"))
    blocked(result, "trigger:legacy.trg", "f")
    glued = offline(LONE + aside("unsupported-type", ' REFERENCES"LONE"(id) ON DELETE CASCADE'),
                    routine("f", "DELETE FROM lone;"))
    blocked(glued, "f")


# ------------------------------------------------------------------ findings 1 and 5: a trigger stops itself, not its table

@pytest.mark.parametrize("why", ["unsupported-type", "quoted", "unmapped-schema"])
@pytest.mark.parametrize("target", ["audit_log", "bad"], ids=["missing-table", "set-aside-table"])
def test_a_stopped_trigger_on_a_set_aside_table_does_not_crash_the_run(why, target):
    name, object_id = SET_ASIDE[why][1:]
    ddl = FIN + LONE + aside(why) + "CREATE TABLE bad (id NUMBER(4) PRIMARY KEY REFERENCES finance.dept (id));\n"
    result = offline(ddl, count("reads", name) + count("cnt_lone", "lone")
                     + trigger("trg", f"INSERT ON {name}", f"INSERT INTO {target} (id) VALUES (:NEW.id);"))
    assert result.status is RunStatus.COMPLETED
    assert result.outcome(f"table:{object_id}").status is ObjectStatus.NEEDS_HUMAN
    assert result.outcome("function:legacy.reads").blocked_by == [f"table:{object_id}"]
    blocked(result, "trigger:legacy.trg")
    passed(result, CNT_LONE)


def test_a_table_is_not_stopped_by_its_trigger_only():
    code = (trigger("trg", "INSERT ON lone", "INSERT INTO audit_log (id) VALUES (:NEW.id);") + count("cnt_lone", "lone")
            + routine("adds", "INSERT INTO lone (id) VALUES (1);"))
    result = offline(LONE, code)
    assert result.readiness.entry("table:legacy.lone").can_proceed
    passed(result, "table:legacy.lone", CNT_LONE)
    blocked(result, "trigger:legacy.trg", "adds")
    assert result.outcome("function:legacy.adds").blocked_by == ["trigger:legacy.trg"]
    (finding,) = [f for f in result.readiness.findings if f.code.value == "UNRESOLVED_REFERENCE"]
    assert "table:legacy.lone" not in finding.blocks


@pytest.mark.parametrize("when, code, users", [
    ("DELETE ON child", routine("f", "DELETE FROM lone;"), ["f"]),
    ("UPDATE OF s ON child", routine("f", "DELETE FROM lone;"), ["f"]),
    ("DELETE ON child", "CREATE OR REPLACE VIEW vc AS SELECT id FROM child;\n/\n" + routine("f", "DELETE FROM vc;"), ["f"]),
    ("DELETE ON child", routine("f", "DELETE FROM (SELECT c.id FROM (lone l JOIN child c ON c.l = l.id));"), ["f"]),
    ("DELETE ON child", routine("f", "DELETE FROM lone;") + routine("g", "v := f();", "v NUMBER;"), ["f", "g"]),
    ("DELETE ON child", trigger("t2", "INSERT ON other", "DELETE FROM lone;")
     + routine("f", "INSERT INTO other (id) VALUES (1);"), ["trigger:legacy.t2", "f"]),
], ids=["cascade", "set-null", "view", "brackets", "caller", "other-trigger"])
def test_nothing_fires_a_stopped_trigger_indirectly_and_passes(when, code, users):
    """The condition the trigger rule was approved with: its missing table is a finding on the trigger, which
    names what it stops, and no indirect way to fire it passes. The tables themselves still pass."""
    ddl = LONE + LONE.replace("lone", "other") + (
        "CREATE TABLE child (id NUMBER(4) PRIMARY KEY, l NUMBER(4) REFERENCES lone (id) ON DELETE CASCADE, "
        "s NUMBER(4) REFERENCES lone (id) ON DELETE SET NULL);\n")
    result = offline(ddl, trigger("trg", when, "INSERT INTO audit_log (id) VALUES (:OLD.id);") + code
                     + count("reads", "child"))
    blocked(result, "trigger:legacy.trg", *users)
    passed(result, "table:legacy.child", "table:legacy.lone", "table:legacy.other", "function:legacy.reads")
    (finding,) = result.readiness.findings_for("trigger:legacy.trg")
    assert finding.code.value == "UNRESOLVED_REFERENCE" and "legacy.audit_log" in finding.detail
    assert set(finding.blocks) == {"trigger:legacy.trg",
                                   *(u if ":" in u else f"function:legacy.{u}" for u in users)}


# ------------------------------------------------------------------ finding 4: names like Oracle's own, and views

@pytest.mark.parametrize("key", [", d NUMBER(4) REFERENCES {}", ", d NUMBER(4), FOREIGN KEY (d) REFERENCES {}",
                                 ", d NUMBER(4), CONSTRAINT fk FOREIGN KEY (d) REFERENCES {}"],
                         ids=["inline", "unnamed", "named"])
@pytest.mark.parametrize("target", ["user_errors (id)", "hr.dbms_audit (id)", "sys.registry (id)", "v_lone (id)"])
def test_a_key_to_a_system_like_name_or_a_view_is_never_dropped(key, target):
    ddl = DEPT + LONE + f"CREATE TABLE emp (id NUMBER(4) PRIMARY KEY{key.format(target)});\n"
    result = offline(ddl, CODE + "CREATE OR REPLACE VIEW v_lone AS SELECT id FROM lone;\n/\n")
    outcome = result.outcome(EMP)
    assert outcome.status is ObjectStatus.NEEDS_HUMAN and target.split(" ")[0] in outcome.reason
    assert target.split(" ")[0] in details(result, EMP)
    blocked(result, "cnt_emp")
    passed(result, CNT_LONE, "table:legacy.lone", "view:legacy.v_lone")


def test_oracle_s_own_names_outside_a_key_still_stop_nothing():
    ddl = LONE + "CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, r VARCHAR2(20));\n"
    code = count("cnt_emp", "emp") + routine("sees", "SELECT COUNT(*) INTO v FROM user_errors;", "v NUMBER;")
    result = offline(ddl, code)
    passed(result, EMP, CNT_EMP)
    assert result.readiness.entry("function:legacy.sees").can_proceed


def test_a_local_time_zone_column_has_a_type_rule():
    """Finding 8: SQLGlot writes the type as TIMESTAMPLTZ, which was reported as having no rule."""
    ddl = LONE + ("CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, a TIMESTAMP WITH LOCAL TIME ZONE, "
                  "b TIMESTAMP(3) WITH LOCAL TIME ZONE);\n")
    passed(offline(ddl), EMP, CNT_EMP)


# ================================================================== the real target check, on PostgreSQL

def on_postgres(ddl: str, target: str, code: str = CODE):
    from app.migration.prepared_target import PreparedTargetSchema
    from app.migration.target_roles import ensure_roles
    from app.orchestration.pipeline import PipelineEngine
    from tests import test_multi_schema_pipeline as scenario
    from tests.target_pg import DEPLOYER_PASSWORD, RUNNER_PASSWORD, _admin_connect
    from tests.test_prepared_target import environment

    try:
        server = _admin_connect()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")

    def cases(object_id: str, with_edge_cases: bool = False) -> list[TestCase]:
        return [TestCase(test_id="fk-empty", object_id=object_id, description="every table is empty", inputs={},
                         origin="golden")] if object_id.startswith("function:") else []

    name = f"pv_fk_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with _admin_connect(name) as admin:
            admin.execute("CREATE SCHEMA hr_target; " + target)
            admin.autocommit = False
            ensure_roles(admin, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
            admin.execute("GRANT USAGE ON SCHEMA hr_target TO pv_deployer, pv_runner")
            admin.execute("GRANT SELECT, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA hr_target TO pv_deployer")
            admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA hr_target TO pv_runner")
            admin.commit()
        engine = PipelineEngine(scenario.stand_in_stages, oracle_answers="recorded", tests_for=cases,
                                redis_check=lambda url: None, gemini_configured=lambda: False)
        with schema_map_in_use(MAP), pytest.MonkeyPatch.context() as patch:
            patch.setitem(scenario.ANSWERS, "fk-empty", Decimal(0))
            return engine.run_migration([SourceFile.of(n, t) for n, t in files(ddl, code).items()],
                                        MigrationOptions(gemini=False), environment(name),
                                        schema=PreparedTargetSchema(), run_id="pv-fk")
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


PG_LONE = "CREATE TABLE public.lone (id numeric(4) PRIMARY KEY); "
PG_DEPT = "CREATE TABLE hr_target.dept (id numeric(4) PRIMARY KEY); "
PG_EMP = "CREATE TABLE public.emp (id numeric(4) PRIMARY KEY, d numeric(4)); "


@pytest.mark.parametrize("target", [PG_LONE, PG_LONE + PG_EMP], ids=["emp-absent", "emp-without-its-key"])
@pytest.mark.parametrize("ddl", [FIN + LONE + emp("finance.dept (id)"), LONE + emp("hr.ghost (id)")],
                         ids=["unmapped", "missing"])
def test_db_the_rest_of_the_upload_is_converted_and_tested(ddl, target):
    result = on_postgres(ddl, target)
    assert result.status is RunStatus.COMPLETED and result.problems == []
    got = statuses(result)
    assert got[EMP] == "needs_human" and got[CNT_EMP] == "not_converted"
    assert got["table:legacy.lone"] == "passed" and got[CNT_LONE] == "passed"
    assert "seed_target" not in result.outcome(EMP).reason


def test_db_an_unsupported_referenced_table_stops_neither_itself_nor_the_run():
    ddl = "CREATE TABLE hr.dept (id NUMBER(4) PRIMARY KEY, body XMLTYPE);\n" + LONE + emp("hr.dept (id)")
    result = on_postgres(ddl, PG_LONE)
    assert result.status is RunStatus.COMPLETED
    assert {k: v for k, v in statuses(result).items() if k in (HR_DEPT, EMP, CNT_LONE)} == {
        HR_DEPT: "needs_human", EMP: "needs_human", CNT_LONE: "passed"}
    assert "XMLTYPE" in result.outcome(HR_DEPT).reason


@pytest.mark.parametrize("target", [PG_LONE, PG_LONE + "CREATE TABLE public.emp (id bigint, sal integer, zzz text); "],
                         ids=["emp-absent", "emp-wrong"])
@pytest.mark.parametrize("why", ["unmapped-key", "unsupported-type", "quoted"])
def test_db_what_reaches_a_set_aside_table_never_passes(why, target):
    """All three passed before the review of 28 Dec, whatever the target held for emp."""
    name = SET_ASIDE[why][1]
    code = (routine("col", "v := 0;", f"v {name}.sal%TYPE;") + routine("wide", "NULL;", f"v {name}%ROWTYPE;")
            + routine("purge", "DELETE FROM lone WHERE id = 1;") + count("cnt_lone", "lone"))
    result = on_postgres(LONE + aside(why, CASCADE), target, code)
    assert result.status is RunStatus.COMPLETED and result.problems == []
    blocked(result, "col", "wide", "purge")
    passed(result, CNT_LONE, "table:legacy.lone")


@pytest.mark.parametrize("statement", ["SELECT COUNT(*) INTO v FROM (emp e JOIN lone l ON e.l = l.id);",
                                       'DELETE FROM"LONE" WHERE id = 1;'], ids=["brackets", "no-space"])
def test_db_an_unusual_spelling_does_not_pass_against_a_wrong_table(statement):
    """Both ended passed at 668097e (re-check of PR 58)."""
    result = on_postgres(LONE + aside("unsupported-type", CASCADE), PG_LONE + "CREATE TABLE public.emp (id bigint, "
                         "l integer, zzz text); ", routine("f", statement, "v NUMBER;") + count("cnt_lone", "lone"))
    blocked(result, "f")
    passed(result, CNT_LONE)


@pytest.mark.parametrize("reference", ["user_errors (id)", "v_lone (id)"], ids=["system-like-name", "view"])
def test_db_a_key_to_no_table_stops_its_table_not_the_run(reference):
    result = on_postgres(LONE + emp(reference), PG_LONE + PG_EMP,
                         CODE + "CREATE OR REPLACE VIEW v_lone AS SELECT id FROM lone;\n/\n")
    assert result.status is RunStatus.COMPLETED and result.problems == []
    assert result.outcome(EMP).status is ObjectStatus.NEEDS_HUMAN
    blocked(result, "cnt_emp")
    passed(result, CNT_LONE)


@pytest.mark.parametrize("target, words", [
    (PG_LONE + PG_DEPT, "table:legacy.emp is missing"),
    (PG_LONE + PG_DEPT + PG_EMP, "foreign key (d) -> table:hr.dept (id)"),
    (PG_LONE + PG_DEPT.replace("numeric(4)", "numeric(5)")
     + "CREATE TABLE public.emp (id numeric(4) PRIMARY KEY, d numeric(4) REFERENCES hr_target.dept); ",
     "id is numeric(5,0)"),
], ids=["absent", "without-its-key", "referenced-table-differs"])
def test_db_a_supported_table_that_is_missing_or_different_still_stops_the_run(target, words):
    result = on_postgres(DEPT + LONE + emp("hr.dept (id)"), target)
    assert result.status is RunStatus.NOT_RUN and any(words in p for p in result.problems), result.problems


def test_db_a_correct_cross_schema_key_passes():
    result = on_postgres(DEPT + LONE + emp("hr.dept (id)"), PG_LONE + PG_DEPT + (
        "CREATE TABLE public.emp (id numeric(4) PRIMARY KEY, d numeric(4) REFERENCES hr_target.dept); "))
    assert result.status is RunStatus.COMPLETED and set(statuses(result).values()) == {"passed"}
