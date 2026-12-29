"""Randomised (property-based) tests of the pipeline on generated uploads (tests/randomised/).

The generator and the property checks are tested here without a database; then a small fixed set
of seeds runs through the real pipeline on throwaway databases (PV_TEST_ADMIN_URL) and every
property must hold. Seeds that break a property because of a known, unfixed defect are strict
expected failures that name the finding (docs/randomised-testing.md): if the defect is fixed, the
test fails until the seed moves to CI_SEEDS. Larger runs: scripts/fuzz_pipeline.py --seeds 1..N.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from tests.randomised import harness
from tests.randomised.generator import ENDINGS, VARIANTS, Name, Package, Table, Upload, generate

BACKEND = Path(__file__).resolve().parents[1]
#: Seeds every CI run checks; every property holds for them on this code. 19 and 53 have OPEN ... FOR '...';
#: 80, 117 and 144 have callers, and writers of a trigger's table, that only transitive blocking stops.
CI_SEEDS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 19, 53, 80, 117, 144)
#: Seeds run in two processes with different hash seeds.
HASH_SEEDS_CHECKED = (3, 19, 22, 144)


class KnownDefect(Exception):
    """A documented defect was seen again, recognised by its own signature. The strict xfails expect only
    this, so any other failure (an assertion, another crash) is a real failure."""


#: Seeds that break a property because of a known defect: seed -> (property, text its cause must contain,
#: finding). docs/randomised-testing.md lists every seed of each finding.
KNOWN_FAILURES = {
    15: ("no_pass_with_bad_dependency", "open_for_string (transitive, ",
         "RZ-4: a trigger is tested before the function it uses is even attempted, so it is not blocked when "
         "that function ends needs_human, and passes on what the target already holds"),
    20: ("no_crash", "blocked_by names root causes only",
         "RZ-2: an object stopped for a reason of its own that also uses a stopped object leaves its caller "
         "blocked_by a non-root; MigrationRun's validator raises and the whole run is lost"),
    26: ("no_crash", "a silent skip",
         "RZ-1: a function in a dependency cycle with a package makes the package members that use it a silent "
         "skip; build_migration_run raises ValueError and the whole run is lost"),
    93: ("no_pass_with_bad_dependency", "private_member (own, function)",
         "RZ-3: a call from outside a package to a private member (body only) passes"),
}


def known(finding: str):
    return pytest.mark.xfail(strict=True, raises=KnownDefect, reason=finding)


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


# --------------------------------------------------------------------------- the order of independent objects

#: Many objects no other object orders: 12 tables, 12 functions, and 12 views that all read tab_00.
INDEPENDENT = "".join(
    [f"CREATE TABLE tab_{i:02} (id NUMBER(6) PRIMARY KEY);\n" for i in range(12)]
    + [f"CREATE OR REPLACE VIEW vw_{i:02} AS SELECT id FROM tab_00;\n" for i in range(12)]
    + [f"CREATE OR REPLACE FUNCTION fn_{i:02} (p_n IN NUMBER) RETURN NUMBER AS\nBEGIN\n  RETURN p_n;\nEND fn_{i:02};\n/\n"
       for i in range(12)])
ORDER_HASH_SEEDS = ("0", "1", "2", "3", "12345")


def test_independent_objects_have_one_order_under_every_hash_seed():
    """The dependency order itself, read in fresh interpreters: what comes first when nothing decides must not
    come from the order of a set of strings. The properties cannot see this (no result changes on the CI seeds)."""
    script = ("import json, sys; from app.contracts import SourceFile; from app.orchestration.pipeline import analyse\n"
              "from tests.randomised.generator import generate; from app.schema.active import schema_map_in_use\n"
              "orders = [analyse([SourceFile.of('a.sql', sys.stdin.read())]).graph.execution_order]\n"
              "for seed in (3, 19, 144):\n"
              "    upload = generate(seed)\n"
              "    with schema_map_in_use(upload.map):\n"
              "        orders.append(analyse(upload.sources()).graph.execution_order)\n"
              "print(json.dumps(orders))")
    results = {}
    for hash_seed in ORDER_HASH_SEEDS:
        env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PV_ENV": "development"}
        out = subprocess.run([sys.executable, "-c", script], cwd=BACKEND, env=env, input=INDEPENDENT,
                             capture_output=True, text=True, timeout=120)
        assert out.returncode == 0, out.stderr[-2000:]
        results[hash_seed] = json.loads(out.stdout.splitlines()[-1])
    assert all(orders == results["0"] for orders in results.values()), results
    # ... and it is the documented one: by name, first what uses nothing, then what became ready
    order = results["0"][0]
    ready = sorted([f"table:legacy.tab_{i:02}" for i in range(12)] + [f"function:legacy.fn_{i:02}" for i in range(12)])
    assert order == ready + [f"view:legacy.vw_{i:02}" for i in range(12)]


# --------------------------------------------------------------------------- routine endings (off until #68)


def _as_named(text: str) -> str:
    """The code without its layout and without the name after a routine's END."""
    return re.sub(r"\b(END) (?!pkg)[a-z]+\d+;", r"\1;", " ".join(text.split()), flags=re.I)


def test_the_seeds_mean_what_they_meant_when_the_findings_were_written():
    """Seeds 1 to 560, byte for byte. If the generator must change, rerun the seeds and update the findings."""
    files = [generate(seed).files() for seed in range(1, 561)]
    assert hashlib.sha256(json.dumps(files).encode()).hexdigest() == \
        "c33f7fb4d6482494312d5b5f6e636ff7085c985ef5d6ebda44ca946316e9e90f"


def test_routine_endings_change_only_how_a_routine_is_written():
    """Every way of ENDINGS, for standalone routines, members and triggers, is the same code to Oracle: only
    line breaks and the optional name after END differ, and every block still has its END."""
    seen = set()
    for seed in range(1, 201):
        plain, ended = generate(seed), generate(seed, routine_endings=True)
        assert digest(ended) == digest(generate(seed, routine_endings=True))
        assert ended.uploaded() == plain.uploaded() and ended.must_not_pass() == plain.must_not_pass()
        for (name, before), (other, after) in zip(plain.files(), ended.files(), strict=True):
            assert name == other and _as_named(before) == _as_named(after)
            assert "--" not in after                      # a line comment would swallow the rest of one line
            assert len(re.findall(r"\bBEGIN\b", after, re.I)) == len(re.findall(r"\bBEGIN\b", before, re.I))
        for r in ended.routines():
            if r.name.kind == "view":
                continue
            seen.add((r.name.kind, r.name.package is not None, r.ending))
            tail = r"END;" if r.ending.endswith("plain") else rf"END {r.name.name};"
            text = "\n".join(text for _, text in ended.files())
            if r.ending.startswith("one_line"):
                assert re.search(rf"^.*\b{r.name.kind} (?:\w+\.)?{r.name.name}\b.*\bBEGIN\b.*{tail}$", text, re.I | re.M), r
    kinds = {("function", False), ("function", True), ("procedure", False), ("procedure", True), ("trigger", False)}
    assert seen == {(*kind, ending) for kind in kinds for ending in ENDINGS}


@known("OC-33: a package member closed by a plain END; or written on one line is lost with no finding (#68)")
def test_the_real_analysis_finds_routines_however_they_end():
    """Strict: fails once #68 is merged; then follow docs/randomised-testing.md, "After #68 is merged"."""
    from app.orchestration.pipeline import analyse
    from app.schema.active import schema_map_in_use

    lost = {}
    for seed in CI_SEEDS:
        upload = generate(seed, routine_endings=True)
        with schema_map_in_use(upload.map):
            found = {o.object_id for o in analyse(upload.sources()).objects}
        wanted = {n.object_id for n in upload.uploaded()}
        assert found <= wanted
        package_members = {r.name.object_id for r in upload.routines() if r.name.package}
        assert wanted - found <= package_members, "something other than a package member is lost"
        if wanted != found:
            lost[seed] = sorted(wanted - found)
    if lost:
        raise KnownDefect(str(lost))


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
    assert [f.property for f in failures] == ["no_crash", "every_object_reported", "no_pass_with_bad_dependency",
                                              "deterministic", "deterministic"]
    assert failures[2].object_id == bad and failures[2].seed == 25


def test_a_converter_exception_is_a_failure_of_no_crash(monkeypatch):
    """The converter turns its own exceptions into a converter_error, which must not look like a refusal."""
    from types import SimpleNamespace

    from app.contracts import FailureCategory

    upload = generate(9)
    outcomes = [_Outcome(n.object_id, "passed") for n in upload.uploaded()]
    outcomes[0].status, outcomes[0].repair = type(outcomes[0].status)("needs_human"), SimpleNamespace(
        category=FailureCategory.CONVERTER_ERROR, last_validation=None)
    monkeypatch.setattr(harness, "run_once", lambda *a, **k: harness.RunRecord(run=_Run(outcomes)))
    failures, _ = harness.check(upload)
    assert [(f.property, f.cause) for f in failures] == [("no_crash", "the converter raised")]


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


@functools.lru_cache(maxsize=None)
def _checked(seed: int) -> tuple:
    """check() of a seed, once per test process (the coverage test reads the same results)."""
    return harness.check(generate(seed), url=harness.admin_url())


@pytest.mark.parametrize("seed", CI_SEEDS)
def test_db_every_property_holds_for_the_ci_seeds(server, seed):
    failures, facts = _checked(seed)
    assert failures == [], "\n".join(f.line() for f in failures)
    assert facts["run_status"] == "completed"


def test_db_the_ci_seeds_pass_and_stop_code_objects(server):
    """The properties are not vacuous: fault-free code of every kind passes (tables and sequences do not
    count), nearly all of it does, and objects that must not pass were there to stop."""
    clean, passed, bad = Counter(), Counter(), 0
    for seed in CI_SEEDS:
        _, facts = _checked(seed)
        for object_id, status in facts["statuses"].items():
            kind = object_id.split(":")[0]
            if kind not in ("function", "procedure", "view", "trigger"):
                continue
            if object_id in facts["must_not_pass"]:
                bad += 1
                continue
            clean[kind] += 1
            passed[kind] += status == "passed"
    assert set(clean) == {"function", "procedure", "view", "trigger"} and all(passed[k] >= 1 for k in clean), passed
    assert sum(passed.values()) >= 0.95 * sum(clean.values()), (passed, clean)
    assert bad >= 20


def test_db_the_result_does_not_depend_on_the_hash_seed(server):
    """Whole runs in two interpreters with different PYTHONHASHSEED give the same result: one process uses
    one order for a set of strings, so repeating a run inside it cannot see a dependence on that order."""
    script = ("import json, sys; from tests.randomised import harness; from tests.randomised.generator import generate\n"
              "records = {s: harness.run_once(generate(int(s))) for s in sys.argv[1:]}\n"
              "print(json.dumps({s: r.crash or harness.normalised(r.run) for s, r in records.items()}))")
    results = []
    for hash_seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PV_ENV": "development", "PV_TEST_ADMIN_URL": server}
        out = subprocess.run([sys.executable, "-c", script, *map(str, HASH_SEEDS_CHECKED)], cwd=BACKEND, env=env,
                             capture_output=True, text=True, timeout=600)
        assert out.returncode == 0, out.stderr[-2000:]
        results.append(json.loads(out.stdout.splitlines()[-1]))
    one, two = results
    for seed in one:
        assert one[seed].startswith("{"), f"seed {seed}: {one[seed]}"
        assert one[seed] == two[seed], f"seed {seed} differs at {harness.first_difference(one[seed], two[seed])}"


@pytest.mark.parametrize("seed", [pytest.param(seed, marks=known(f"seed {seed}: {finding}"))
                                  for seed, (_, _, finding) in sorted(KNOWN_FAILURES.items())])
def test_db_known_failures(server, seed):
    """Strict expected failures, each naming its finding: once the defect is fixed this XPASSes, which
    fails the suite, and the seed moves to CI_SEEDS. Any failure with another cause fails for real."""
    prop, signature, finding = KNOWN_FAILURES[seed]
    failures, _ = _checked(seed)
    other = [f.line() for f in failures if f.property != prop or signature not in f.cause]
    assert other == [], "a failure other than the known one"
    if failures:
        raise KnownDefect(finding)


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
""", "a silent skip",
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
""", "blocked_by names root causes only",
     "fn6 is stopped for a reason of its own and also depends on fn5, which is stopped; its caller fn8 is "
     "blocked_by fn6, which is itself blocked_by fn5; MigrationRun's validator rejects the run ('blocked_by "
     "names root causes only') and the whole run is lost"),
}


def _hand_written(code: str) -> Upload:
    return Upload(0, "mixed", (("legacy", "public"),), (_TABLE,), (), (), raw=(("05_synonyms.sql", _SYNONYM),
                                                                              ("10_code.sql", code)))


@pytest.mark.parametrize("finding", [pytest.param(key, marks=known(f"{key}: {why}"))
                                     for key, (_, _, why) in sorted(VALID_CRASHES.items())])
def test_db_valid_uploads_do_not_crash_the_run(server, finding):
    """The crashes the seeds found, in uploads with no fault at all: strict expected failures until fixed."""
    code, signature, why = VALID_CRASHES[finding]
    record = harness.run_once(_hand_written(code), url=server)
    if record.crash is not None and signature in record.crash:
        raise KnownDefect(why)
    assert record.crash is None, f"a crash other than the known one: {record.crash}"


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


@known("RZ-3: a call from outside a package to a member that is only in the package body (private, PLS-00302 in "
       "Oracle) is linked as a normal call, converted, deployed and passed: a false success")
def test_db_a_private_member_called_from_outside_does_not_pass(server):
    upload = _private_member_called_from_outside()
    failures, facts = harness.check(upload, url=server, determinism=False)
    statuses = facts["statuses"]
    assert statuses.get("function:legacy.pkg4.m6") == "passed", facts     # the valid code around it passes
    assert [f.line() for f in failures if f.cause != "private_member (own, function)"] == []
    if statuses["function:legacy.fn9"] == "passed":
        raise KnownDefect("fn9 passed")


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


@known("RZ-4: run_order.in_test_order moves a trigger before the writer whose tests fire it, but not after what "
       "the trigger itself uses; it is tested before its view exists and ends needs_human (a false failure)")
def test_db_a_trigger_is_tested_after_what_it_uses(server):
    record = harness.run_once(_trigger_before_its_view(), url=server)
    assert record.crash is None, record.crash
    statuses = record.statuses()
    assert statuses["view:legacy.vw4"] == "passed", statuses
    if statuses["trigger:legacy.trg6"] == "needs_human":
        test = record.run.outcome("trigger:legacy.trg6").repair.last_validation.tests[0]
        if test.target.error is not None and 'relation "vw4" does not exist' in test.target.error.message:
            raise KnownDefect(test.target.error.message)
    assert statuses["trigger:legacy.trg6"] == statuses["procedure:legacy.pr3"] == "passed", statuses


def _trigger_before_its_faulty_function() -> Upload:
    """RZ-4's false success by hand: tab1's trigger trg6 uses fn5, which has dynamic SQL and needs a human;
    pr3 writes tab1, so trg6 is moved before pr3, and before fn5."""
    from tests.randomised.generator import Routine, Step

    tab1 = Table(Name("table", "legacy", "tab1"), ((1, "1.00", None, None),))
    tab2 = Table(Name("table", "legacy", "tab2"), ((1, "2.00", "alpha", None), (2, "3.00", None, None)))
    vw4 = Routine(Name("view", "legacy", "vw4"), (Step("from", tab2.name),))
    fn5 = Routine(Name("function", "legacy", "fn5"),
                  (Step("dyn_select", tab2.name, fault="unchecked", variant="execute_immediate"),
                   Step("count", vw4.name)))
    trg6 = Routine(Name("trigger", "legacy", "trg6"), (Step("call", fn5.name), Step("set_new")), table=tab1.name,
                   timing="BEFORE", events=("INSERT",))
    pr3 = Routine(Name("procedure", "legacy", "pr3"), (Step("const", value=5), Step("insert", tab1.name, value=1000)))
    return Upload(0, "mixed", (("legacy", "public"),), (tab1, tab2), (), (vw4, fn5, trg6, pr3))


@known("RZ-4: a trigger tested before the function it uses was attempted is not blocked by it: where the target "
       "still holds an earlier version of the function, the trigger and the writers of its table pass although "
       "the function ends needs_human (a false success)")
def test_db_a_trigger_does_not_pass_before_the_function_it_uses_was_judged(server):
    failures, facts = harness.check(_trigger_before_its_faulty_function(), url=server, determinism=False)
    statuses = facts["statuses"]
    assert statuses.get("function:legacy.fn5") == "needs_human", facts
    assert [f.line() for f in failures if not f.cause.startswith("execute_immediate (transitive, ")] == []
    if statuses["trigger:legacy.trg6"] == "passed":
        raise KnownDefect("trg6 passed")
    assert failures == []
