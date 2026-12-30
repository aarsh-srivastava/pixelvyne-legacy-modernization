"""PipelineEngine.run_migration (M1 step A), with a fake converter and validation. No database.

The integration side (the real converter and deployer on PostgreSQL, Oracle's recorded
answers) is test_prepared_target.py's fixture test: the engine reproduces the committed run.
"""

from __future__ import annotations

import contextlib
import random
from pathlib import Path

import pytest

from app.contracts import (
    ConversionResult,
    ConversionTool,
    ExecutionResult,
    MigrationEngine,
    MigrationInputError,
    MigrationOptions,
    ObjectStatus,
    RunStatus,
    SourceFile,
    Stage,
    TargetEnvironment,
    TestCase,
    TestOutcome,
    TestStatus,
    ValidationResult,
    ValidationStatus,
)
from app.orchestration.pipeline import GeminiBudget, GeminiBudgetExhausted, PipelineEngine, plan_order
from app.orchestration.stages import ObjectStages
from tests.contract_fakes import FakeSchemaMigrator

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = {p.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "samples" / "oracle").glob("*.sql"))}
SECRETS = ("sentinel-oracle-pw", "sentinel-deployer-pw", "sentinel-runner-pw", "sentinel-redis-pw")
ENV = TargetEnvironment(
    oracle_dsn="db:1521/FREEPDB1", oracle_user="legacy", oracle_password=SECRETS[0],
    deployer_url=f"postgresql://pv_deployer:{SECRETS[1]}@db:5432/target",
    runner_url=f"postgresql://pv_runner:{SECRETS[2]}@db:5432/target", database_name="target",
    redis_url=f"redis://:{SECRETS[3]}@cache:6379/0")
CALC_BONUS, APPLY_RAISE, ORG_CHART = "procedure:legacy.calc_bonus", "procedure:legacy.apply_raise", "view:legacy.org_chart"


def sources(files: dict[str, str] = SAMPLE) -> list[SourceFile]:
    return [SourceFile.of(name, text) for name, text in files.items()]


def one_test(object_id: str, with_edge_cases: bool = False) -> list[TestCase]:
    return [TestCase(test_id=f"t-{object_id.split('.')[-1]}", object_id=object_id, description="fake")]


class FakeStages:
    """A stages factory: converts everything, fails the tests of ``fail``, raises an engine
    error for ``boom``, and records in ``violations`` any object in ``forbid`` it is asked to
    convert. (The engine turns exceptions into error outcomes, so a forbidden call must be
    recorded, not raised, for the test to see it.)"""

    def __init__(self, fail=(), forbid=(), boom=()):
        self.fail, self.forbid, self.boom = set(fail), set(forbid), set(boom)
        self.converted: list[str] = []
        self.violations: list[str] = []
        self.llm = "not opened"

    @contextlib.contextmanager
    def __call__(self, env, objects, options, llm):
        self.llm = llm
        yield ObjectStages(converter=self, validate=self.validate, oracle_answers="recorded", stand_in=True)

    def convert(self, obj, feedback=None, *, context=None, run_id=None):
        if obj.object_id in self.forbid:
            self.violations.append(obj.object_id)
        if obj.object_id in self.boom:
            raise RuntimeError("the converter crashed")
        self.converted.append(obj.object_id)
        return ConversionResult(object_id=obj.object_id, version=1, tool=ConversionTool.MANUAL,
                                target_code="-- converted", compiled_ok=True)

    def validate(self, obj, cases, version):
        status = TestStatus.FAILED if obj.object_id in self.fail else TestStatus.PASSED
        tests = [TestOutcome(test_id=c.test_id, status=status, source=ExecutionResult(engine="oracle", test_id=c.test_id),
                             target=ExecutionResult(engine="postgres", test_id=c.test_id)) for c in cases]
        failed = sum(t.status is TestStatus.FAILED for t in tests)
        return ValidationResult(object_id=obj.object_id, conversion_version=version, tests=tests,
                                passed=len(tests) - failed, failed=failed,
                                status=ValidationStatus.REQUIRES_REPAIR if failed else ValidationStatus.PASSED)


def engine(stages=None, **kwargs) -> PipelineEngine:
    kwargs.setdefault("tests_for", one_test)
    kwargs.setdefault("redis_check", lambda url: None)
    kwargs.setdefault("gemini_configured", lambda: True)
    return PipelineEngine(stages or FakeStages(), oracle_answers="recorded", **kwargs)


def run(files=SAMPLE, options=None, stages=None, schema=None, **kwargs):
    return engine(stages, **kwargs).run_migration(sources(files), options or MigrationOptions(), ENV,
                                                  schema=schema or FakeSchemaMigrator(), run_id="t1")


def statuses(result) -> dict[str, str]:
    return {o.object_id: o.status.value for o in result.objects}


# --- the whole run --------------------------------------------------------------------------


def test_the_engine_is_a_migration_engine():
    assert isinstance(PipelineEngine(), MigrationEngine)


def test_every_sample_object_ends_with_exactly_one_status():
    stages = FakeStages()
    result = run(stages=stages)
    assert result.status is RunStatus.COMPLETED and len(result.objects) == len(result.discovered) == 16
    assert statuses(result)["package:legacy.payroll_pkg"] == "not_converted"
    assert {s for i, s in statuses(result).items() if i != "package:legacy.payroll_pkg"} == {"passed"}
    assert sorted(stages.converted) == sorted(o.object_id for o in result.objects
                                              if o.route.value not in ("schema", "none"))
    assert result.readiness.cannot_proceed == [] and result.tickets == []
    assert result.oracle_answers == "recorded" and result.stand_in


def test_a_failing_object_needs_a_human_and_gets_a_ticket():
    result = run(stages=FakeStages(fail={CALC_BONUS}))
    assert statuses(result)[CALC_BONUS] == "needs_human"
    assert [t.object_id for t in result.tickets] == [CALC_BONUS]
    assert result.tickets[0].evidence.failing_tests == ["t-calc_bonus"]
    # apply_raise does not depend on calc_bonus, so it carries on (G5 blocks dependents only).
    assert statuses(result)[APPLY_RAISE] == "passed"


def _fn(name: str, body: str = "RETURN 1;") -> str:
    return f"CREATE OR REPLACE FUNCTION {name} RETURN NUMBER IS\nBEGIN\n  {body}\nEND {name};\n/\n"


def test_the_plan_places_untested_objects_after_what_they_need():
    from app.parsers.dependency_analyzer import analyze_dependencies
    from app.parsers.oracle_parser import parse_sources

    # f is tested and g (untested) calls it; h is untested and k (tested) calls it.
    objects = parse_sources({"f.sql": _fn("f"), "g.sql": _fn("g", "RETURN f();"), "h.sql": _fn("h"),
                             "k.sql": _fn("k", "RETURN h();")})
    tested = {"function:legacy.f", "function:legacy.k"}
    plan = [o.object_id for o in plan_order(objects, analyze_dependencies(objects),
                                            lambda i: one_test(i) if i in tested else [])]
    assert sorted(plan) == ["function:legacy.f", "function:legacy.g", "function:legacy.h", "function:legacy.k"]
    assert plan.index("function:legacy.f") < plan.index("function:legacy.g")
    assert plan.index("function:legacy.h") < plan.index("function:legacy.k")


def test_objects_in_a_cycle_are_planned_too():
    # The analyser leaves cycle members out of its execution order; the plan must not (A17).
    from app.parsers.dependency_analyzer import analyze_dependencies
    from app.parsers.oracle_parser import parse_sources

    cyc = "CREATE OR REPLACE PROCEDURE {n} IS\nBEGIN\n  {b}\nEND {n};\n/\n"
    objects = parse_sources({"a.sql": cyc.format(n="a", b="b;"), "b.sql": cyc.format(n="b", b="a;"),
                             "c.sql": cyc.format(n="c", b="NULL;")})
    graph = analyze_dependencies(objects)
    assert graph.cycles and "procedure:legacy.a" not in graph.execution_order
    for tests_for in (one_test, lambda object_id: []):
        plan = [o.object_id for o in plan_order(objects, graph, tests_for)]
        assert sorted(plan) == ["procedure:legacy.a", "procedure:legacy.b", "procedure:legacy.c"]


def test_the_sample_plan_is_run_repair_order():
    from app.orchestration.run_order import in_test_order
    from app.parsers.dependency_analyzer import analyze_dependencies
    from app.parsers.oracle_parser import parse_sources
    from app.validation.golden_tests import golden_tests_for

    objects = parse_sources(SAMPLE)
    assert plan_order(objects, analyze_dependencies(objects), golden_tests_for) == \
        in_test_order(objects, golden_tests_for)


def test_edge_cases_reach_the_tests_only_when_asked():
    asked = set()

    def tests_for(object_id, with_edge_cases=False):
        asked.add(with_edge_cases)
        return one_test(object_id)

    run(tests_for=tests_for)
    assert asked == {False}
    run(options=MigrationOptions(with_edge_cases=True), tests_for=tests_for)
    assert asked == {False, True}


def test_objects_without_tests_end_passed_needs_review():
    result = run(tests_for=lambda object_id, edge=False: [])
    outcome = result.outcome(CALC_BONUS)
    assert outcome.status is ObjectStatus.PASSED_NEEDS_REVIEW and not outcome.validated


# --- input (G1) -------------------------------------------------------------------------------


def test_unusable_input_raises_and_converts_nothing():
    stages = FakeStages()
    with pytest.raises(MigrationInputError, match="no sources"):
        engine(stages).run_migration([], MigrationOptions(), ENV, schema=FakeSchemaMigrator())
    with pytest.raises(MigrationInputError, match="source names must be unique: a.sql"):
        engine(stages).run_migration([SourceFile.of("a.sql", "x"), SourceFile.of("a.sql", "y")], MigrationOptions(),
                                     ENV, schema=FakeSchemaMigrator())
    forged = SourceFile.model_construct(name="a.sql", text="CREATE TABLE t (id NUMBER);", sha256="0" * 64)
    with pytest.raises(MigrationInputError, match="sha256 does not match the text of a.sql"):
        engine(stages).run_migration([forged], MigrationOptions(), ENV, schema=FakeSchemaMigrator())
    twice = {**SAMPLE, "99_again.sql": SAMPLE["04_functions.sql"]}
    with pytest.raises(MigrationInputError, match="Duplicate definitions"):
        run(twice, stages=stages)
    with pytest.raises(MigrationInputError, match="Schemas PixelVyne cannot tell apart"):
        run({**SAMPLE, "hr.sql": 'CREATE TABLE "legacy".x (id NUMBER);\n'}, stages=stages)
    assert stages.converted == [] and stages.llm == "not opened"


# --- the schema check --------------------------------------------------------------------------


def test_a_target_that_is_not_ready_gives_a_not_run_run_with_its_readiness_report():
    stages = FakeStages()
    result = run(stages=stages, schema=FakeSchemaMigrator(missing={"table:legacy.employees"}))
    assert result.status is RunStatus.NOT_RUN and stages.converted == [] and stages.llm == "not opened"
    assert result.problems == ["table:legacy.employees is missing: missing (FakeSchemaMigrator)"]
    assert {o.status for o in result.objects if o.route.value != "schema"} == {ObjectStatus.NOT_CONVERTED}
    assert len(result.readiness.objects) == 16


class EmptySchemaMigrator(FakeSchemaMigrator):
    def migrate(self, sources, env, *, expected_tables, expected_sequences):
        return super().migrate(sources, env, expected_tables=[], expected_sequences=[])


def test_an_empty_schema_result_is_not_taken_as_ready():
    # SchemaMigrationResult.ok is True for an empty list (Aarsh, 19 Nov): the engine checks coverage.
    stages = FakeStages()
    result = run(stages=stages, schema=EmptySchemaMigrator())
    assert result.status is RunStatus.NOT_RUN and stages.converted == []
    assert result.problems[0].startswith("the schema migrator returned no outcome for: table:legacy.departments")
    assert result.schema_result.outcome("table:legacy.employees").status.value == "missing"


# --- G2: what the readiness report stops never reaches the converter (M1-4, M1-14) -------------


def test_uploading_only_the_procedures_attempts_nothing_that_needs_the_missing_tables():
    files = {"05_procedures.sql": SAMPLE["05_procedures.sql"]}
    procedures = {CALC_BONUS, APPLY_RAISE, "procedure:legacy.monthly_payroll"}
    stages = FakeStages(forbid=procedures)
    result = run(files, stages=stages)
    assert stages.converted == [] and stages.violations == []
    assert set(result.readiness.cannot_proceed) == procedures
    for object_id in procedures:
        outcome = result.outcome(object_id)
        assert outcome.status is ObjectStatus.NOT_CONVERTED
        assert outcome.blocked_by == result.readiness.entry(object_id).blocked_by
        assert outcome.reason.startswith("Not converted: ")
    assert "unresolved:legacy.employees" in result.outcome(CALC_BONUS).blocked_by
    assert "which is in no uploaded file" in result.outcome(CALC_BONUS).reason


def test_another_schemas_table_requires_a_decision_and_is_not_converted():
    files = {**SAMPLE, "08_external.sql": "CREATE OR REPLACE PROCEDURE ext IS\nBEGIN\n  UPDATE hr.jobs SET x = 1;\n"
                                          "END ext;\n/\n"}
    stages = FakeStages(forbid={"procedure:legacy.ext"})
    result = run(files, stages=stages)
    assert stages.violations == []
    outcome = result.outcome("procedure:legacy.ext")
    assert outcome.status is ObjectStatus.NOT_CONVERTED and outcome.blocked_by == ["unresolved:hr.jobs"]
    assert "requires a decision: refers to hr.jobs" in outcome.reason
    assert statuses(result)[CALC_BONUS] == "passed"   # unrelated objects carry on


# --- options -----------------------------------------------------------------------------------


def test_only_the_selected_objects_are_converted():
    stages = FakeStages()
    result = run(options=MigrationOptions(objects=["calc_bonus"]), stages=stages)
    assert stages.converted == [CALC_BONUS]
    assert result.outcome(APPLY_RAISE).reason == "Not converted: not selected for this run (options.objects)."
    package = run(options=MigrationOptions(objects=["payroll_pkg"]), stages=FakeStages())
    assert {i for i, s in statuses(package).items() if s == "passed" and not i.startswith(("table", "sequence"))} == {
        "function:legacy.payroll_pkg.net_pay", "procedure:legacy.payroll_pkg.close_month"}


def test_gemini_is_off_unless_the_run_turns_it_on():
    stages = FakeStages()
    run(stages=stages)
    assert stages.llm is None


def test_gemini_on_needs_its_key_and_redis_before_anything_runs():
    on = MigrationOptions(gemini=True, gemini_request_budget=8)
    stages = FakeStages()
    result = run(options=on, stages=stages, gemini_configured=lambda: False)
    assert result.status is RunStatus.NOT_RUN and stages.llm == "not opened"
    assert "GEMINI_API_KEY is not configured" in result.problems[0]
    result = run(options=on, stages=FakeStages(), redis_check=lambda url: "Redis at cache:6379 does not answer")
    assert result.problems == ["Redis at cache:6379 does not answer"]
    no_redis = ENV.model_copy(update={"redis_url": None})
    result = engine(FakeStages()).run_migration(sources(), on, no_redis, schema=FakeSchemaMigrator(), run_id="t1")
    assert "no Redis URL was given" in result.problems[0]


def test_with_gemini_on_the_converter_gets_a_fallback_behind_the_budget():
    sent = []
    stages = FakeStages()
    run(options=MigrationOptions(gemini=True, gemini_request_budget=8), stages=stages,
        gemini_generate=lambda prompt, system=None: sent.append(prompt) or "answer",
        recording=lambda: contextlib.nullcontext([]))
    assert stages.llm is not None
    assert stages.llm.generate("p1") == "answer" and stages.llm.generate("p2") == "answer" and sent == ["p1", "p2"]


class _Record:
    def __init__(self, attempt):
        self.attempt = attempt


class GeminiStages(FakeStages):
    """Converting org_chart asks Gemini three times, as a converter with Gemini on may."""

    def convert(self, obj, feedback=None, *, context=None, run_id=None):
        if obj.object_id == ORG_CHART:
            self.answers = []
            for prompt in ("a", "b", "c"):
                try:
                    self.answers.append(self.llm.generate(prompt))
                except GeminiBudgetExhausted as exc:
                    self.answers.append(f"refused: {exc}")
        return super().convert(obj, feedback, context=context, run_id=run_id)


def test_the_engine_puts_the_budget_in_front_of_gemini():
    lists = []

    def recording():
        lists.append([])
        return contextlib.nullcontext(lists[-1])

    def generate(prompt, system=None):   # one request, recorded as llm_service records it
        from app.services.llm_service import CallRecord

        lists[-1].append(CallRecord("gemini-test", 1, 10, "ok", 60, len(prompt), 8, "stored"))
        return f"answer {prompt}"

    stages = GeminiStages()
    result = run(options=MigrationOptions(gemini=True, gemini_request_budget=5), stages=stages,
                 gemini_generate=generate, recording=recording)
    assert len(result.outcome(ORG_CHART).gemini_calls) == 2 and result.metrics.gemini_requests == 2
    # 5 left: one call (worst case 4); 4 left: one more; 3 left: refused before any request is sent
    assert stages.answers[:2] == ["answer a", "answer b"]
    assert stages.answers[2] == "refused: 3 of 5 Gemini requests left; one call may need 4"
    assert sum(len(records) for records in lists) == 2


class CrashAfterGeminiStages(GeminiStages):
    """Converting org_chart asks Gemini (as GeminiStages), then the converter crashes."""

    def convert(self, obj, feedback=None, *, context=None, run_id=None):
        result = super().convert(obj, feedback, context=context, run_id=run_id)
        if obj.object_id == ORG_CHART:
            raise RuntimeError("the converter crashed after calling Gemini")
        return result


def test_gemini_calls_are_kept_when_the_object_crashes_after_them():
    """Review of v4 (finding 1): an object that crashes after calling Gemini keeps those calls,
    in its outcome and in the run's request count, so the run's record of what was sent (and
    may be billed) is complete when something goes wrong."""
    lists = []

    def recording():
        lists.append([])
        return contextlib.nullcontext(lists[-1])

    def generate(prompt, system=None):
        from app.services.llm_service import CallRecord

        lists[-1].append(CallRecord("gemini-test", 1, 10, "ok", 60, len(prompt), 8, "stored"))
        return f"answer {prompt}"

    stages = CrashAfterGeminiStages()
    result = run(options=MigrationOptions(gemini=True, gemini_request_budget=5), stages=stages,
                 gemini_generate=generate, recording=recording)
    outcome = result.outcome(ORG_CHART)
    assert outcome.status is ObjectStatus.ERROR and outcome.repair is None
    assert stages.answers[:2] == ["answer a", "answer b"]          # two requests were sent ...
    assert [c.attempt for c in outcome.gemini_calls] == [1, 1]     # ... and both are on the outcome
    assert result.metrics.gemini_requests == 2 and result.metrics.unexplained == [ORG_CHART]
    assert sum(len(records) for records in lists) == 2
    assert [o.object_id for o in result.objects if o.gemini_calls] == [ORG_CHART]


def test_an_object_that_crashes_before_any_gemini_call_has_none():
    result = run(options=MigrationOptions(gemini=True, gemini_request_budget=5),
                 stages=FakeStages(boom={CALC_BONUS}), recording=lambda: contextlib.nullcontext([]))
    outcome = result.outcome(CALC_BONUS)
    assert outcome.status is ObjectStatus.ERROR and outcome.gemini_calls == []


def test_the_budget_never_lets_a_call_start_that_could_pass_it():
    exact = GeminiBudget(limit=4, max_tries=4)
    assert exact.wrap(lambda prompt, system=None: "ok")("x") == "ok"   # exactly one worst case left: allowed
    budget = GeminiBudget(limit=10, max_tries=4)
    generate = budget.wrap(lambda prompt, system=None: "ok")
    assert generate("a") == "ok"                         # 10 left
    budget.current = [_Record(1), _Record(2), _Record(3)]   # one call that took 3 tries
    assert generate("b") == "ok"                         # 7 left
    budget.current += [_Record(1), _Record(0)]           # a request and a cache hit (free)
    assert budget.used() == 4 and generate("c") == "ok"  # 6 left: enough for a worst-case call
    budget.finish_object()
    assert budget.used() == budget.sent == 4 and budget.current == []
    budget.sent = 7
    with pytest.raises(GeminiBudgetExhausted, match="3 of 10 Gemini requests left; one call may need 4"):
        generate("d")


# --- progress, order, secrets ---------------------------------------------------------------


class Sink:
    def __init__(self, raises=False):
        self.raises, self.seen = raises, []

    def update(self, stage, object_id, done, total):
        self.seen.append((stage, object_id, done, total))
        if self.raises:
            raise RuntimeError("the sink broke")


def test_progress_is_reported_and_never_stops_the_run():
    sink = Sink()
    engine().run_migration(sources(), MigrationOptions(), ENV, schema=FakeSchemaMigrator(), progress=sink)
    stages = [s for s, *_ in sink.seen]
    assert stages[:2] == [Stage.PARSE, Stage.SCHEMA] and stages[-1] is Stage.DONE
    assert all(0 <= done <= total for _, _, done, total in sink.seen)
    result = engine().run_migration(sources(), MigrationOptions(), ENV, schema=FakeSchemaMigrator(),
                                    progress=Sink(raises=True))
    assert result.status is RunStatus.COMPLETED


def comparable(result) -> dict:
    """The run without its ids and timestamps (each repair run has its own id, each conversion a time)."""
    data = result.model_dump(mode="json")
    for key in ("run_id", "started_at", "finished_at"):
        data.pop(key)
    for outcome in data["objects"]:
        if outcome["repair"]:
            outcome["repair"]["run_id"] = None
            if outcome["repair"]["final_conversion"]:
                outcome["repair"]["final_conversion"]["produced_at"] = None
    data["sources"] = sorted(data["sources"], key=lambda s: s["name"])
    return data


def test_the_same_files_in_any_order_give_the_same_run():
    first = comparable(run(stages=FakeStages(fail={CALC_BONUS})))
    names = list(SAMPLE)
    for seed in range(5):
        random.Random(seed).shuffle(names)
        assert comparable(run({n: SAMPLE[n] for n in names}, stages=FakeStages(fail={CALC_BONUS}))) == first


def test_no_credential_reaches_the_run():
    result = run(options=MigrationOptions(gemini=True, gemini_request_budget=4), stages=FakeStages(fail={CALC_BONUS}),
                 recording=lambda: contextlib.nullcontext([]))
    text = result.model_dump_json()
    assert not [s for s in SECRETS if s in text]
    assert "postgresql://" not in text and "redis://" not in text
