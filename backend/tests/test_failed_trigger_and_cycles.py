"""D3 PR B: a run never lets through what relies on an object that failed in it, and survives key cycles.

* A trigger that fails its own conversion blocks every routine that can fire it, also only through a cascade,
  a view, another trigger or another routine: 23 of the 27 forms below let the routine pass.
* Tables whose foreign keys form a cycle (dept <-> emp) crashed the run as soon as a routine used one (FK-6).
* In a cycle nothing can be converted after all it relies on, so an object that passed before something it
  relies on failed does not keep its pass.

Oracle's answers are stood in. Database tests need PV_TEST_ADMIN_URL.
"""

from __future__ import annotations

import random
import re

import pytest

from app.contracts import ObjectStatus, RunStatus, SourceFile
from app.contracts.readiness import TicketStatus
from app.migration.postgres_deployer import DeployResult, DeployTarget
from app.orchestration.human_fix import verify_fix
from app.orchestration.pipeline import analyse, failure_paths, plan_order
from app.reporting.migration_report import NOT_TESTED_REASON
from app.reporting.run_report import render_run_report
from app.schema.active import schema_map_in_use
from tests.test_foreign_key_isolation import MAP, blocked, count, files, on_postgres, passed, routine
from tests.test_pipeline_engine import ENV, FakeStages, engine, one_test, run, statuses

TRG, F = "trigger:legacy.trg", "function:legacy.f"
TABLES = """CREATE TABLE lone (id NUMBER(4) PRIMARY KEY, n NUMBER(4));
CREATE TABLE other (id NUMBER(4) PRIMARY KEY, n NUMBER(4));
CREATE TABLE child (id NUMBER(4) PRIMARY KEY, l NUMBER(4) REFERENCES lone (id) ON DELETE CASCADE,
  s NUMBER(4) REFERENCES other (id) ON DELETE SET NULL);
CREATE TABLE grand (id NUMBER(4) PRIMARY KEY, c NUMBER(4) REFERENCES child (id) ON DELETE CASCADE);
CREATE TABLE sink (id NUMBER(4));
"""
VIEWS = """CREATE OR REPLACE VIEW vl AS SELECT id, n FROM lone;
/
CREATE OR REPLACE VIEW vj AS SELECT a.id FROM other o, lone a;
/
CREATE OR REPLACE VIEW vv AS SELECT id FROM vl;
/
"""
INITIALISED = """CREATE OR REPLACE PACKAGE p AS
  n NUMBER{n};
  PROCEDURE d;
END p;
/
CREATE OR REPLACE PACKAGE BODY p AS
  PROCEDURE d AS
  BEGIN
    NULL;
  END d;
{init}
END p;
/
"""
PACKAGE = """CREATE OR REPLACE PACKAGE p AS PROCEDURE d; END p;
/
CREATE OR REPLACE PACKAGE BODY p AS PROCEDURE d AS BEGIN DELETE FROM lone WHERE id = 1; END d; END p;
/
"""


def trigger(when: str, body: str = "INSERT INTO sink (id) VALUES (1);", name: str = "trg") -> str:
    row = "" if "EACH ROW" in when or "INSTEAD" in when else " FOR EACH ROW"
    return f"CREATE OR REPLACE TRIGGER {name} {when}{row} BEGIN\n  {body}\nEND;\n/\n"


DELETES = routine("f", "DELETE FROM lone WHERE id = 1;")
FIRED = {   # the 27 forms of the independent review of PR 58, and two more: (the trigger, the code whose f fires it)
    "delete": ("AFTER DELETE ON lone", DELETES),
    "delete, no space": ("AFTER DELETE ON lone", routine("f", 'DELETE FROM"LONE" WHERE id = 1;')),
    "delete without FROM": ("AFTER DELETE ON lone", routine("f", "DELETE lone WHERE id = 1;")),
    "insert into a query": ("AFTER INSERT ON lone", routine("f", "INSERT INTO (SELECT id FROM lone) VALUES (1);")),
    "insert all": ("AFTER INSERT ON lone", routine(
        "f", "INSERT ALL INTO other (id) VALUES (1) INTO lone (id) VALUES (1) SELECT 1 FROM dual;")),
    "merge": ("AFTER INSERT ON lone", routine(
        "f", "MERGE INTO lone l USING dual ON (l.id = 1) WHEN NOT MATCHED THEN INSERT (id) VALUES (1);")),
    "delete through a view": ("AFTER DELETE ON lone", routine("f", "DELETE FROM vl WHERE id = 1;")),
    "delete through a view of a view": ("AFTER DELETE ON lone", routine("f", "DELETE FROM vv WHERE id = 1;")),
    "delete through a comma join view": ("AFTER DELETE ON lone", routine("f", "DELETE FROM vj WHERE id = 1;")),
    "insert through a view": ("AFTER INSERT ON lone", routine("f", "INSERT INTO vl (id) VALUES (1);")),
    "update through a view": ("AFTER UPDATE OF n ON lone", routine("f", "UPDATE vl SET n = 1 WHERE id = 1;")),
    "cascade": ("AFTER DELETE ON child", DELETES),
    "two cascades": ("AFTER DELETE ON grand", DELETES),
    "set null": ("AFTER UPDATE OF s ON child", routine("f", "DELETE FROM other WHERE id = 1;")),
    "view, then cascades": ("AFTER DELETE ON grand", routine("f", "DELETE FROM vv WHERE id = 1;")),
    "before trigger": ("BEFORE DELETE ON child", DELETES),
    "caller of a caller": ("AFTER DELETE ON grand", routine("a1", "DELETE FROM lone WHERE id = 1;")
                           + routine("a2", "v := a1();", "v NUMBER;") + routine("f", "v := a2();", "v NUMBER;")),
    "through another trigger": ("AFTER DELETE ON grand", trigger("AFTER INSERT ON other", "DELETE FROM lone WHERE id = 1;", "t2")
                                + routine("f", "INSERT INTO other (id) VALUES (1);")),
    "through a package": ("AFTER DELETE ON grand", PACKAGE + routine("f", "p.d;")),
    "through a package member": ("AFTER DELETE ON grand", INITIALISED.format(n="", init="").replace(
        "NULL", "DELETE FROM lone WHERE id = 1") + routine("f", "p.d;")),
    "through a package's initialisation": ("AFTER DELETE ON grand", routine("g", "DELETE FROM lone WHERE id = 1;")
                                           + INITIALISED.format(n=" := g()", init="") + routine("f", "p.d;")),
    "trigger on a quoted name": ('AFTER DELETE ON "LONE"', DELETES),
    "trigger ON, no space": ('AFTER DELETE ON"LONE"', DELETES),
    "trigger ON, a comment": ("AFTER DELETE ON/*c*/lone", DELETES),
    "trigger for several events": ("AFTER INSERT OR DELETE OR UPDATE OF n ON grand", DELETES),
    "instead of": ("INSTEAD OF DELETE ON vl", routine("f", "DELETE FROM vl WHERE id = 1;")),
    "instead of, view over it": ("INSTEAD OF DELETE ON vl", routine("f", "DELETE FROM vv WHERE id = 1;")),
    "trigger with WHEN": ("AFTER DELETE ON child FOR EACH ROW WHEN (OLD.id > 1)", DELETES),
    "trigger with FOLLOWS": ("AFTER DELETE ON child FOR EACH ROW FOLLOWS x", DELETES),
}
NAMED_BY_THE_PARSER_PR = {"trigger ON, no space", "trigger ON, a comment"}


def analysed(ddl: str, code: str):
    with schema_map_in_use(MAP):
        return analyse([SourceFile.of(n, t) for n, t in files(ddl, code).items()])


def offline(ddl: str, code: str, **stages):
    """The whole engine; ``fail``: ids whose tests fail, ``boom``: ids the converter crashes on. What the
    converter cannot convert (the review route) fails too, as in a real run."""
    review = {o.object_id for o in analysed(ddl, code).readiness.objects if o.route.value == "review"}
    fake = FakeStages(fail=review | set(stages.pop("fail", ())), **stages)
    with schema_map_in_use(MAP):
        return run(files(ddl, code), stages=fake), fake


# ------------------------------------------------------------------ a trigger that fails in the run

@pytest.mark.parametrize("how", ["fail", "boom"])
@pytest.mark.parametrize("form", list(FIRED))
def test_nothing_that_can_fire_a_failed_trigger_passes(form, how):
    when, code = FIRED[form]
    code = VIEWS + trigger(when) + code + count("reads", "grand")
    if form in NAMED_BY_THE_PARSER_PR and next(
            o for o in analysed(TABLES, code).objects if o.object_id == TRG).trigger is None:
        pytest.xfail("the parser does not read this trigger's table yet: assigned to the parser-correctness PR")
    result, stages = offline(TABLES, code, **{how: {TRG}})
    assert result.outcome(TRG).status is (ObjectStatus.NEEDS_HUMAN if how == "fail" else ObjectStatus.ERROR)
    blocked(result, "f")
    assert result.outcome(F).blocked_by == [TRG] and TRG in result.outcome(F).reason
    assert F not in stages.converted                     # the trigger came first: f was never tried
    passed(result, "function:legacy.reads", *(f"table:legacy.{t}" for t in ("lone", "other", "child", "grand", "sink")))



ROWS = trigger("INSTEAD OF DELETE ON vl", "DELETE FROM sink WHERE id = :OLD.id;")
WRITES_VL = routine("f", "DELETE FROM vl WHERE id = 1;") + routine("deep", "DELETE FROM vv WHERE id = 1;")
VIEWS_IDS = tuple(f"view:legacy.{v}" for v in ("vl", "vj", "vv"))


@pytest.mark.parametrize("how", ["fail", "boom"])
def test_a_view_keeps_its_pass_when_its_instead_of_trigger_fails(how):
    """The view does not rely on the trigger: only what writes through the view does (Oracle case tg-008)."""
    result, _ = offline(TABLES, VIEWS + ROWS + WRITES_VL + count("reads", "vl") + routine("calls", "v := f();", "v NUMBER;"),
                        **{how: {TRG}})
    blocked(result, "f", "deep", "calls")
    assert all(result.outcome(f"function:legacy.{n}").blocked_by == [TRG] for n in ("f", "deep", "calls"))
    passed(result, *VIEWS_IDS, "function:legacy.reads", "table:legacy.lone")


def test_a_view_is_converted_when_readiness_stops_its_instead_of_trigger():
    result, stages = offline(TABLES, VIEWS + trigger("INSTEAD OF DELETE ON vl", "DELETE FROM nowhere WHERE id = 1;")
                             + WRITES_VL + count("reads", "vl"))
    assert not result.readiness.entry(TRG).can_proceed
    blocked(result, TRG, "f", "deep")
    passed(result, *VIEWS_IDS, "function:legacy.reads")


def test_a_view_that_calls_what_fires_its_trigger_does_not_keep_its_pass():
    """The other way to reach the view still counts: it calls g, which g's own delete makes rely on the trigger."""
    code = ("CREATE OR REPLACE VIEW w AS SELECT id, g() AS n FROM lone;\n/\n" + trigger("INSTEAD OF DELETE ON w", "NULL;")
            + routine("g", "DELETE FROM w WHERE id = 1;") + count("reads", "w"))
    result, _ = offline(TABLES, code, fail={TRG})
    assert result.outcome("view:legacy.w").status in (ObjectStatus.NEEDS_HUMAN, ObjectStatus.NOT_CONVERTED)
    assert result.outcome("function:legacy.reads").status in (ObjectStatus.NEEDS_HUMAN, ObjectStatus.NOT_CONVERTED)


@pytest.mark.parametrize("form", list(FIRED))
def test_a_trigger_that_passes_blocks_nothing(form):
    when, code = FIRED[form]
    result, _ = offline(TABLES, VIEWS + trigger(when) + code)
    assert not any(o.blocked_by for o in result.objects)


@pytest.mark.parametrize("statement", [
    "UPDATE lone SET n = 1;", "INSERT INTO lone (id) VALUES (1);", "DELETE FROM grand;", "DELETE FROM other;",
    "UPDATE other SET id = 2;"])
def test_what_cannot_fire_the_failed_trigger_still_passes(statement):
    result, _ = offline(TABLES, trigger("AFTER DELETE ON child") + routine("f", statement), fail={TRG})
    passed(result, F)


@pytest.mark.parametrize("failing, code, stopped", [
    ("function:legacy.g", routine("g", "NULL;") + INITIALISED.format(n=" := g()", init=""), "procedure:legacy.p.d"),
    ("function:legacy.g", routine("g", "NULL;") + INITIALISED.format(n="", init="BEGIN\n  n := g();"), "procedure:legacy.p.d"),
    ("view:legacy.vl", VIEWS + routine("f", "NULL;", "r vl%ROWTYPE;"), F),
    ("view:legacy.vl", VIEWS + routine("f", "SELECT COUNT(*) INTO v FROM other, vl;", "v NUMBER;"), F),
], ids=["package-variable", "package-initialisation", "rowtype-of-a-view", "view-after-a-comma"])
def test_any_failed_object_blocks_what_reaches_it_unseen(failing, code, stopped):
    result, _ = offline(TABLES, code, fail={failing})
    blocked(result, stopped)


# ------------------------------------------------------------------ key cycles (FK-6)

CYCLE = """CREATE TABLE dept (id NUMBER(4) PRIMARY KEY, boss NUMBER(4) REFERENCES emp (id));
CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, d NUMBER(4) REFERENCES dept (id) ON DELETE CASCADE);
CREATE TABLE lone (id NUMBER(4) PRIMARY KEY);
CREATE TABLE audited (id NUMBER(4));
"""


def test_tables_in_a_key_cycle_and_everything_above_them_are_converted():
    code = (count("cnt_emp", "emp") + count("cnt_v", "ve") + "CREATE OR REPLACE VIEW ve AS SELECT id FROM emp;\n/\n"
            + routine("a_caller", "v := cnt_emp();", "v NUMBER;") + count("cnt_lone", "lone")
            + trigger("AFTER DELETE ON emp", "INSERT INTO audited (id) VALUES (1);") + routine("f", "DELETE FROM dept;"))
    result, stages = offline(CYCLE, code)
    assert result.status is RunStatus.COMPLETED and set(statuses(result).values()) == {"passed"}
    order = stages.converted
    assert order.index("function:legacy.cnt_emp") < order.index("function:legacy.a_caller")
    assert order.index("view:legacy.ve") < order.index("function:legacy.cnt_v")
    assert order.index(TRG) < order.index(F)


def test_a_failure_above_a_key_cycle_blocks_only_what_uses_it():
    code = (count("cnt_emp", "emp") + routine("a_caller", "v := cnt_emp();", "v NUMBER;") + count("cnt_dept", "dept")
            + trigger("AFTER DELETE ON emp", "INSERT INTO audited (id) VALUES (1);") + routine("f", "DELETE FROM dept;"))
    result, _ = offline(CYCLE, code, fail={"function:legacy.cnt_emp", TRG})
    assert result.outcome("function:legacy.a_caller").blocked_by == ["function:legacy.cnt_emp"]
    assert result.outcome(F).blocked_by == [TRG]
    passed(result, "function:legacy.cnt_dept", "table:legacy.dept", "table:legacy.emp")


def test_a_key_cycle_that_leads_to_a_missing_table_stops_both_tables_and_their_users():
    ddl = CYCLE.replace("(id NUMBER(4) PRIMARY KEY, boss", "(id NUMBER(4) PRIMARY KEY, x NUMBER(4) REFERENCES ghost (id), boss")
    result, _ = offline(ddl, count("f", "emp") + count("g", "dept") + count("cnt_lone", "lone"))
    assert result.status is RunStatus.COMPLETED
    blocked(result, "f", "g")
    assert {i for i, s in statuses(result).items() if s == "needs_human"} == {"table:legacy.dept", "table:legacy.emp"}
    passed(result, "function:legacy.cnt_lone")


def test_objects_above_a_cycle_are_in_the_test_order_too():
    from app.orchestration.run_order import in_test_order

    objects = analysed(CYCLE, count("a_first", "emp") + routine("above", "v := a_first();", "v NUMBER;")).objects
    order = [o.object_id for o in in_test_order(objects, lambda i: one_test(i) if i.startswith("function:") else [])]
    assert order == ["function:legacy.a_first", "function:legacy.above"]


# ------------------------------------------------------------------ cycles in which something fails late

@pytest.mark.parametrize("failing", ["a", "b", "c"])
def test_a_pass_is_not_kept_when_another_member_of_a_call_cycle_fails(failing):
    code = "".join(routine(n, f"v := {m}();", "v NUMBER;") for n, m in (("a", "b"), ("b", "c"), ("c", "a")))
    code += routine("above", "v := a();", "v NUMBER;") + count("cnt_lone", "lone")
    result, stages = offline(TABLES, code, fail={f"function:legacy.{failing}"})
    got = statuses(result)
    for name in ("a", "b", "c", "above"):
        outcome = result.outcome(f"function:legacy.{name}")
        assert got[outcome.object_id] == ("needs_human" if outcome.object_id in stages.converted else "not_converted")
        if name != failing:
            assert f"function:legacy.{failing}" in outcome.reason
    passed(result, "function:legacy.cnt_lone")


def test_a_routine_and_a_failed_trigger_that_use_each_other_never_pass():
    code = trigger("AFTER DELETE ON child", "x := f();") + DELETES + routine("above", "v := f();", "v NUMBER;")
    for failing in (TRG, F):
        result, _ = offline(TABLES, code, fail={failing})
        assert not [i for i, s in statuses(result).items() if s.startswith("passed") and not i.startswith("table:")]


def test_a_withdrawn_pass_keeps_its_evidence_and_says_why():
    code = routine("a", "v := b();", "v NUMBER;") + routine("b", "v := a();", "v NUMBER;")
    for failing in "ab":
        result, stages = offline(TABLES, code, fail={f"function:legacy.{failing}"})
        if len(stages.converted) == 2:
            break
    other = result.outcome(f"function:legacy.{'b' if failing == 'a' else 'a'}")
    assert other.status is ObjectStatus.NEEDS_HUMAN and other.blocked_by == []
    assert other.repair.final_validation.failed == 0       # its own tests did pass
    assert other.reason == (f"Its tests passed, but it depends on function:legacy.{failing} (needs_human), which "
                            "failed after it was tested: test it again once that is fixed.")
    assert {t.object_id for t in result.tickets} == {"function:legacy.a", "function:legacy.b"}


# ------------------------------------------------------------------ the order itself

def random_upload(rng: random.Random) -> tuple[str, str]:
    """Tables with keys in any direction (so cycles), views, triggers and routines that call each other."""
    tables = ["a", "b", "c", "d"]
    ddl = "CREATE TABLE sink (id NUMBER(4));\n"
    for t in tables:
        keys = rng.sample(tables, rng.choice([0, 1, 1, 2]))
        ddl += f"CREATE TABLE {t} (id NUMBER(4) PRIMARY KEY, n NUMBER(4){{}});\n".format("".join(
            f", k{i} NUMBER(4) REFERENCES {k} (id){rng.choice(['', ' ON DELETE CASCADE', ' ON DELETE SET NULL'])}"
            for i, k in enumerate(keys)))
    code = "".join(f"CREATE OR REPLACE VIEW v{t} AS SELECT id, n FROM {t};\n/\n" for t in rng.sample(tables, 2))

    def statement() -> str:
        t = rng.choice(tables)
        return rng.choice([f"DELETE FROM {t};", f"DELETE {t};", f"UPDATE {t} SET n = 1;", f"UPDATE {t} SET id = 1;",
                           f"INSERT INTO {t} (id) VALUES (1);", f"v := f{rng.randrange(5)}();", "v := 1;"])

    for i in range(3):
        event = rng.choice(["DELETE", "INSERT", "UPDATE", "UPDATE OF n"])
        code += (f"CREATE OR REPLACE TRIGGER t{i} AFTER {event} ON {rng.choice(tables)} FOR EACH ROW DECLARE v NUMBER; "
                 f"BEGIN\n  {statement()}\nEND;\n/\n")
    return ddl, code + "".join(routine(f"f{i}", statement() + " " + statement(), "v NUMBER;") for i in range(5))


def test_every_object_is_planned_once_after_what_it_relies_on():
    rng, cyclic = random.Random(20281229), 0
    for _ in range(150):
        ddl, code = random_upload(rng)
        found = analysed(ddl, code)
        reach = found.reach
        plan = [o.object_id for o in plan_order(found.objects, reach, one_test)]
        assert sorted(plan) == sorted(o.object_id for o in found.objects if o.type.value != "table"), ddl + code
        paths = {i: set(failure_paths(reach, i)) for i in plan}
        for at, first in enumerate(plan):
            for later in plan[at + 1:]:                    # later may be needed by first only inside a cycle
                assert first not in paths[later] or later in paths[first], (first, later, ddl + code)
        cyclic += bool(found.graph.cycles)
    assert cyclic > 50


def test_no_random_upload_lets_a_user_of_a_failed_object_pass():
    rng = random.Random(20281230)
    for _ in range(150):
        ddl, code = random_upload(rng)
        found = analysed(ddl, code)
        ids = [o.object_id for o in found.objects if o.type.value != "table"]
        failing = set(rng.sample(ids, rng.choice([1, 1, 2, 3])))
        result, stages = offline(ddl, code, fail=failing)
        got = statuses(result)
        reach = found.reach
        stopped = {i for root in failing & set(stages.converted) for i in failure_paths(reach, root)}
        for i in ids:
            expected = ({"needs_human"} if i in failing and i in stages.converted
                        else {"needs_human", "not_converted"} if i in stopped else {"passed"})
            assert got[i] in expected, (i, failing, ddl + code)


# ------------------------------------------------------------------ PostgreSQL

PG = """CREATE TABLE public.dept (id numeric(4) PRIMARY KEY, boss numeric(4));
CREATE TABLE public.emp (id numeric(4) PRIMARY KEY, d numeric(4) REFERENCES public.dept (id) ON DELETE CASCADE);
ALTER TABLE public.dept ADD FOREIGN KEY (boss) REFERENCES public.emp (id);
CREATE TABLE public.lone (id numeric(4) PRIMARY KEY);
CREATE TABLE public.audited (id numeric(4)); """


def test_db_a_key_cycle_is_converted_and_a_failed_trigger_on_it_blocks_the_cascade():
    good = count("cnt_emp", "emp") + count("cnt_lone", "lone")
    fires = trigger("AFTER DELETE ON emp", "INSERT INTO audited (id) VALUES (:OLD.id);")
    broken = trigger("AFTER DELETE ON emp", "EXECUTE IMMEDIATE 'INSERT INTO audited (id) VALUES (1)';")
    for body, expected in ((fires, "passed"), (broken, "not_converted")):
        result = on_postgres(CYCLE, PG, good + body + routine("f", "DELETE FROM dept WHERE id = 1;"))
        got = statuses(result)
        assert result.status is RunStatus.COMPLETED and result.problems == []
        assert got["function:legacy.cnt_emp"] == got["function:legacy.cnt_lone"] == "passed"
        assert got["table:legacy.emp"] == got["table:legacy.dept"] == "passed"
        assert got[F] == expected and result.outcome(F).blocked_by == ([] if expected == "passed" else [TRG])
        assert got[TRG] == ("needs_human" if body is broken else "passed_needs_review")   # it has no test of its own


# ------------------------------------------------------------------ a person's fix inside a cycle (review of PR 64)

class FixStages(FakeStages):
    """FakeStages whose converter can also deploy a person's fix."""

    class deployer:
        @staticmethod
        def deploy(code, target):
            return DeployResult(ok=True)

    def target_for(self, obj):
        on = {"trigger_table": "lone", "trigger_function": "trg_fn"} if obj.trigger else {}
        return DeployTarget(obj.type.value, obj.name, **on), None


CALLS = routine("a", "v := b();", "v NUMBER;") + routine("b", "v := a();", "v NUMBER;")
RECALC = trigger("AFTER INSERT ON lone", "recalc;") + (
    "CREATE OR REPLACE PROCEDURE recalc AS BEGIN\n  UPDATE lone SET n = 1;\nEND;\n/\n")
IN_A_CYCLE = pytest.mark.parametrize("code, cause, first", [
    (CALLS, "function:legacy.b", "function:legacy.a"), (RECALC, TRG, "procedure:legacy.recalc")], ids=["calls", "trigger"])


def fixed(code: str, failing: set[str], object_id: str, breaks: set[str] = frozenset(), tests_for=one_test):
    """The run in which ``failing`` failed, and the check of a fix for ``object_id`` that breaks ``breaks``."""
    given = files(TABLES, code)
    with schema_map_in_use(MAP):
        result = run(given, stages=FakeStages(fail=failing), tests_for=tests_for)
        check = verify_fix(result, f"{result.run_id}/{object_id}", "CREATE ...", env=ENV,
                           sources=[SourceFile.of(n, t) for n, t in given.items()],
                           engine=engine(FixStages(fail=breaks), tests_for=tests_for))
    return result, check, {r.object_id: r for r in check.retested}


@IN_A_CYCLE
def test_fixing_the_only_cause_tests_the_withdrawn_pass_again(code, cause, first):
    result, check, retested = fixed(code, {cause}, cause)
    assert result.outcome(first).status is ObjectStatus.NEEDS_HUMAN            # its pass was withdrawn
    assert (retested[first].before, retested[first].after) == ("needs_human", "passed")
    assert "tested again" in retested[first].how and cause in retested[first].how
    assert check.status is TicketStatus.VERIFIED, check.reason


@IN_A_CYCLE
def test_a_fix_that_breaks_the_withdrawn_object_still_needs_intervention(code, cause, first):
    _, check, retested = fixed(code, {cause}, cause, breaks={first})
    assert retested[first].after == "needs_human"
    assert check.status is TicketStatus.STILL_NEEDS_INTERVENTION and first in check.reason


def test_a_withdrawn_pass_is_not_tested_again_while_its_cause_still_fails():
    """a, b and c call each other in a ring; c failed last. The fix is for b, whose own pass was withdrawn."""
    code = "".join(routine(n, f"v := {m}();", "v NUMBER;") for n, m in (("a", "b"), ("b", "c"), ("c", "a")))
    a, b, c = (f"function:legacy.{n}" for n in "abc")
    result, check, retested = fixed(code, {c}, b)
    assert {result.outcome(i).status for i in (a, b, c)} == {ObjectStatus.NEEDS_HUMAN}
    assert retested[c].after is None and "for its own reasons" in retested[c].how
    assert retested[a].after is None
    assert retested[a].how == f"not re-tested: it passed before {c} failed, which this fix does not change"
    assert check.status is TicketStatus.VERIFIED_IMPACT_INCOMPLETE
    assert f"it relies on {c}, which failed in the run" in check.reason and f"it relies on {a}" not in check.reason


def test_a_withdrawn_pass_without_tests_claims_none():
    def tests_for(object_id, edge=False):
        return one_test(object_id) if object_id == "function:legacy.b" else []

    result, check, retested = fixed(CALLS, {"function:legacy.b"}, "function:legacy.b", tests_for=tests_for)
    assert result.outcome("function:legacy.a").reason.startswith("No test ran for it, and it depends on function:legacy.b")
    assert retested["function:legacy.a"].after == "passed_needs_review" and check.status is TicketStatus.VERIFIED


# ------------------------------------------------------------------ what the report says of it

def test_a_table_or_view_says_that_its_trigger_failed():
    """The table passes, since it works without its trigger, but its own line must not hide the failure."""
    code = VIEWS + trigger("AFTER DELETE ON lone") + trigger("INSTEAD OF DELETE ON vl", "DELETE FROM sink WHERE id = :OLD.id;", "tv")
    result, _ = offline(TABLES, code, fail={TRG, "trigger:legacy.tv"})
    passed(result, "table:legacy.lone", "view:legacy.vl")
    assert "trigger:legacy.trg (needs_human)" in result.outcome("table:legacy.lone").reason
    assert "trigger:legacy.tv (needs_human)" in result.outcome("view:legacy.vl").reason
    assert "trigger" not in result.outcome("table:legacy.other").reason
    fine, _ = offline(TABLES, code)
    assert "trigger" not in fine.outcome("table:legacy.lone").reason + fine.outcome("view:legacy.vl").reason


def test_a_table_says_that_its_trigger_was_stopped_before_the_run():
    result, _ = offline(TABLES, trigger("AFTER DELETE ON lone", "DELETE FROM nowhere WHERE id = 1;"))
    passed(result, "table:legacy.lone")
    assert "trigger:legacy.trg (not_converted)" in result.outcome("table:legacy.lone").reason


def test_the_ticket_of_a_trigger_lists_what_fires_it_and_not_its_table_or_view():
    result, _ = offline(TABLES, VIEWS + ROWS + WRITES_VL + count("reads", "vl"), fail={TRG})
    ticket = next(t for t in result.tickets if t.object_id == TRG)
    assert [(d.object_id, d.distance) for d in ticket.impact.dependents] == [("function:legacy.f", 2)]


def test_the_ticket_keeps_a_view_that_also_uses_the_trigger():
    code = ("CREATE OR REPLACE VIEW w AS SELECT id, g() AS n FROM lone;\n/\n" + trigger("INSTEAD OF DELETE ON w", "NULL;")
            + routine("g", "DELETE FROM w WHERE id = 1;"))
    result, _ = offline(TABLES, code, fail={TRG})
    ticket = next(t for t in result.tickets if t.object_id == TRG)
    assert "view:legacy.w" in {d.object_id for d in ticket.impact.dependents}


def test_the_ticket_of_a_table_keeps_a_view_that_the_run_stopped_because_of_it():
    """bad loses rows with lone, so f waits for it and w uses f; the ticket's graph reaches w only by its trigger."""
    ddl = "CREATE TABLE lone (id NUMBER(4) PRIMARY KEY);\nCREATE TABLE bad (id NUMBER(4) REFERENCES lone (id), x XMLTYPE);\n"
    code = ("CREATE OR REPLACE VIEW w AS SELECT id, f() AS n FROM lone;\n/\n" + routine("f", "DELETE FROM lone WHERE id = 1;")
            + trigger("INSTEAD OF INSERT ON w", "UPDATE bad SET id = 1;"))
    result, _ = offline(ddl, code)
    assert result.outcome("view:legacy.w").blocked_by == ["table:legacy.bad"]
    ticket = next(t for t in result.tickets if t.object_id == "table:legacy.bad")
    assert "view:legacy.w" in {d.object_id for d in ticket.impact.dependents}


def test_the_report_names_the_failed_trigger_of_a_view_that_no_test_ran_for():
    code = VIEWS + trigger("INSTEAD OF DELETE ON vl", "DELETE FROM sink WHERE id = :OLD.id;", "tv")
    stages = FakeStages(fail={"trigger:legacy.tv"})
    with schema_map_in_use(MAP):
        result = run(files(TABLES, code), stages=stages, tests_for=lambda i, *_: one_test(i) if i.startswith("trigger") else [])
    assert "trigger:legacy.tv (needs_human)" in result.outcome("view:legacy.vl").reason
    rows = {i: re.search(f"<tr><td class='id'><code>{i}</code>.*?</tr>", render_run_report(result)).group()
            for i in ("view:legacy.vl", "view:legacy.vv")}
    assert all(NOT_TESTED_REASON in row for row in rows.values())
    assert "Without what its trigger does: trigger:legacy.tv (needs_human) did not pass." in rows["view:legacy.vl"]
    assert "trigger" not in rows["view:legacy.vv"]
