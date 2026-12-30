"""run_migration: every stage for every object, one MigrationRun out (M1 step A).

    1  check the input: no sources, duplicate names, a hash that does not match, duplicate
       definitions (G1) or a CREATE in another schema raise MigrationInputError (nothing done)
    2  parse and analyse: objects with locations, the dependency graph, references by line,
       each object's route. No database is touched.
    3  readiness report (G9), from step 2 alone
    4  schema check: schema.migrate(...). Its result must cover exactly the discovered tables
       and sequences (``ok`` alone is true for an empty list). Not ready, Gemini on without
       its key or Redis, or a gap in the result: the run is not_run, nothing is converted,
       and the readiness report is still returned
    5  plan: objects with tests in run_order.in_test_order, the others after what they need
    6  convert, deploy, test and repair each object through the unchanged repair loop.
       An object the readiness report stops never reaches the converter (G2, M1-14). Gemini
       only when options.gemini is on, and never past gemini_request_budget (A4, M1-12).
       G5 (step B): an object that ends needs_human or error blocks everything that depends
       on it, transitively and through a trigger its writers fire; a blocked object is
       not_converted, blocked_by its root causes only, and its reason names the path. The
       engine never raises for one object: a failure outside the repair loop is that
       object's error outcome
    7  tickets (G6), from the outcomes and the step 2 analysis
    8  assemble with build_migration_run; the contract validator checks every promise

"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone

from app.safe_errors import describe
from app.contracts import (
    MigrationInputError,
    MigrationOptions,
    MigrationRun,
    ObjectStatus,
    ObjectType,
    ProgressSink,
    ReadinessReport,
    RunStatus,
    SchemaMigrationResult,
    SchemaMigrator,
    SchemaObjectOutcome,
    SourceFile,
    Stage,
    TargetEnvironment,
    make_object_id,
    parse_object_id,
    status_for_repair,
)
from app.orchestration.dialect import SourceDialect
from app.orchestration.oracle_dialect import ORACLE
from app.orchestration.package_unit import PackageUnits, incomplete_note, may_be_invalid, withdrawn
from app.orchestration.readiness import build_tickets, incomplete_package
from app.orchestration.repair_loop import RepairDeps, run_repair_loop
from app.orchestration.run_order import in_test_order
from app.orchestration.run_result import build_migration_run, gemini_calls
from app.orchestration.stages import StagesFactory, cases_for, live_stages, live_stages_with
from app.parsers.dependency_analyzer import analyze_dependencies

log = logging.getLogger(__name__)

CONVERTIBLE = frozenset({ObjectType.FUNCTION, ObjectType.PROCEDURE, ObjectType.VIEW, ObjectType.TRIGGER})
SCHEMA_KINDS = {ObjectType.TABLE: "table", ObjectType.SEQUENCE: "sequence"}
#: The most requests one Gemini call can send (llm_service tries up to this many times).
GEMINI_MAX_TRIES = 4


class GeminiBudgetExhausted(RuntimeError):
    """Raised instead of calling Gemini when the run's request budget cannot cover one more call."""


class GeminiBudget:
    """Keeps a run's Gemini requests within options.gemini_request_budget.

    A call goes ahead only if the budget left covers its worst case (GEMINI_MAX_TRIES
    requests), so the run can never send more than the budget, whatever the retries do.
    Requests are counted from llm_service's call records (cache hits are free).
    """

    def __init__(self, limit: int, max_tries: int = GEMINI_MAX_TRIES):
        self.limit, self.max_tries = limit, max_tries
        self.sent = 0                       # requests of the objects already finished
        self.current: list = []             # call records of the object being converted

    def used(self) -> int:
        return self.sent + sum(r.attempt > 0 for r in self.current)

    def wrap(self, generate: Callable) -> Callable:
        def guarded(prompt: str, *, system: str | None = None) -> str:
            left = self.limit - self.used()
            if left < self.max_tries:
                raise GeminiBudgetExhausted(f"{left} of {self.limit} Gemini requests left; one call may need "
                                            f"{self.max_tries}")
            return generate(prompt, system=system)
        return guarded

    def finish_object(self) -> None:
        self.sent += sum(r.attempt > 0 for r in self.current)
        self.current = []


def _default_generate(prompt: str, *, system: str | None = None) -> str:
    from app.services.llm_service import generate

    return generate(prompt, system=system)


def _recording() -> contextlib.AbstractContextManager[list]:
    from app.services import llm_service

    return llm_service.recording()


def redis_problem(url: str) -> str | None:
    """None if Redis answers PING within 5 s; otherwise why (host and port only, never credentials)."""
    from urllib.parse import urlsplit

    import redis

    parts = urlsplit(url)
    where = f"{parts.hostname or '?'}:{parts.port or 6379}"
    try:
        redis.Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5).ping()
    except redis.RedisError as exc:
        return (f"Redis at {where} does not answer ({type(exc).__name__}); the Gemini cache is required before any "
                "Gemini call: docker compose up -d redis, and check REDIS_URL")
    return None


def _gemini_key_configured() -> bool:
    from app.config import settings

    return bool(settings.GEMINI_API_KEY)


def plan_order(objects, graph, tests_for: Callable[[str], list]) -> list:
    """Every routine, view and trigger, in the order they are converted: in_test_order for
    those with tests, then each other one right after the last object it depends on.

    Objects in a dependency cycle are in no execution order (the analyser cannot sort them),
    so they come last, by object_id: every object is planned, never silently left out (A17).
    """
    by_id = {o.object_id: o for o in objects}
    plan = [o for o in in_test_order(objects, tests_for) if o.type in CONVERTIBLE]
    in_cycles = sorted({i for cycle in graph.cycles for i in cycle} - set(graph.execution_order))
    for object_id in [*graph.execution_order, *in_cycles]:
        obj = by_id.get(object_id)
        if obj is None or obj.type not in CONVERTIBLE or obj in plan:
            continue
        needs = {d for d in obj.depends_on if d in by_id}
        after = max((i for i, placed in enumerate(plan) if placed.object_id in needs), default=-1)
        plan.insert(after + 1, obj)
    return plan


@dataclass(frozen=True)
class Analysis:
    """Steps 1 to 3: everything known before a database is touched."""

    parsed: object               # dialect.ParsedSources
    graph: object                # dependency_analyzer.DependencyGraph
    references: dict
    readiness: ReadinessReport
    routes: dict = None          # object_id -> Route, from the dialect's detect

    @property
    def objects(self) -> list:
        return self.parsed.objects


def analyse(sources: list[SourceFile], dialect: SourceDialect = ORACLE) -> Analysis:
    """Check the input (G1) and analyse it through the source dialect. Raises
    MigrationInputError for unusable input. The CLI calls this first to print the readiness
    report before conversion starts."""
    sources = list(sources)
    _check_input(sources)
    parsed = dialect.parse({s.name: s.text for s in sources})
    graph = analyze_dependencies(parsed.objects)
    found = dialect.detect(parsed, graph)
    return Analysis(parsed, graph, dict(found.references), found.readiness, found.routes)


def failure_paths(graph, root: str) -> dict[str, list[str]]:
    """Everything that depends on ``root``, each with the path from root to it (root first).

    The same reach as DependencyGraph.downstream (G5): uses links followed backwards, and a
    trigger reached by the writers of its table, not by everything that reads the table.
    """
    users: dict[str, set[str]] = defaultdict(set)
    writers: dict[str, set[str]] = defaultdict(set)
    for link in graph.links:
        users[link.target].add(link.source)
        if link.kind == "writes":
            writers[link.target].add(link.source)
    fired_by: dict[str, set[str]] = defaultdict(set)
    for link in graph.fires:
        fired_by[link.target].add(link.source)
    paths: dict[str, list[str]] = {}
    queue: deque[tuple[str, bool, list[str]]] = deque([(root, False, [root])])
    seen = {(root, False)}
    while queue:
        node, via_fires, path = queue.popleft()
        nexts = [(t, True) for t in sorted(fired_by[node])]
        nexts += [(u, False) for u in sorted(writers[node] if via_fires else users[node])]
        for nxt, flag in nexts:
            if nxt == root or (nxt, flag) in seen:
                continue
            seen.add((nxt, flag))
            paths.setdefault(nxt, [*path, nxt])
            queue.append((nxt, flag, [*path, nxt]))
    return paths


def blocked_reason(object_id: str, roots: list[str], failed: dict[str, tuple[ObjectStatus, dict]]) -> str:
    """'Not attempted: depends on <root> (<status>) through <path>.' for each root."""
    parts = []
    for root in roots:
        status, paths = failed[root]
        between = paths[object_id][1:-1]
        through = f" through {', '.join(between)}" if between else ""
        parts.append(f"depends on {root} ({status.value}){through}")
    return "Not attempted: " + "; ".join(parts) + "."


def _outside_schema_map(object_ids: list[str]) -> frozenset[str]:
    """The ids whose Oracle schema the schema map in force (app.schema.active) leaves out."""
    from app.schema.active import active_schema_map

    schema_map = active_schema_map()
    return frozenset(i for i in object_ids if parse_object_id(i).schema not in schema_map)


def _not_supported_names(result: SchemaMigrationResult, objects) -> tuple[SchemaMigrationResult, frozenset[str]]:
    """The result with every table or sequence declared with a quoted, case-sensitive name, and every
    table whose foreign keys lead to one, made ``missing`` with the reason, and their ids. Its target
    check (and its plan) go by the folded name, so a
    ``present`` there could be another table; never trusted."""
    from app.migration.features import quoted_case_names, quoted_case_referrers, quoted_name_reason

    objects = list(objects)
    quoted = quoted_case_names(objects)
    referrers = quoted_case_referrers(objects, quoted)     # tables whose foreign keys lead to one (21 Dec)

    def reason(object_id: str) -> str:
        if object_id in quoted:
            return quoted_name_reason(object_id, quoted[object_id], own=True)
        return quoted_name_reason(referrers[object_id], quoted[referrers[object_id]], own=False, how="references")

    affected = {o.object_id for o in result.objects if o.object_id in quoted or o.object_id in referrers}
    if not affected:
        return result, frozenset()
    status = "missing" if result.mode == "prepared" else "failed"
    objects_out = [o if o.object_id not in affected else SchemaObjectOutcome(
        object_id=o.object_id, status=status, reason=reason(o.object_id)) for o in result.objects]
    return result.model_copy(update={"objects": objects_out}), frozenset(affected)


def _selected(obj, wanted: set[str] | None) -> bool:
    if wanted is None:
        return True
    return bool({obj.object_id, obj.name.lower(), (obj.package or "").lower()} & wanted)


class PipelineEngine:
    """The MigrationEngine (contracts/interfaces.py). ``stages`` opens the converter and the
    validation for a run (stages.py); ``tests_for`` gives each object's tests."""

    name = "PipelineEngine"

    def __init__(
        self,
        stages: StagesFactory | None = None,
        *,
        dialect: SourceDialect = ORACLE,
        oracle_answers: str = "live",
        label: str = "PipelineEngine: OracleToPostgresConverter + repair loop",
        tests_for: Callable[[str, bool], list] = cases_for,
        gemini_generate: Callable = _default_generate,
        gemini_configured: Callable[[], bool] = _gemini_key_configured,
        redis_check: Callable[[str], str | None] = redis_problem,
        recording: Callable[[], contextlib.AbstractContextManager[list]] = _recording,
        repair_loop: Callable = run_repair_loop,
    ):
        # The source language (decision 14). Without stages, the live stages of that dialect.
        self.dialect = dialect
        if stages is None:
            stages = live_stages if dialect is ORACLE else live_stages_with(dialect=dialect)
        self.stages, self.oracle_answers, self.label = stages, oracle_answers, label
        self.repair_loop = repair_loop
        self.tests_for, self.gemini_generate = tests_for, gemini_generate
        self.gemini_configured, self.redis_check, self.recording = gemini_configured, redis_check, recording

    # ------------------------------------------------------------------ the run

    def run_migration(
        self,
        sources: list[SourceFile],
        options: MigrationOptions,
        env: TargetEnvironment,
        *,
        schema: SchemaMigrator,
        progress: ProgressSink | None = None,
        run_id: str | None = None,
    ) -> MigrationRun:
        started = datetime.now(timezone.utc)
        run_id = run_id or f"run-{started:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"
        tell = _Progress(progress)

        # 1 to 3: input, analysis and readiness, before anything touches a database
        sources = list(sources)
        analysis = analyse(sources, self.dialect)
        objects, graph, references, readiness = (analysis.objects, analysis.graph, analysis.references,
                                                 analysis.readiness)
        tell(Stage.PARSE, None, len(objects), len(objects))

        # 4: the schema check
        tell(Stage.SCHEMA, None, 0, len(objects))
        expected = {kind: [o.object_id for o in objects if o.type is t] for t, kind in SCHEMA_KINDS.items()}
        schema_result = schema.migrate(sources, env, expected_tables=expected["table"],
                                       expected_sequences=expected["sequence"])
        schema_result, gaps = _covering(schema_result, [*expected["table"], *expected["sequence"]])
        # A table or sequence of a schema the map leaves out is not expected in the target: it needs a
        # person (its own outcome says why) and blocks what uses it, but never stops the rest of the run.
        unmapped = _outside_schema_map([*expected["table"], *expected["sequence"]])
        # The same for one declared with a quoted, case-sensitive name ("Emp"): a lookup by its folded
        # name could find another table, so whatever the migrator said, it is not checked (17 Dec).
        schema_result, quoted = _not_supported_names(schema_result, objects)
        unmapped = unmapped | quoted
        problems = gaps + self._not_ready(schema_result, options, env, unmapped)

        repairs, calls, not_converted, blocked_by, errors = {}, {}, {}, {}, {}
        failed: dict[str, tuple[ObjectStatus, dict]] = {}   # G5 roots: status, and the paths to what they block
        for outcome in schema_result.objects:
            if outcome.object_id in unmapped and not outcome.ready:
                failed[outcome.object_id] = (ObjectStatus.NEEDS_HUMAN, failure_paths(graph, outcome.object_id))
        stand_in = False
        tests = {o.object_id: self.tests_for(o.object_id, options.with_edge_cases) for o in objects}
        if not problems:
            # G2: what the readiness report stops never reaches the converter (M1-14)
            for entry in readiness.objects:
                if not entry.can_proceed and entry.type not in SCHEMA_KINDS:
                    not_converted[entry.object_id] = _stopped_reason(entry, readiness)
                    blocked_by[entry.object_id] = list(entry.blocked_by)
            units = PackageUnits(objects, graph, failure_paths)
            broken: dict[str, list[str]] = {}       # package -> the failed objects that may make it invalid
            wanted = set(options.objects) if options.objects else None
            plan = plan_order(objects, graph, lambda object_id: tests[object_id])
            budget = GeminiBudget(options.gemini_request_budget) if options.gemini else None
            llm = None
            if budget is not None:
                from app.migration.llm_fallback import GeminiFallback

                llm = GeminiFallback(generate=budget.wrap(self.gemini_generate))
            tell(Stage.OBJECTS, None, 0, len(plan))   # the target is ready; conversion starts
            with self.stages(env, objects, options, llm) as stages:
                stand_in = stages.stand_in
                deps = RepairDeps(converter=stages.converter, validate=stages.validate,
                                  max_attempts=options.max_repair_attempts)
                for done, obj in enumerate(plan, start=1):
                    tell(Stage.OBJECTS, obj.object_id, done - 1, len(plan))
                    if obj.object_id in not_converted:
                        continue
                    if not _selected(obj, wanted):
                        not_converted[obj.object_id] = "Not converted: not selected for this run (options.objects)."
                        continue
                    roots = sorted(r for r, (_, paths) in failed.items() if obj.object_id in paths)
                    if roots:   # G5: never blamed for what it depends on
                        not_converted[obj.object_id] = blocked_reason(obj.object_id, roots, failed)
                        blocked_by[obj.object_id] = roots
                        continue
                    status = self._attempt(deps, obj, tests[obj.object_id], budget, repairs, calls, errors)
                    if status in (ObjectStatus.NEEDS_HUMAN, ObjectStatus.ERROR):
                        paths = failure_paths(graph, obj.object_id)
                        if status is ObjectStatus.ERROR or may_be_invalid(repairs.get(obj.object_id)):
                            more, packages = units.reach(obj.object_id)
                            paths = {**more, **paths}
                            for package in packages:
                                broken.setdefault(package, []).append(obj.object_id)
                        paths = units.first_use(obj.object_id, paths)
                        failed[obj.object_id] = (status, paths)
                tell(Stage.OBJECTS, None, len(plan), len(plan))
            # A routine can pass before another one of its package fails: then its pass does not count.
            for object_id in sorted(repairs.keys() - failed.keys() - errors.keys()):
                roots = sorted(r for r, (_, paths) in failed.items() if object_id in paths)
                if roots:
                    unit = sorted(p for p, by in broken.items() if p == units.package_of.get(object_id)
                                  and set(by) & set(roots))
                    repairs[object_id] = withdrawn(repairs[object_id], roots, unit)
            names = {o.object_id: o.name for o in objects}
            for package, by in broken.items():
                not_converted.setdefault(package, incomplete_package(names[package], sorted(by)))

        # 7, 8: tickets and the run
        run = build_migration_run(
            run_id=run_id, started_at=started, finished_at=datetime.now(timezone.utc), engine=self.label,
            stand_in=stand_in, oracle_answers=self.oracle_answers, options=options, sources=sources,
            objects=objects, routes=analysis.routes, schema_result=schema_result, repairs=repairs, calls=calls,
            not_converted=not_converted, blocked_by=blocked_by, errors=errors, problems=problems,
            status=RunStatus.NOT_RUN if problems else RunStatus.COMPLETED, readiness=readiness,
            make_tickets=lambda outcomes: build_tickets(
                run_id=run_id, outcomes=outcomes, objects=objects, readiness=readiness, graph=graph,
                references=references, tests_for=lambda object_id: tests.get(object_id, []),
                gemini=options.gemini))
        tell(Stage.DONE, None, len(objects), len(objects))
        return run

    # ------------------------------------------------------------------ helpers

    def _attempt(self, deps, obj, cases, budget, repairs, calls, errors) -> ObjectStatus:
        """Run one object through the repair loop; its status. Never raises for the object.

        Its Gemini calls are kept whichever way it ends: an object that crashes after calling
        Gemini still shows those calls (they were sent, and may be billed).
        """
        records: list = []
        try:
            with self._calls(budget) as records:
                repairs[obj.object_id] = self.repair_loop(deps, obj, cases)
            return status_for_repair(repairs[obj.object_id])
        except Exception as exc:  # noqa: BLE001 - one object's failure is its outcome, not the run's
            # Type and frames only (app.safe_errors): the message can carry inputs or connection details.
            log.error("engine error on %s: %s", obj.object_id, describe(exc))
            # build_migration_run takes errors before repair runs, so an object that failed after
            # its repair run was stored still ends error.
            errors[obj.object_id] = (f"The engine failed on this object outside the repair loop "
                                     f"({type(exc).__name__}); see the engine log.")
            return ObjectStatus.ERROR
        finally:
            calls[obj.object_id] = gemini_calls(records)
            if budget is not None:
                budget.finish_object()

    def _not_ready(self, schema_result: SchemaMigrationResult, options: MigrationOptions,
                   env: TargetEnvironment, unmapped: frozenset[str] = frozenset()) -> list[str]:
        problems = list(schema_result.problems)
        problems += [f"{o.object_id} is {o.status.value}: {o.reason}" for o in schema_result.objects
                     if not o.ready and o.object_id not in unmapped]
        if options.gemini:
            if not self.gemini_configured():
                problems.append("Gemini is on for this run, but GEMINI_API_KEY is not configured")
            if env.redis_url is None:
                problems.append("Gemini is on for this run, but no Redis URL was given; the Gemini cache is "
                                "required before any Gemini call")
            else:
                problem = self.redis_check(env.redis_url.get_secret_value())
                if problem:
                    problems.append(problem)
        return problems

    @contextlib.contextmanager
    def _calls(self, budget: GeminiBudget | None) -> Iterator[list]:
        """This object's Gemini call records; nothing imported when Gemini is off."""
        if budget is None:
            yield []
            return
        with self.recording() as records:
            budget.current = records
            yield records


class _Progress:
    """Calls the sink, never lets it stop the run (ProgressSink must not raise)."""

    def __init__(self, sink: ProgressSink | None):
        self.sink = sink

    def __call__(self, stage: Stage, object_id: str | None, done: int, total: int) -> None:
        if self.sink is None:
            return
        with contextlib.suppress(Exception):
            self.sink.update(stage, object_id, done, total)


def _check_input(sources: list[SourceFile]) -> None:
    if not sources:
        raise MigrationInputError("no sources")
    names = [s.name for s in sources]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise MigrationInputError(f"source names must be unique: {', '.join(twice)}")
    for source in sources:   # a model_construct'ed SourceFile skips its own check
        if hashlib.sha256(source.text.encode("utf-8")).hexdigest() != source.sha256:
            raise MigrationInputError(f"sha256 does not match the text of {source.name}")


def _covering(result: SchemaMigrationResult, expected: list[str]) -> tuple[SchemaMigrationResult, list[str]]:
    """The result with exactly one outcome per expected object, and the gaps as problems.

    ``ok`` is true for an empty list (Aarsh, 19 Nov), so the engine checks coverage itself.
    An expected object with no outcome gets one (missing in prepared mode, failed when
    migrated) saying the migrator gave none; an outcome for an object not discovered is
    dropped. Either makes the run not_run.
    """
    given = {o.object_id for o in result.objects}
    absent = [i for i in expected if i not in given]
    extra = sorted(given - set(expected))
    if not absent and not extra:
        return result, []
    problems = []
    if absent:
        problems.append(f"the schema migrator returned no outcome for: {', '.join(absent)}")
    if extra:
        problems.append(f"the schema migrator returned outcomes for objects not in the sources: {', '.join(extra)}")
    status = "missing" if result.mode == "prepared" else "failed"
    filled = [o for o in result.objects if o.object_id not in extra]
    filled += [SchemaObjectOutcome(object_id=i, status=status, reason="the schema migrator returned no outcome for it")
               for i in absent]
    return result.model_copy(update={"objects": filled}), problems


def _package_id(entry) -> str | None:
    """The package a readiness entry is, or belongs to."""
    if entry.type is ObjectType.PACKAGE:
        return entry.object_id
    ref = parse_object_id(entry.object_id)
    return make_object_id("package", ref.package, schema=ref.schema) if ref.package else None


def _stopped_reason(entry, readiness) -> str:
    """Why the readiness report stops it, naming each finding or root."""
    own = [f.detail for f in readiness.findings_for(entry.object_id) if entry.object_id in f.blocks]
    roots = [b for b in entry.blocked_by if not b.startswith("unresolved:")]
    parts = own + [f"depends on {root}, which cannot proceed" for root in roots]
    package = _package_id(entry)
    note = incomplete_note(readiness, package) if package is not None else None
    if note is not None:
        parts.append(note)
    return "Not converted: " + "; ".join(parts) + "."
