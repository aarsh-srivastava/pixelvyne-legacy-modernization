"""Contract 0.8 review fixes (24-25 Nov): blocked_by names real root causes only.

R1: a root must be discovered, never the object itself, never unresolved outside the readiness
report, and must have ended needs_human or error (or be a readiness root). A not_converted
object never reached the converter, so it has no Gemini calls.
P1: an object the readiness report stops names exactly its readiness entry's roots, in every
run status. Q1: an object that is itself blocked is never a root, even a readiness-stopped one.

Each test failed before the fix in contracts/pipeline.py. The runs for P1 and Q1 are built with
this PR's builders (parser, readiness report, build_migration_run); the M1 PR adds the same
checks on runs the engine writes.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.contracts import (
    MigrationOptions,
    MigrationRun,
    ObjectOutcome,
    RunMetrics,
    RunStatus,
    SchemaMigrationResult,
    SourceFile,
    TargetEnvironment,
)
from app.orchestration.readiness import build_readiness, build_tickets
from app.orchestration.run_result import build_migration_run, routes_for
from app.parsers.dependency_analyzer import analyze_dependencies
from app.parsers.oracle_parser import parse_sources_detailed
from app.parsers.references import references_by_line
from app.validation.golden_tests import golden_tests_for
from tests.contract_fakes import FakeSchemaMigrator

FIXTURE = Path(__file__).parent / "fixtures" / "migration_run_sample.json"
TABLE = "CREATE TABLE t (id NUMBER PRIMARY KEY, v NUMBER);\n"
NOT_SELECTED = "Not converted: not selected for this run."


def _proc(name: str, body: str) -> str:
    return f"CREATE OR REPLACE PROCEDURE {name} IS\n  x NUMBER;\nBEGIN\n  {body}\nEND {name};\n/\n"


def _p(name: str) -> str:
    return f"procedure:legacy.{name}"


def _with_metrics(data: dict) -> dict:
    objs = [ObjectOutcome.model_validate(o) for o in data["objects"]]
    schema = SchemaMigrationResult.model_validate(data["schema_result"])
    data["metrics"] = json.loads(RunMetrics.of(objs, schema, len(data["discovered"])).model_dump_json())
    return data


def _run_with(mutate) -> dict:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    mutate(data)
    return _with_metrics(data)


def _block(data, object_id, roots):
    outcome = next(o for o in data["objects"] if o["object_id"] == object_id)
    outcome.update(status="not_converted", repair=None, blocked_by=roots, category=None,
                   reason="Not attempted: depends on another object.")


def _built_run(files: dict[str, str], *, missing: set[str] | None = None) -> MigrationRun:
    """A run from this PR's builders. Nothing is converted: an object the readiness report stops
    is not_converted with its readiness roots, every other routine is left out of the run."""
    sources = [SourceFile.of(name, text) for name, text in sorted(files.items())]
    parsed = parse_sources_detailed({s.name: s.text for s in sources})
    objects = parsed.objects
    graph = analyze_dependencies(objects)
    references = references_by_line(objects, graph, parsed.locations, parsed.declared_names)
    readiness = build_readiness(objects, routes_for(objects), graph, references, parsed.locations)
    env = TargetEnvironment(oracle_dsn="recorded-answers", oracle_user="legacy", oracle_password="not-used",
                            deployer_url="postgresql://d@localhost/t", runner_url="postgresql://r@localhost/t",
                            database_name="t")
    problems = [f"Target schema not ready: {', '.join(sorted(missing))} missing."] if missing else []
    schema = FakeSchemaMigrator(missing=missing, problems=problems).migrate(
        sources, env, expected_tables=[o.object_id for o in objects if o.type.value == "table"],
        expected_sequences=[o.object_id for o in objects if o.type.value == "sequence"])
    entries = {e.object_id: e for e in readiness.objects}
    routines = [o.object_id for o in objects if o.type.value != "table"]
    blocked_by = {i: entries[i].blocked_by for i in routines if not entries[i].can_proceed}
    not_converted = {i: (f"Not converted: depends on {', '.join(blocked_by[i])}." if i in blocked_by
                         else NOT_SELECTED) for i in routines}
    now = datetime(2026, 11, 25, tzinfo=timezone.utc)
    return build_migration_run(
        run_id="review-p1-q1", started_at=now, finished_at=now, engine="test", stand_in=True,
        oracle_answers="recorded", options=MigrationOptions(), sources=sources, objects=objects,
        schema_result=schema, repairs={}, not_converted=not_converted, blocked_by=blocked_by,
        problems=list(schema.problems), status=RunStatus.COMPLETED if schema.ok else RunStatus.NOT_RUN,
        readiness=readiness,
        make_tickets=lambda outcomes: build_tickets(
            run_id="review-p1-q1", outcomes=outcomes, objects=objects, readiness=readiness, graph=graph,
            references=references, tests_for=golden_tests_for, gemini=False))


# --- R1: blocked_by names a real root -----------------------------------------------------------

@pytest.mark.parametrize(("roots", "message"), [
    (["function:legacy.get_emp_grade"], "which ended passed"),               # the root passed
    (["function:legacy.top_earners"], "cannot block itself"),                 # itself
    (["procedure:legacy.ghost"], "which was not discovered"),                 # never discovered
    (["unresolved:legacy.ghost"], "only the readiness report blocks on an unresolved"),
])
def test_r1_blocked_by_must_name_a_real_root(roots, message):
    data = _run_with(lambda d: _block(d, "function:legacy.top_earners", roots))
    with pytest.raises(ValueError, match=message):
        MigrationRun.model_validate(data)


def test_r1_a_root_is_never_itself_blocked_and_real_roots_are_accepted():
    def chain(data):
        _block(data, "function:legacy.top_earners", ["function:legacy.get_emp_grade"])
        _block(data, "function:legacy.get_emp_grade", ["view:legacy.org_chart"])   # org_chart: needs_human
    with pytest.raises(ValueError, match="which ended not_converted: .*blocked_by names root causes"):
        MigrationRun.model_validate(_run_with(chain))

    def real_root(data):
        _block(data, "function:legacy.get_emp_grade", ["view:legacy.org_chart"])
        next(t for t in data["tickets"] if t["object_id"] == "view:legacy.org_chart")["blocks"] = [
            "function:legacy.get_emp_grade"]
    good = _run_with(real_root)
    assert MigrationRun.model_validate(good).outcome("function:legacy.get_emp_grade").blocked_by == [
        "view:legacy.org_chart"]
    MigrationRun.model_validate(json.loads(FIXTURE.read_text(encoding="utf-8")))   # the fixture stays valid


def test_r1_a_not_converted_object_has_no_gemini_calls():
    call = dict(model="gemini-x", attempt=1, elapsed_ms=10, outcome="ok", timeout_s=30, prompt_chars=10,
                response_chars=5, cache="stored")
    with pytest.raises(ValueError, match="never reached the converter: it has no Gemini calls"):
        ObjectOutcome(object_id="view:legacy.org_chart", type="view", route="gemini", status="not_converted",
                      reason="Not attempted: depends on procedure:legacy.calc_bonus (needs_human).",
                      blocked_by=["procedure:legacy.calc_bonus"], gemini_calls=[call])


# --- P1: a readiness-stopped object names only its readiness entry's roots, in any run status ------

P1_FILES = {"t.sql": TABLE, "m.sql": _proc("m", "SELECT COUNT(*) INTO x FROM ghost;"),
            "u.sql": _proc("u", "SELECT COUNT(*) INTO x FROM t;")}


@pytest.mark.parametrize("extra", ["unresolved:legacy.unrelated", "procedure:legacy.u"])
def test_p1_a_readiness_stopped_object_cannot_gain_an_unrelated_root(extra):
    completed = _built_run(P1_FILES)
    not_run = _built_run(P1_FILES, missing={"table:legacy.t"})
    assert completed.status is RunStatus.COMPLETED and not_run.status is RunStatus.NOT_RUN
    assert completed.outcome(_p("m")).blocked_by == ["unresolved:legacy.ghost"]
    for run, message in ((completed, "blocked_by must be the readiness report's"),
                         (not_run, "which its readiness entry does not name")):
        data = json.loads(run.model_dump_json())
        m = next(o for o in data["objects"] if o["object_id"] == _p("m"))
        m["blocked_by"] = sorted({*m["blocked_by"], extra})
        with pytest.raises(ValueError, match=message):
            MigrationRun.model_validate(_with_metrics(data))
    for run in (completed, not_run):                                       # as built: valid
        MigrationRun.model_validate(json.loads(run.model_dump_json()))


# --- Q1: an object that is itself blocked is never a root, even a readiness-stopped one -----------

def test_q1_a_readiness_link_in_a_chain_is_never_a_root():
    """b stops on an unresolved reference; a calls b (stopped, blocked by b); c and d may not name a."""
    files = {"t.sql": TABLE, "b.sql": _proc("b", "SELECT COUNT(*) INTO x FROM ghost;"), "a.sql": _proc("a", "b;"),
             "c.sql": _proc("c", "SELECT COUNT(*) INTO x FROM t;"), "d.sql": _proc("d", "a;")}
    run = _built_run(files)
    entry = {e.object_id: e for e in run.readiness.objects}
    assert entry[_p("a")].blocked_by == [_p("b")]
    assert entry[_p("d")].blocked_by == [_p("b")]                          # readiness names the root

    def c_names_a(data):
        _block(data, _p("c"), [_p("a")])

    def d_names_a(data):
        next(o for o in data["readiness"]["objects"] if o["object_id"] == _p("d"))["blocked_by"] = [_p("a")]
        next(o for o in data["objects"] if o["object_id"] == _p("d"))["blocked_by"] = [_p("a")]

    for mutate in (c_names_a, d_names_a):
        data = json.loads(run.model_dump_json())
        mutate(data)
        with pytest.raises(ValueError, match="procedure:legacy.a, which is itself blocked by procedure:legacy.b"):
            MigrationRun.model_validate(_with_metrics(data))
    MigrationRun.model_validate(json.loads(run.model_dump_json()))         # as built: valid
