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
