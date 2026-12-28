"""Randomised (property-based) tests of the pipeline on generated uploads (tests/randomised/).

The generator and the property checks are tested here without a database; then a small fixed set
of seeds runs through the real pipeline on throwaway databases (PV_TEST_ADMIN_URL) and every
property must hold. Seeds that break a property because of a known, unfixed defect are strict
expected failures that name the finding (docs/randomised-testing.md): if the defect is fixed, the
test fails until the seed moves to CI_SEEDS. Larger runs: scripts/fuzz_pipeline.py --seeds 1..N.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.randomised import harness
from tests.randomised.generator import VARIANTS, Name, Package, Table, Upload, generate

BACKEND = Path(__file__).resolve().parents[1]
#: Seeds every CI run checks; all three properties hold for them on this code.
CI_SEEDS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)
#: Seeds that break a property because of a known defect: seed -> (property, cause, finding). Found by
#: scripts/fuzz_pipeline.py --seeds 1..500 (docs/randomised-testing.md lists every seed of each finding).
KNOWN_FAILURES = {
    20: ("no_crash", "crash: ValidationError at app/orchestration/run_result.py",
         "RZ-2: an object stopped for a reason of its own that also uses a stopped object leaves its caller "
         "blocked_by a non-root; MigrationRun's validator raises and the whole run is lost"),
    26: ("no_crash", "crash: ValueError at app/orchestration/run_result.py",
         "RZ-1: a function in a dependency cycle with a package makes the package members that use it a silent "
         "skip; build_migration_run raises ValueError and the whole run is lost"),
    93: ("no_pass_with_bad_dependency", "private_member",
         "RZ-3: a call from outside a package to a private member (body only) passes"),
}


def digest(upload: Upload) -> str:
    return hashlib.sha256(json.dumps(upload.files()).encode()).hexdigest()


# --------------------------------------------------------------------------- the generator (no database)


def test_the_same_seed_gives_the_same_upload_and_other_seeds_differ():
    assert digest(generate(7)) == digest(generate(7))
    assert generate(7) == generate(7)
    assert len({digest(generate(seed)) for seed in range(1, 41)}) == 40


def test_the_generator_does_not_depend_on_hash_order_or_the_clock():
    """Two fresh interpreters with different hash seeds give byte-identical uploads."""
    script = ("import hashlib, json; from tests.randomised.generator import generate; "
              "print(hashlib.sha256(json.dumps([generate(s).files() for s in range(1, 30)]).encode()).hexdigest())")
    digests = set()
    for hash_seed in ("1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PV_ENV": "development"}
        out = subprocess.run([sys.executable, "-c", script], cwd=BACKEND, env=env, capture_output=True, text=True,
                             check=True, timeout=120)
        digests.add(out.stdout.strip())
    assert len(digests) == 1


def _earlier_only(upload: Upload) -> list[str]:
    """Clean references to objects not created before their user (the generator's validity rule)."""
    created: set[Name] = {t.name for t in upload.tables} | {s.name for s in upload.sequences}
    problems = []
    for item in upload.code:
        group = item.members if isinstance(item, Package) else (item,)
        for r in group:
            for step in r.steps:
                for ref in (step.ref, step.seq):
                    if ref is not None and not step.fault and ref not in created:
                        problems.append(f"{r.name.object_id} uses {ref.object_id} before it exists")
            created.add(r.name)
        created.add(item.name)
    return problems


@pytest.mark.parametrize("seed", range(1, 501))
def test_every_generated_upload_keeps_the_grammar_rules(seed):
    upload = generate(seed)
    assert _earlier_only(upload) == []
    routines = upload.routines()
    names = [r.name for r in routines]
    assert len(names) == len(set(names))
    triggers = [r for r in routines if r.name.kind == "trigger"]
    assert len({t.table for t in triggers}) == len(triggers)             # one trigger per table
    audited = {s.ref for t in triggers for s in t.steps if s.op == "audit"}
    assert not audited & {t.table for t in triggers}                    # no trigger cascades
    for t in triggers:                                                   # no ORA-04091
        assert all(s.ref != t.table for s in t.steps if s.op in ("count", "sum", "dyn_select", "open_for"))
    wanted = {"call": {"function"}, "fncol": {"function"}, "callproc": {"procedure"}, "count": {"table", "view"},
              "sum": {"table", "view"}, "from": {"table", "view"}, "join": {"table", "view"}, "insert": {"table"},
              "update": {"table"}, "audit": {"table"}}
    for r in routines:                                                   # every clean use has the right kind
        assert all(s.ref.kind in wanted[s.op] for s in r.steps if s.ref is not None and not s.fault), r.name
    private = {r.name for r in routines if r.private}
    for r in routines:                                                   # only siblings call a private member
        assert all(s.ref not in private or s.fault or r.name.package == s.ref.package for s in r.steps)
    members = {r.name.name for r in routines if r.name.package}
    assert not members & {r.name.name for r in routines if not r.name.package}
    for object_id, step in upload.faults():
        assert step.variant in VARIANTS[step.fault]
        assert object_id in upload.must_not_pass()
    assert all(t.name.schema in upload.map for t in upload.tables)


def test_the_generator_covers_every_kind_and_fault_variant():
    kinds, variants, second, files, styles = set(), set(), 0, set(), set()
    for seed in range(1, 401):
        upload = generate(seed)
        kinds |= {r.name.kind for r in upload.routines()} | {i.name.kind for i in upload.code}
        kinds |= {"table"} if upload.tables else set()
        kinds |= {"sequence"} if upload.sequences else set()
        variants |= {s.variant for _, s in upload.faults()}
        second += "hr" in upload.map
        files.add(len(upload.files()))
        styles.add(upload.style)
    assert kinds == {"table", "sequence", "view", "function", "procedure", "trigger", "package"}
    assert variants == {v for group in VARIANTS.values() for v in group}
    assert 100 < second < 300 and max(files) >= 4 and styles == {"mixed", "lower", "upper"}


def test_must_not_pass_follows_calls_reads_and_triggers_transitively():
    upload = generate(25)
    bad = upload.must_not_pass()
    own = {object_id for object_id, _ in upload.faults()}
    assert own < set(bad)
    assert any(reason.startswith("uses ") for reason in bad.values())


@pytest.mark.parametrize("seed", CI_SEEDS)
def test_the_real_analysis_finds_exactly_the_generated_objects(seed):
    """The parser (no database) discovers every generated object, and nothing else."""
    from app.orchestration.pipeline import analyse
    from app.schema.active import schema_map_in_use

    upload = generate(seed)
    with schema_map_in_use(upload.map):
        found = {o.object_id for o in analyse(upload.sources()).objects}
    assert found == {n.object_id for n in upload.uploaded()}


@pytest.mark.parametrize("seed", CI_SEEDS)
def test_the_analysis_is_the_same_in_any_file_order(seed):
    from app.orchestration.pipeline import analyse
    from app.schema.active import schema_map_in_use

    upload = generate(seed)
    files = len(upload.files())
    with schema_map_in_use(upload.map):
        forward = analyse(upload.sources())
        backward = analyse(upload.sources(list(range(files))[::-1]))
    assert forward.readiness.model_dump() == backward.readiness.model_dump()
    assert {o.object_id: sorted(o.depends_on) for o in forward.objects} == \
        {o.object_id: sorted(o.depends_on) for o in backward.objects}
    assert forward.routes == backward.routes


# --------------------------------------------------------------------------- the checks and the shrinker


class _Outcome:
    def __init__(self, object_id, status, reason="r"):
        from app.contracts import ObjectStatus

        self.object_id, self.status, self.reason, self.repair = object_id, ObjectStatus(status), reason, None


class _Run:
    def __init__(self, outcomes, status="completed", problems=(), extra=""):
        from app.contracts import RunStatus

        self.objects, self.status, self.problems, self.extra = outcomes, RunStatus(status), list(problems), extra

    def model_dump(self, mode="json"):
        return {"objects": [[o.object_id, o.status.value] for o in self.objects], "extra": self.extra}


def test_the_checks_report_each_property(monkeypatch):
    """check() itself: a bad object that passed, an engine error and a run that differs are all reported."""
    upload = generate(25)
    bad = sorted(upload.must_not_pass())[0]
    runs = iter([_Run([_Outcome(bad, "passed"), _Outcome("function:legacy.zz", "error",
                                                         "The engine failed on this object outside the repair loop")]),
                 _Run([_Outcome(bad, "passed")], extra="changed"), _Run([_Outcome(bad, "passed")])])
    monkeypatch.setattr(harness, "run_once", lambda *a, **k: harness.RunRecord(run=next(runs)))
    failures, _ = harness.check(upload)
    assert [f.property for f in failures] == ["no_crash", "no_pass_with_bad_dependency", "deterministic",
                                              "deterministic"]
    assert failures[1].object_id == bad and failures[1].seed == 25


def test_a_crash_is_a_failure_of_no_crash(monkeypatch):
    monkeypatch.setattr(harness, "run_once", lambda *a, **k: harness.RunRecord(crash="ValueError at x.py:1 in f"))
    failures, facts = harness.check(generate(3))
    assert [(f.property, f.cause) for f in failures] == [("no_crash", "crash: ValueError at x.py:1 in f")]


def test_shrinking_is_deterministic_and_keeps_the_failure():
    upload = generate(25)
    target = sorted(object_id for object_id, _ in upload.faults())[0]

    def still_fails(candidate: Upload) -> bool:
        return target in {object_id for object_id, _ in candidate.faults()}

    first, checks = harness.shrink(upload, still_fails)
    second, _ = harness.shrink(upload, still_fails)
    assert first == second and checks > 0
    assert still_fails(first) and harness.size(first) < harness.size(upload)
    assert len(first.routines()) <= 3


# --------------------------------------------------------------------------- the pipeline (PostgreSQL)


@pytest.fixture(scope="module")
def server():
    psycopg = pytest.importorskip("psycopg")
    from app.orchestration.demo_engine import with_database

    try:
        psycopg.connect(with_database(harness.admin_url(), "postgres"), connect_timeout=3).close()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    return harness.admin_url()


@pytest.mark.parametrize("seed", CI_SEEDS)
def test_db_every_property_holds_for_the_ci_seeds(server, seed):
    failures, facts = harness.check(generate(seed), url=server)
    assert failures == [], "\n".join(f.line() for f in failures)
    assert facts["run_status"] == "completed"


@pytest.mark.parametrize("seed", [pytest.param(seed, marks=pytest.mark.xfail(strict=True, raises=AssertionError,
                                                                           reason=f"seed {seed}: {finding}"))
                                  for seed, (_, _, finding) in sorted(KNOWN_FAILURES.items())])
def test_db_known_failures(server, seed):
    """Strict expected failures, each naming its finding: once the defect is fixed this XPASSes, which
    fails the suite, and the seed moves to CI_SEEDS. A failure with another cause fails for real."""
    prop, cause, _ = KNOWN_FAILURES[seed]
    failures, _ = harness.check(generate(seed), url=server, determinism=prop == "deterministic", wanted=(prop,))
    found = [f for f in failures if f.property == prop]
    other = [f.line() for f in found if not f.cause.startswith(cause)]
    if other:
        pytest.fail("a failure other than the known one: " + "; ".join(other))   # not an AssertionError
    assert found == []


#: The two crashes the seeds found, written by hand as valid Oracle (no fault at all).
_TABLE = Table(Name("table", "legacy", "tab1"), ((1, "1.00", None, None), (2, "2.50", "alpha", None)))
_SYNONYM = "CREATE SYNONYM tab1_syn FOR tab1;\n"
VALID_CRASHES = {
    "RZ-1": ("""CREATE OR REPLACE PACKAGE pkg8 AS
  g_limit NUMBER := 5;
  FUNCTION m10 (p_n IN NUMBER) RETURN NUMBER;
END pkg8;
/
CREATE OR REPLACE FUNCTION fn7 (p_n IN NUMBER) RETURN NUMBER AS
BEGIN
  RETURN p_n + pkg8.g_limit;
END fn7;
/
CREATE OR REPLACE PACKAGE BODY pkg8 AS
  FUNCTION m10 (p_n IN NUMBER) RETURN NUMBER AS
  BEGIN
    RETURN fn7(p_n);
  END m10;
END pkg8;
/
CREATE OR REPLACE FUNCTION fn9 (p_n IN NUMBER) RETURN NUMBER AS
BEGIN
  RETURN pkg8.m10(p_n);
END fn9;
/
""", "ValueError at app/orchestration/run_result.py",
     "a standalone function reads a package variable and the package body calls it (a cycle through the "
     "package); the package member that calls it is planned nowhere, and build_migration_run raises ValueError "
     "('a silent skip'): the whole run is lost"),
    "RZ-2": ("""CREATE OR REPLACE FUNCTION fn5 (p_n IN NUMBER) RETURN NUMBER AS
  v1 NUMBER;
BEGIN
  SELECT COUNT(*) INTO v1 FROM tab1_syn;
  RETURN v1;
END fn5;
/
CREATE OR REPLACE FUNCTION fn6 (p_n IN NUMBER) RETURN NUMBER AS
  v1 NUMBER;
BEGIN
  SELECT COUNT(*) INTO v1 FROM tab1_syn;
  RETURN v1 + fn5(p_n);
END fn6;
/
CREATE OR REPLACE FUNCTION fn8 (p_n IN NUMBER) RETURN NUMBER AS
BEGIN
  RETURN fn6(p_n);
END fn8;
/
""", "ValidationError at app/orchestration/run_result.py",
     "fn6 is stopped for a reason of its own and also depends on fn5, which is stopped; its caller fn8 is "
     "blocked_by fn6, which is itself blocked_by fn5; MigrationRun's validator rejects the run ('blocked_by "
     "names root causes only') and the whole run is lost"),
}


def _hand_written(code: str) -> Upload:
    return Upload(0, "mixed", (("legacy", "public"),), (_TABLE,), (), (), raw=(("05_synonyms.sql", _SYNONYM),
                                                                              ("10_code.sql", code)))


@pytest.mark.parametrize("finding", [pytest.param(key, marks=pytest.mark.xfail(strict=True, raises=AssertionError,
                                                                             reason=f"{key}: {why}"))
                                     for key, (_, _, why) in sorted(VALID_CRASHES.items())])
def test_db_valid_uploads_do_not_crash_the_run(server, finding):
    """The crashes the seeds found, in uploads with no fault at all: strict expected failures until fixed."""
    code, signature, _ = VALID_CRASHES[finding]
    record = harness.run_once(_hand_written(code), url=server)
    if record.crash is not None and not record.crash.startswith(signature):
        pytest.fail(f"{finding}: a different crash: {record.crash}")     # not an AssertionError: a real failure
    assert record.crash is None, record.crash


def _private_member_called_from_outside() -> Upload:
    """RZ-3 by hand: fn9 calls pkg4.m5, which is only in the package body (private): Oracle refuses fn9
    (PLS-00302), and it is the only fault in the upload."""
    from tests.randomised.generator import Routine, Step

    tab2 = Table(Name("table", "legacy", "tab2"), ((1, "2.00", "alpha", None), (2, "3.00", None, None)))
    m5 = Routine(Name("function", "legacy", "m5", "pkg4"), (Step("count", tab2.name),), private=True)
    m6 = Routine(Name("function", "legacy", "m6", "pkg4"), (Step("call", m5.name, bare=True),))
    fn9 = Routine(Name("function", "legacy", "fn9"),
                  (Step("call", m5.name, fault="wrong", variant="private_member"), Step("const", value=1)))
    return Upload(0, "mixed", (("legacy", "public"),), (tab2,), (),
                  (Package(Name("package", "legacy", "pkg4"), (m5, m6)), fn9))


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="RZ-3: a call from outside a package to a member that is only in the package body "
                          "(private, PLS-00302 in Oracle) is linked as a normal call, converted, deployed and "
                          "passed: a false success with recorded answers")
def test_db_a_private_member_called_from_outside_does_not_pass(server):
    upload = _private_member_called_from_outside()
    assert "function:legacy.fn9" in upload.must_not_pass()
    failures, facts = harness.check(upload, url=server, determinism=False)
    assert facts["statuses"]["function:legacy.pkg4.m6"] == "passed"        # the valid code around it passes
    assert [f for f in failures if f.property == "no_pass_with_bad_dependency"] == [], facts["statuses"]


def _trigger_before_its_view() -> Upload:
    """RZ-4 by hand (valid Oracle): pr3 writes tab1, whose trigger trg6 reads vw4; vw4 comes after pr3."""
    from tests.randomised.generator import Routine, Step

    tab1 = Table(Name("table", "legacy", "tab1"), ((1, "1.00", None, None),))
    tab2 = Table(Name("table", "legacy", "tab2"), ((1, "2.00", "alpha", None), (2, "3.00", None, None)))
    pr3 = Routine(Name("procedure", "legacy", "pr3"), (Step("const", value=5), Step("insert", tab1.name, value=1000)))
    vw4 = Routine(Name("view", "legacy", "vw4"), (Step("from", tab2.name),))
    trg6 = Routine(Name("trigger", "legacy", "trg6"), (Step("count", vw4.name), Step("set_new")), table=tab1.name,
                   timing="BEFORE", events=("INSERT",))
    return Upload(0, "mixed", (("legacy", "public"),), (tab1, tab2), (), (pr3, vw4, trg6))


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="RZ-4: run_order.in_test_order moves a trigger before the writer whose tests fire it, "
                          "but not after what the trigger itself uses; the trigger is deployed and tested before "
                          "its view exists and ends needs_human (a false failure, not a false success)")
def test_db_a_trigger_is_tested_after_what_it_uses(server):
    record = harness.run_once(_trigger_before_its_view(), url=server)
    assert record.crash is None, record.crash
    statuses = record.statuses()
    assert statuses["view:legacy.vw4"] == "passed"
    if statuses["trigger:legacy.trg6"] != "passed":
        reason = next(o.reason for o in record.run.objects if o.object_id == "trigger:legacy.trg6")
        test = record.run.outcome("trigger:legacy.trg6").repair.last_validation.tests[0]
        assert "does not exist" in (test.target.error.message if test.target.error else ""), reason
    assert statuses["trigger:legacy.trg6"] == "passed"
    assert statuses["procedure:legacy.pr3"] == "passed"


def test_db_the_ci_seeds_exercise_passes_and_stops(server):
    """The properties are not vacuous: clean objects pass, and objects that must not pass were reached."""
    passed = stopped = 0
    for seed in CI_SEEDS[:4]:
        _, facts = harness.check(generate(seed), url=server, determinism=False)
        bad = facts["must_not_pass"]
        passed += sum(s == "passed" for o, s in facts["statuses"].items() if o not in bad)
        stopped += sum(o in bad for o in facts["statuses"])
    assert passed >= 20 and stopped >= 1
