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
    5  plan: objects with tests in run_order.in_test_order, the others after what they need, and
       each after every trigger it can fire, also only through a cascade or a view
    6  convert, deploy, test and repair each object through the unchanged repair loop.
       An object the readiness report stops never reaches the converter (G2, M1-14). Gemini
       only when options.gemini is on, and never past gemini_request_budget (A4, M1-12).
       G5 (step B): an object that ends needs_human or error blocks everything that depends
       on it, transitively and through a trigger its writers fire; a blocked object is
       not_converted, blocked_by its root causes only, and its reason names the path. In a
       dependency cycle an object can pass before one it depends on fails: it ends needs_human.
       The engine never raises for one object: a failure outside the repair loop is that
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
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.safe_errors import describe
from app.contracts import (
    MigrationInputError,
    MigrationOptions,
    MigrationRun,
    ObjectOutcome,
    ObjectStatus,
    ObjectType,
    ProgressSink,
    ReadinessReport,
    RepairOutcome,
    RepairRun,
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
from app.contracts.statuses import SIGN_OFF
from app.orchestration.dialect import SourceDialect
from app.orchestration.oracle_dialect import ORACLE
from app.orchestration.package_unit import PackageUnits, incomplete_note, may_be_invalid, withdrawn
from app.orchestration.readiness import build_tickets, incomplete_package, listed
from app.orchestration.repair_loop import RepairDeps, run_repair_loop
from app.orchestration.run_order import every_object, in_test_order, needs, needs_first
from app.orchestration.run_result import build_migration_run, gemini_calls
from app.orchestration.stages import StagesFactory, cases_for, live_stages, live_stages_with
from app.parsers.dependency_analyzer import analyze_dependencies
from app.parsers.unsupported_names import has_stand_in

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
    those with tests, then each other one right after the last object it depends on; then each
    moved after everything ``graph`` says it relies on, triggers it can fire included.

    ``graph`` is Analysis.reach: an object that fails can stop only what comes after it, so the
    order must see what failure_paths sees. Every object is planned, those in or above a dependency
    cycle too, never silently left out (A17, FK-6).
    """
    by_id = {o.object_id: o for o in objects}
    plan = [o for o in in_test_order(objects, tests_for) if o.type in CONVERTIBLE]
    planned = {o.object_id for o in plan}
    for object_id in every_object(graph):
        obj = by_id.get(object_id)
        if obj is None or obj.type not in CONVERTIBLE or object_id in planned:
            continue
        uses = planned.intersection(obj.depends_on)    # the last of them is looked for from the end
        after = next(i for i in reversed(range(len(plan))) if plan[i].object_id in uses) if uses else -1
        plan.insert(after + 1, obj)
        planned.add(object_id)
    needed = needs(graph)
    for obj in plan:                                   # a test's setup calls these: they must be there first
        needed[obj.object_id] |= {step.object_id for case in tests_for(obj.object_id) for step in case.setup_steps()}
    return [by_id[i] for i in needs_first([o.object_id for o in plan], needed)]


class StoppedWithTables(RuntimeError):
    """The run crashed after the schema migrator had committed. The message is safe to show."""

    def __init__(self, cause: str):
        super().__init__(f"The run stopped unexpectedly ({cause}) after the tables were created and filled. They are still "
                         "in the target, perhaps with some converted code, so a new run needs another empty target.")


@dataclass(frozen=True)
class Analysis:
    """Steps 1 to 3: everything known before a database is touched."""

    parsed: object               # dialect.ParsedSources
    graph: object                # dependency_analyzer.DependencyGraph
    references: dict
    readiness: ReadinessReport
    routes: dict = None          # object_id -> Route, from the dialect's detect
    reach: object = None         # the graph that decides what a failure blocks (dialect.Detection)
    changed: dict = field(default_factory=dict)   # Detection.changed
    later_keys: tuple = ()                        # Detection.later_keys
    looser_keys: dict = field(default_factory=dict)      # Detection.looser_keys
    read_back: dict = field(default_factory=dict)        # Detection.read_back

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
    return Analysis(parsed, graph, dict(found.references), found.readiness, found.routes,
                    graph if found.reach is None else found.reach, dict(found.changed), found.later_keys,
                    dict(found.looser_keys), dict(found.read_back))


def sign_offs(analysis: Analysis) -> dict[str, str]:
    """{object_id: why it may not end plain passed}: what an unread statement can change, a table with a unique key that
    PostgreSQL checks in another way, code that reads a sequence's number back, and what depends on one of them in any way
    that would block it (failure_paths), had that object failed."""
    from app.migration import null_uniqueness, number_read_back, unverified

    kinds = {o.object_id: o.type.value for o in analysis.objects}
    changed, looser, reads = analysis.changed, analysis.looser_keys, analysis.read_back
    # a table that is in no file can hold a key to one that is: it is a root too
    roots_said = {key.table: said for key, said in analysis.later_keys} | changed
    found = [
        {i: unverified.own_reason(said, kinds[i]) for i, said in changed.items()},
        {i: unverified.dependant_reason(r, roots_said) for i, r in _users(analysis, roots_said, changed).items()},
        {i: null_uniqueness.own_reason(said) for i, said in looser.items()},
        {i: null_uniqueness.dependant_reason(r, looser) for i, r in _users(analysis, looser, looser).items()},
        {i: number_read_back.own_reason(said) for i, said in reads.items()},
        {i: number_read_back.dependant_reason(r, reads) for i, r in _users(analysis, reads, reads).items()},
    ]
    return {i: SIGN_OFF + ". Also, ".join(why[i].removeprefix(SIGN_OFF) for why in found if i in why)
            for i in kinds if any(i in why for why in found)}


def _users(analysis: Analysis, roots: Iterable[str], own: Collection[str]) -> dict[str, set[str]]:
    """{object_id: the roots it depends on}, without the objects in ``own``, which have a reason of their own."""
    rest = {o.object_id for o in analysis.objects} - set(own)
    found: dict[str, set[str]] = defaultdict(set)
    for root in roots if rest else ():
        for user in rest & failure_paths(analysis.reach, root).keys():
            found[user].add(root)
    return found


def with_sign_off(run: RepairRun, why: str | None) -> RepairRun:
    """The repair run, ending passed_needs_review where it would have passed."""
    if why is None or run.outcome is RepairOutcome.NEEDS_HUMAN:
        return run
    return run.model_copy(update={"outcome": RepairOutcome.PASSED_NEEDS_REVIEW, "reason": f"{why}. {run.reason}"})


def _known_differences(result: SchemaMigrationResult) -> dict[str, str]:
    """{object_id: why} for what was created with a difference its checks cannot remove (0.11). Only the table
    itself needs the sign-off for it: the code that uses it was tested on both databases."""
    return {o.object_id: "; ".join(o.known_differences) for o in result.objects if o.known_differences}


def _schema_sign_offs(result: SchemaMigrationResult, why: Mapping[str, str], own) -> SchemaMigrationResult:
    """The schema result, saying of each ready table or sequence that needs a sign-off why it does. Its own reason
    says that it is as the Oracle DDL defines it, which nobody knows of one that an unread statement changed."""
    return result.model_copy(update={"objects": [
        o if not o.ready or o.object_id not in why else o.model_copy(update={
            "reason": why[o.object_id] if o.object_id in own else f"{why[o.object_id]}. {o.reason}"})
        for o in result.objects]})


class _Paths(Mapping):
    """{object id: the path from the root to it}. It keeps one step per object and joins a path only when it
    is read: along a chain of n objects the paths written out would hold n * n / 2 names."""

    def __init__(self, came_from: Mapping[tuple[str, bool], tuple[str, bool] | None], root: str):
        self._came_from, self._root = came_from, root
        self._ids = [node for node, via_fires in came_from if not via_fires and node != root]

    def __contains__(self, object_id: object) -> bool:
        return object_id != self._root and (object_id, False) in self._came_from

    def __getitem__(self, object_id: str) -> list[str]:
        if object_id not in self:
            raise KeyError(object_id)
        path, step = [], (object_id, False)
        while step is not None:
            path.append(step[0])
            step = self._came_from[step]
        return path[::-1]

    def __iter__(self) -> Iterator[str]:
        return iter(self._ids)

    def __len__(self) -> int:
        return len(self._ids)


def failure_paths(graph, root: str) -> Mapping[str, list[str]]:
    """Everything that depends on ``root``, each with the path from root to it (root first).

    The same reach as DependencyGraph.downstream (G5): uses links followed backwards, and a
    trigger reached by the writers of its table, not by everything that reads the table. The table or view
    itself is only on the way there: it works without its trigger, so it is not in the result unless it also
    uses what failed (a view passes when its INSTEAD OF trigger fails; what writes through it does not).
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
    came_from: dict[tuple[str, bool], tuple[str, bool] | None] = {(root, False): None}
    queue: deque[tuple[str, bool]] = deque([(root, False)])
    while queue:
        node, via_fires = queue.popleft()
        nexts = [(t, True) for t in sorted(fired_by[node])]
        nexts += [(u, False) for u in sorted(writers[node] if via_fires else users[node])]
        for nxt, flag in nexts:
            if nxt == root or (nxt, flag) in came_from:
                continue
            came_from[nxt, flag] = (node, via_fires)
            queue.append((nxt, flag))
    return _Paths(came_from, root)


def _not_kept(repair: RepairRun, roots: list[str], failed: dict[str, tuple[ObjectStatus, dict]]) -> RepairRun:
    """The repair run of an object that passed before ``roots``, which it relies on, failed. It can only be
    in a cycle with them (of uses, or of what the tests set up). Its evidence stays, but its tests ran against something that does not
    work, so a person decides: needs_human, not not_converted (the contract: that one never reached the
    converter)."""
    names = ", ".join(f"{root} ({failed[root][0].value})" for root in roots)
    ran = repair.final_validation is not None and repair.final_validation.tests
    return repair.model_copy(update={"outcome": RepairOutcome.NEEDS_HUMAN, "reason": (
        f"{'Its tests passed, but' if ran else 'No test ran for it, and'} it depends on {names}, which failed after "
        "it was tested: test it again once that is fixed.")})


def status_before_withdrawal(outcome: ObjectOutcome) -> ObjectStatus | None:
    """What the object had ended before ``_not_kept`` withdrew its pass; None if nothing was withdrawn. The
    repair loop gives every failure of its own a category, so a needs_human without one failed nothing."""
    repair = outcome.repair
    if outcome.status is not ObjectStatus.NEEDS_HUMAN or repair is None or repair.category is not None:
        return None
    tested, conversion = repair.final_validation, repair.final_conversion
    if tested is None or tested.failed or conversion is None or not conversion.compiled_ok:
        return None
    return (ObjectStatus.PASSED if tested.tests and not conversion.needs_review
            else ObjectStatus.PASSED_NEEDS_REVIEW)


def blocked_reason(object_id: str, roots: list[str], failed: dict[str, tuple[ObjectStatus, dict]]) -> str:
    """'Not attempted: depends on <root> (<status>) through <path>.' for each root (a long path shortened)."""
    parts = []
    for root in roots:
        status, paths = failed[root]
        between = paths[object_id][1:-1]
        through = f" through {listed(between, ', ')}" if between else ""
        parts.append(f"depends on {root} ({status.value}){through}")
    return "Not attempted: " + "; ".join(parts) + "."


def _cannot_migrate(result: SchemaMigrationResult, objects) -> tuple[SchemaMigrationResult, frozenset[str]]:
    """The result with every table or sequence that cannot be migrated or checked made ``missing`` with the
    reason, whatever the migrator said of it, and their ids: each needs a person and blocks what uses it,
    but never stops the rest of the run. They are:

    * one of an Oracle schema the map leaves out (nothing says where it goes, 16 Dec);
    * one declared with a quoted, case-sensitive name: a check goes by the folded name and could find
      another table (17 Dec);
    * a table with an unsupported column type, or whose foreign keys lead to any of these, to a view or to a
      table that is not in the upload (table_support, 28 Dec audit): so a table readiness stops never ends passed.
    """
    from app.migration.features import quoted_case_names, quoted_name_reason
    from app.migration.table_support import outside_schema_map, tables_that_cannot_migrate, unmapped_reason

    objects = list(objects)
    reasons = {i: unmapped_reason(i) for i in outside_schema_map(o.object_id for o in result.objects)}
    reasons |= {i: quoted_name_reason(i, name, own=True) for i, name in quoted_case_names(objects).items()}
    reasons |= tables_that_cannot_migrate(objects)
    affected = frozenset(o.object_id for o in result.objects if o.object_id in reasons)
    if not affected:
        return result, affected
    status = "missing" if result.mode == "prepared" else "not_run"
    objects_out = [o if o.object_id not in affected else SchemaObjectOutcome(
        object_id=o.object_id, status=status, reason=reasons[o.object_id]) for o in result.objects]
    return result.model_copy(update={"objects": objects_out}), affected


def _reaches_unsupported_name(obj) -> bool:
    """Whether ``obj`` uses or reaches a name no object id can hold ("My Table"): it needs a person itself, with
    that reason (features.QUOTED_NAME), whatever else failed. The converter never converts it."""
    return any(d.startswith("unresolved:") and has_stand_in(d) for d in obj.depends_on)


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
        try:
            return self._run(sources, options, env, schema=schema, progress=progress, run_id=run_id)
        except Exception as exc:
            if getattr(schema, "committed", False):     # a migrator that creates: its tables stay
                raise StoppedWithTables(type(exc).__name__) from exc
            raise

    def _run(self, sources: list[SourceFile], options: MigrationOptions, env: TargetEnvironment, *,
             schema: SchemaMigrator, progress: ProgressSink | None, run_id: str | None) -> MigrationRun:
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
        # Before the tables: a run that cannot start must not leave any behind
        gemini_problems = self._gemini_problems(options, env)
        if gemini_problems and hasattr(schema, "refuse"):
            schema_result = schema.refuse(env, [*expected["table"], *expected["sequence"]], gemini_problems)
            gemini_problems = []                        # they are the result's own now
        else:
            schema_result = schema.migrate(sources, env, expected_tables=expected["table"],
                                           expected_sequences=expected["sequence"])
        schema_result, gaps = _covering(schema_result, [*expected["table"], *expected["sequence"]])
        # What cannot be migrated or checked needs a person and blocks what uses it (G5); it never stops the
        # rest of the run. Everything else must be in the target as the sources define it.
        schema_result, set_aside = _cannot_migrate(schema_result, objects)
        problems = gaps + self._not_ready(schema_result, set_aside) + gemini_problems

        repairs, calls, not_converted, blocked_by, errors = {}, {}, {}, {}, {}
        failed: dict[str, tuple[ObjectStatus, dict]] = {}   # G5 roots: status, and the paths to what they block
        # What fails also blocks what reaches it without naming it: a %ROWTYPE, a delete that cascades to a
        # table with a failed trigger. The order uses the same links, so that what is blocked comes later.
        reach = analysis.reach
        # An unread statement can have changed an object: neither it nor what uses it may end plain
        # passed (30 Dec). The same holds for a unique key that PostgreSQL checks in another way.
        needs_sign_off = sign_offs(analysis)
        for object_id, known in _known_differences(schema_result).items():
            unread = needs_sign_off.get(object_id)
            needs_sign_off[object_id] = f"{unread}. Also: {known}" if unread else f"{SIGN_OFF}{known}"
        schema_result = _schema_sign_offs(schema_result, needs_sign_off, analysis.changed)
        for object_id in sorted(set_aside):
            failed[object_id] = (ObjectStatus.NEEDS_HUMAN, failure_paths(reach, object_id))
        stand_in = False
        tests = {o.object_id: self.tests_for(o.object_id, options.with_edge_cases) for o in objects}
        if not problems:
            # G2: what the readiness report stops never reaches the converter (M1-14)
            for entry in readiness.objects:
                if not entry.can_proceed and entry.type not in SCHEMA_KINDS:
                    not_converted[entry.object_id] = _stopped_reason(entry, readiness)
                    blocked_by[entry.object_id] = list(entry.blocked_by)
            units = PackageUnits(objects, reach, failure_paths)
            if units.members:
                failed = {i: (status, units.first_use(i, paths)) for i, (status, paths) in failed.items()}
            broken: dict[str, list[str]] = {}       # package -> the failed objects that may make it invalid
            wanted = set(options.objects) if options.objects else None
            plan = plan_order(objects, reach, lambda object_id: tests[object_id])
            blocked: list[str] = []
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
                    if any(obj.object_id in paths for _, paths in failed.values()) and not _reaches_unsupported_name(obj):
                        blocked.append(obj.object_id)   # G5: never blamed for what it depends on
                        continue
                    status = self._attempt(deps, obj, tests[obj.object_id], budget, repairs, calls, errors)
                    if status in (ObjectStatus.NEEDS_HUMAN, ObjectStatus.ERROR):
                        paths = failure_paths(reach, obj.object_id)
                        if units.members:
                            if status is ObjectStatus.ERROR or may_be_invalid(repairs.get(obj.object_id)):
                                more, packages = units.reach(obj.object_id)
                                paths = {**more, **paths}
                                for package in packages:
                                    broken.setdefault(package, []).append(obj.object_id)
                            paths = units.first_use(obj.object_id, paths)
                        failed[obj.object_id] = (status, paths)
                tell(Stage.OBJECTS, None, len(plan), len(plan))
            # An object can pass, or be left waiting, before all that stops it is known: in a cycle, or when another
            # routine of its package fails later. So the causes are only settled now.
            for object_id in [*blocked, *sorted(repairs.keys() - failed.keys())]:
                roots = sorted(r for r, (_, paths) in failed.items() if object_id in paths)
                if roots and object_id in repairs:
                    unit = sorted(p for p, by in broken.items() if p == units.package_of.get(object_id)
                                  and set(by) & set(roots))
                    repairs[object_id] = (withdrawn(repairs[object_id], roots, unit) if unit
                                          else _not_kept(repairs[object_id], roots, failed))
                elif roots:
                    not_converted[object_id] = blocked_reason(object_id, roots, failed)
                    blocked_by[object_id] = roots
            names = {o.object_id: o.name for o in objects}
            for package, by in broken.items():
                not_converted.setdefault(package, incomplete_package(names[package], sorted(by)))

        repairs = {i: with_sign_off(r, needs_sign_off.get(i)) for i, r in repairs.items()}
        # 7, 8: tickets and the run
        run = build_migration_run(
            run_id=run_id, started_at=started, finished_at=datetime.now(timezone.utc), engine=self.label,
            stand_in=stand_in, oracle_answers=self.oracle_answers, options=options, sources=sources,
            objects=objects, routes=analysis.routes, schema_result=schema_result, repairs=repairs, calls=calls,
            not_converted=not_converted, blocked_by=blocked_by, errors=errors, problems=problems,
            status=(RunStatus.FAILED if schema_result.rolled_back else RunStatus.NOT_RUN if problems
                    else RunStatus.COMPLETED), readiness=readiness,
            needs_sign_off=needs_sign_off.keys(),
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

    def _not_ready(self, schema_result: SchemaMigrationResult, set_aside: frozenset[str]) -> list[str]:
        problems = list(schema_result.problems)
        if schema_result.mode == "prepared" or not problems:    # a migrated target is refused or rolled back as a whole
            problems += [f"{o.object_id} is {o.status.value}: {o.reason}" for o in schema_result.objects
                         if not o.ready and o.object_id not in set_aside]
        return problems

    def _gemini_problems(self, options: MigrationOptions, env: TargetEnvironment) -> list[str]:
        problems = []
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
    An expected object with no outcome gets one (missing in prepared mode, not_run when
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
    status = "missing" if result.mode == "prepared" else "not_run"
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
