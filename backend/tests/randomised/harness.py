"""Run generated uploads through the real pipeline on throwaway targets and check the properties.

What is real: the analysis (parser, dependency graph, readiness, routing), M3a's schema plan (its
statements create the target's tables and sequences), the prepared-target check, the converter
(rules; Gemini off, no calls), the restricted deployer, the repair loop, and the PostgreSQL side of
every test, run as pv_runner. This is how tests/test_multi_schema_pipeline.py runs an upload, and what
the demo engine does with the sample. Each run gets its own database on the server in
PV_TEST_ADMIN_URL, dropped afterwards.

Stood in, as in every database test (no live Oracle is authorised):

* **Oracle's side of each test is a permissive mirror.** Where PostgreSQL ran the test without an
  error, Oracle is taken to have given exactly the same result; where PostgreSQL failed, Oracle is
  taken to have succeeded. This is the most favourable Oracle possible: whatever PixelVyne lets
  through to validation and can run, passes. So a PASS here means only "the pipeline let it through
  and it ran", never equivalence; and property 1 asks whether the pipeline's own checks stop a bad
  object before validation could pass it.
* **The target already holds what a fault names but the upload lacks** ("shadows": a table, view,
  sequence, function, procedure or package member). A prepared target can hold objects the upload
  does not declare; without them PostgreSQL would fail the object by accident and hide the question.
  For the same reason it holds a working **stand-in for every uploaded view and routine that must not
  pass**, as an earlier deployment would have left: if PixelVyne stops the object but not its callers,
  the callers run and pass, and property 1 reports them.
* **The generated trigger actions are trusted** for the run (``actions.trusted_actions`` is extended
  inside the run only), as the registered rule actions are.

Properties (``check``):

1. ``no_pass_with_bad_dependency``: no object that ``Upload.must_not_pass`` names ends passed or
   passed_needs_review.
2. ``no_crash``: the analysis and the run raise nothing; the run completes, or is not_run with its
   reasons; no object ends error because the engine failed outside the repair loop; the schema plan's
   own statements run on PostgreSQL.
   The converter does not hide an exception either (a ``converter_error``).
3. ``every_object_reported``: the run has exactly one outcome for each uploaded object, and no other.
4. ``deterministic``: the same input twice gives the same result, and reversed file order gives the
   same result, after removing timestamps and durations (the run id is fixed).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import traceback
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace

from tests.randomised.generator import Name, Package, Upload, UPLOAD_SCHEMA

ADMIN_URL_DEFAULT = "postgresql://sandbox:sandbox@localhost:5433/postgres"
PASSWORDS = {"pv_deployer": "pv_deployer", "pv_runner": "pv_runner"}     # as tests/target_pg.py
LABEL = "PipelineEngine (randomised uploads; Gemini off; permissive Oracle mirror)"
PROPERTIES = ("no_pass_with_bad_dependency", "no_crash", "every_object_reported", "deterministic")
#: Keys whose values change from run to run by design.
VOLATILE = frozenset({"started_at", "finished_at", "produced_at", "duration_ms", "elapsed_ms",
                      "run_id", "database"})   # ids and the throwaway database's name


def admin_url() -> str:
    return os.getenv("PV_TEST_ADMIN_URL", ADMIN_URL_DEFAULT)


@dataclass(frozen=True)
class Failure:
    seed: int
    property: str
    detail: str
    object_id: str | None = None
    cause: str = ""                 # a short key to group failures by (see classify)

    def line(self) -> str:
        where = f" {self.object_id}" if self.object_id else ""
        return f"seed {self.seed}: {self.property}{where}: {self.detail}"


@dataclass
class RunRecord:
    run: object | None = None               # the MigrationRun
    crash: str | None = None                # what raised, if anything: type, place and message (ids left out)
    plan_refused: dict = field(default_factory=dict)

    def statuses(self) -> dict[str, str]:
        return {o.object_id: o.status.value for o in self.run.objects} if self.run is not None else {}


# --------------------------------------------------------------------------- the target


def _with_database(url: str, database: str, user: str | None = None) -> str:
    from app.orchestration.demo_engine import with_database

    return with_database(url, database, user=user, password=PASSWORDS.get(user or "", None))


def _shadow_statements(upload: Upload) -> tuple[list[str], list[str], set[str]]:
    """SQL that gives the target what the faults name but the upload lacks, and a stand-in for each uploaded
    view and routine that must not pass (the deployer replaces it if it does deploy the object): (before the roles are set up,
    after them, the schemas made). Views, routines and package schemas are handed to pv_deployer, as if an
    earlier deployment had left them: the prepared-target check refuses a target with code it cannot
    replace."""
    statements, owned, schemas = [], [], set()
    targets = upload.map
    for name in [*upload.shadows(), *upload.stand_ins()]:
        schema = targets.get(name.schema)
        if schema is None:
            continue                        # an unmapped schema has no PostgreSQL schema to hold it
        if name.package is not None:
            schema = name.package
            if schema not in schemas:
                statements.append(f"CREATE SCHEMA IF NOT EXISTS {schema}")
                owned.append(f"ALTER SCHEMA {schema} OWNER TO pv_deployer")
                schemas.add(schema)
        where = f"{schema}.{name.name}"
        if name.kind == "table":
            statements += [f"CREATE TABLE {where} (id numeric(6) PRIMARY KEY, amount numeric(10,2) NOT NULL, "
                           "label varchar(30))",
                           f"INSERT INTO {where} VALUES (1, 1.00, 'shadow'), (2, 2.00, 'shadow')"]
        elif name.kind == "view":
            statements.append(f"CREATE VIEW {where} AS SELECT 1::numeric(6) AS id, 1.00::numeric(10,2) AS amount, "
                              "'shadow'::varchar(30) AS label")
            owned += [f"ALTER VIEW {where} OWNER TO pv_deployer", f"GRANT SELECT ON {where} TO pv_runner"]
        elif name.kind == "sequence":
            statements.append(f"CREATE SEQUENCE {where} START WITH 400000")
        elif name.kind == "function":
            statements.append(f"CREATE FUNCTION {where}(p_n numeric) RETURNS numeric LANGUAGE sql "
                              "AS 'SELECT 1::numeric'")
            owned.append(f"ALTER FUNCTION {where}(numeric) OWNER TO pv_deployer")
        elif name.kind == "procedure":
            statements.append(f"CREATE PROCEDURE {where}(p_n numeric) LANGUAGE plpgsql AS 'BEGIN NULL; END'")
            owned.append(f"ALTER PROCEDURE {where}(numeric) OWNER TO pv_deployer")
    return statements, owned, schemas


class PlanFailed(RuntimeError):
    """A statement of PixelVyne's own schema plan failed on PostgreSQL."""


@contextlib.contextmanager
def target_for(upload: Upload, sources, url: str) -> Iterator[tuple[object, dict]]:
    """A fresh database: the plan's tables and sequences, the rows, the shadows and both roles."""
    import psycopg

    from app.contracts import TargetEnvironment
    from app.migration.target_roles import ensure_roles
    from app.orchestration.pipeline import analyse
    from app.schema.ddl import plan_schema

    objects = analyse(sources).objects
    plan = plan_schema([s.text for s in sources],
                       expected_tables=[o.object_id for o in objects if o.type.value == "table"],
                       expected_sequences=[o.object_id for o in objects if o.type.value == "sequence"])
    name = f"pv_rz_{uuid.uuid4().hex[:10]}"
    server = psycopg.connect(_with_database(url, "postgres"), autocommit=True, connect_timeout=10)
    try:
        server.execute(f'CREATE DATABASE "{name}"')
        try:
            with psycopg.connect(_with_database(url, name), autocommit=True) as admin:
                extra = sorted({s for s in plan.target_schemas if s != "public"})
                for schema in extra:
                    admin.execute(f"CREATE SCHEMA {schema}")
                for statement in plan.statements:
                    try:
                        admin.execute(statement)
                    except psycopg.Error as exc:
                        raise PlanFailed(f"{type(exc).__name__} ({exc.sqlstate}) running the plan's "
                                         f"{statement.split('(')[0].strip()}") from None
                planned = {t.object_id: f"{t.target_schema}.{t.target_name}" for t in plan.tables}
                for table in upload.tables:
                    where = planned.get(table.name.object_id)
                    if where is None:
                        continue
                    columns = "id, amount, label" + (", ref_id" if table.parent else "")
                    marks = ", ".join(["%s"] * (4 if table.parent else 3))
                    for row in table.rows:
                        admin.execute(f"INSERT INTO {where} ({columns}) VALUES ({marks})",
                                      row if table.parent else row[:3])
                shadows, owned, shadow_schemas = _shadow_statements(upload)
                for statement in shadows:
                    admin.execute(statement)
                admin.autocommit = False
                ensure_roles(admin, deployer_password=PASSWORDS["pv_deployer"], runner_password=PASSWORDS["pv_runner"])
                for schema in [*extra, *sorted(shadow_schemas)]:
                    admin.execute(f"GRANT USAGE ON SCHEMA {schema} TO pv_deployer, pv_runner")
                    admin.execute(f"GRANT SELECT, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA {schema} TO pv_deployer")
                    admin.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO pv_runner")
                    admin.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO pv_runner")
                for statement in owned:
                    admin.execute(statement)
                admin.commit()
            env = TargetEnvironment(
                oracle_dsn="recorded-answers", oracle_user="legacy", oracle_password="not-used",
                deployer_url=_with_database(url, name, "pv_deployer"),
                runner_url=_with_database(url, name, "pv_runner"), database_name=name)
            yield env, dict(plan.refused)
        finally:
            server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                           "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
            server.execute(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        server.close()


# --------------------------------------------------------------------------- the stages


@contextlib.contextmanager
def mirror_stages(env, objects, options, llm):
    """The real converter and deployer; validation on PostgreSQL as pv_runner, judged against the
    permissive Oracle mirror (module docstring)."""
    import psycopg

    from app.contracts import ExecutionResult, TestStatus, ValidationResult, ValidationStatus
    from app.migration.postgres_deployer import PostgresDeployer
    from app.orchestration.oracle_dialect import ORACLE
    from app.orchestration.stages import ObjectStages, _tables
    from app.validation.comparator import compare
    from app.validation.harness import _guarded
    from app.validation.postgres_runner import run_postgres

    by_id, tables = {o.object_id: o for o in objects}, _tables(objects)
    with psycopg.connect(env.deployer_url.get_secret_value()) as deployer, \
            psycopg.connect(env.runner_url.get_secret_value()) as runner:
        converter = ORACLE.translator(PostgresDeployer(deployer, database=env.database_name), objects, llm)

        def validate(obj, cases, version):
            outcomes = []
            for case in cases:
                target = _guarded("postgres", run_postgres, runner, obj, case, tables, by_id)
                if target.error is None:
                    source = target.model_copy(update={"engine": "oracle"})
                else:
                    source = ExecutionResult(engine="oracle", test_id=case.test_id,
                                             return_value="stand-in: Oracle ran it without an error")
                outcomes.append(compare(case, source, target, ordered_rows=bool(case.order_by)))
            runner.rollback()
            passed, failed, errors = (sum(o.status is s for o in outcomes)
                                      for s in (TestStatus.PASSED, TestStatus.FAILED, TestStatus.ERROR))
            status = (ValidationStatus.REQUIRES_REPAIR if failed else
                      ValidationStatus.NEEDS_HUMAN if errors else ValidationStatus.PASSED)
            return ValidationResult(object_id=obj.object_id, conversion_version=version, tests=outcomes,
                                    passed=passed, failed=failed, status=status)

        yield ObjectStages(converter=converter, validate=validate, oracle_answers="recorded", stand_in=True)


@contextlib.contextmanager
def trusted(actions: list[str]) -> Iterator[None]:
    """The generated trigger actions count as registered rule actions inside the block."""
    from app.validation import actions as module

    original = module.trusted_actions
    extra = frozenset(module._normalise(a) for a in actions)
    module.trusted_actions = lambda: original() | extra
    try:
        yield
    finally:
        module.trusted_actions = original


# --------------------------------------------------------------------------- one run


def run_once(upload: Upload, *, order: list[int] | None = None, url: str | None = None) -> RunRecord:
    from app.contracts import MigrationOptions, TestCase
    from app.migration.prepared_target import PreparedTargetSchema
    from app.orchestration.pipeline import PipelineEngine
    from app.schema.active import schema_map_in_use

    url = url or admin_url()
    cases = upload.test_cases()

    def tests_for(object_id: str, with_edge_cases: bool = False) -> list:
        return [TestCase(object_id=object_id, **c) for c in cases.get(object_id, [])]

    record = RunRecord()
    sources = upload.sources(order)
    try:
        with schema_map_in_use(upload.map), trusted(upload.actions()):
            with target_for(upload, sources, url) as (env, refused):
                record.plan_refused = refused
                engine = PipelineEngine(mirror_stages, oracle_answers="recorded", label=LABEL, tests_for=tests_for,
                                        redis_check=lambda _url: None, gemini_configured=lambda: False)
                record.run = engine.run_migration(sources, MigrationOptions(), env, schema=PreparedTargetSchema(),
                                                  run_id=f"rz-{upload.seed}")
    except Exception as exc:  # noqa: BLE001 - any exception is property 2's finding
        frames = traceback.extract_tb(exc.__traceback__)
        app_frames = [f for f in frames if "/app/" in f.filename.replace("\\", "/")] or frames
        last = app_frames[-1]
        where = f"{last.filename.replace(chr(92), '/').split('/backend/')[-1]}:{last.lineno} in {last.name}"
        record.crash = f"{type(exc).__name__} at {where}: {_message(exc)}"
    return record


def _message(exc: Exception) -> str:
    """The exception's message on one line, without object ids or pydantic's dump of the input, to group by."""
    lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
    line = next((x for x in lines if x.startswith("Value error,")), lines[0] if lines else "")
    return re.sub(r"\b[a-z]+:[\w.$#]+", "<object>", line.split(" [type=")[0])[:200]


def normalised(run, *, canonical_lists: bool = False) -> str:
    """The run's JSON without volatile values; with ``canonical_lists`` every list is sorted too."""
    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items() if k not in VOLATILE}
        if isinstance(value, list):
            items = [clean(v) for v in value]
            if canonical_lists:
                items.sort(key=lambda v: json.dumps(v, sort_keys=True, default=str))
            return items
        return value

    return json.dumps(clean(run.model_dump(mode="json")), sort_keys=True, default=str)


def first_difference(a: str, b: str) -> str:
    """Where two normalised runs first differ, shortly, as a JSON path."""
    def walk(x, y, path):
        if type(x) is not type(y):
            return path
        if isinstance(x, dict):
            for k in sorted(set(x) | set(y)):
                if x.get(k) != y.get(k):
                    return walk(x.get(k), y.get(k), f"{path}.{k}")
        elif isinstance(x, list):
            if len(x) != len(y):
                return f"{path} (length {len(x)} vs {len(y)})"
            for i, (p, q) in enumerate(zip(x, y)):
                if p != q:
                    return walk(p, q, f"{path}[{i}]")
        elif x != y:
            return f"{path}: {str(x)[:80]!r} vs {str(y)[:80]!r}"
        return path

    return walk(json.loads(a), json.loads(b), "run")


# --------------------------------------------------------------------------- the properties


def check(upload: Upload, *, url: str | None = None, determinism: bool = True,
          wanted: tuple[str, ...] = PROPERTIES) -> tuple[list[Failure], dict]:
    """The property failures of ``upload``, and facts about the run (for coverage reporting)."""
    seed = upload.seed
    failures: list[Failure] = []
    first = run_once(upload, url=url)
    facts = {"statuses": first.statuses(), "must_not_pass": upload.must_not_pass(), "crash": first.crash,
             "run_status": first.run.status.value if first.run is not None else None,
             "plan_refused": first.plan_refused,
             "problems": list(first.run.problems) if first.run is not None else [],
             "uncompilable_siblings": upload.uncompilable_siblings()}
    if first.crash:
        failures.append(Failure(seed, "no_crash", first.crash, cause=f"crash: {first.crash}"))
        return failures, facts
    run = first.run
    # Whether each object's tests ran on PostgreSQL (it reached validation), and why it ended as it did.
    facts["reached"] = {o.object_id: bool(o.repair is not None and o.repair.last_validation is not None)
                        for o in run.objects}
    facts["reasons"] = {o.object_id: o.reason[:300] for o in run.objects}
    if "no_crash" in wanted:
        if run.status.value not in ("completed", "not_run") or (run.status.value == "not_run" and not run.problems):
            failures.append(Failure(seed, "no_crash", f"run ended {run.status.value} without a reason",
                                    cause="run without reason"))
        for outcome in run.objects:
            if outcome.status.value == "error" and "outside the repair loop" in outcome.reason:
                failures.append(Failure(seed, "no_crash", outcome.reason, outcome.object_id,
                                        cause=f"engine error: {outcome.reason}"))
            if outcome.repair is not None and outcome.repair.category is not None \
                    and outcome.repair.category.value == "converter_error":     # convert() turns exceptions into this
                failures.append(Failure(seed, "no_crash", outcome.reason[:300], outcome.object_id,
                                        cause="the converter raised"))
    if "every_object_reported" in wanted and not upload.raw:
        expected, found = sorted(n.object_id for n in upload.uploaded()), sorted(o.object_id for o in run.objects)
        if found != expected:
            lost, extra = sorted(set(expected) - set(found)), sorted(set(found) - set(expected))
            failures.append(Failure(seed, "every_object_reported", f"lost {lost}, not uploaded {extra}, "
                                    f"{len(found)} outcomes for {len(expected)} objects",
                                    cause="objects lost" if lost else "objects added or repeated"))
    if "no_pass_with_bad_dependency" in wanted:
        bad = upload.must_not_pass()
        for outcome in run.objects:
            if outcome.object_id in bad and outcome.status.value in ("passed", "passed_needs_review"):
                failures.append(Failure(seed, "no_pass_with_bad_dependency",
                                        f"{outcome.status.value}, but {bad[outcome.object_id]}",
                                        outcome.object_id, cause=_cause(upload, outcome.object_id, bad)))
    facts["digest"] = hashlib.sha256(normalised(run).encode()).hexdigest()     # to compare two processes' runs
    if determinism and "deterministic" in wanted:
        again = run_once(upload, url=url)
        if again.crash or normalised(again.run) != normalised(run):
            where = again.crash or first_difference(normalised(run), normalised(again.run))
            failures.append(Failure(seed, "deterministic", f"the same input twice differs at {where}",
                                    cause=f"same input differs: {_path_shape(where)}"))
        files = len(upload.files())
        if files > 1:
            reverse = run_once(upload, order=list(range(files))[::-1], url=url)
            if reverse.crash or normalised(reverse.run, canonical_lists=True) != normalised(run, canonical_lists=True):
                where = reverse.crash or first_difference(normalised(run, canonical_lists=True),
                                                          normalised(reverse.run, canonical_lists=True))
                failures.append(Failure(seed, "deterministic", f"reversed file order differs at {where}",
                                        cause=f"file order differs: {_path_shape(where)}"))
            facts["order_only"] = (not reverse.crash and normalised(reverse.run) != normalised(run)
                                   and normalised(reverse.run, canonical_lists=True)
                                   == normalised(run, canonical_lists=True))
    return failures, facts


def _path_shape(where: str) -> str:
    """A difference's path without list positions or values, to group by."""
    return re.sub(r"\[\d+\]", "[]", where.split(":")[0])


def _cause(upload: Upload, object_id: str, bad: dict[str, str]) -> str:
    """The fault variant at the root of why ``object_id`` must not pass, and whether it is its own."""
    seen = set()
    current = object_id
    while current not in seen:
        seen.add(current)
        why = bad[current]
        if why.startswith("uses ") or why.startswith("its member "):
            current = why.split()[1].rstrip(",") if why.startswith("uses ") else why.split()[2]
            continue
        own = "own" if current == object_id else "transitive"
        variant = why.split("(")[1].split(")")[0]
        kind = object_id.split(":")[0]
        return f"{variant} ({own}, {kind})"
    return "cycle"


# --------------------------------------------------------------------------- shrinking


def _remove(upload: Upload, gone: set[Name]) -> Upload:
    """``upload`` without the objects in ``gone`` and everything that uses one of them (closure)."""
    gone = set(gone)
    changed = True
    while changed:
        changed = False
        gone |= {synonym for synonym, target in upload.synonyms if target in gone}
        for r in upload.routines():
            if r.name in gone:
                continue
            refs = {s.ref for s in r.steps} | {s.seq for s in r.steps} | {r.table}
            if refs & gone:
                gone.add(r.name)
                changed = True
        for t in upload.tables:
            if t.parent in gone and t.name not in gone:
                gone.add(t.name)
                changed = True
    code = []
    for item in upload.code:
        if isinstance(item, Package):
            if item.name in gone:
                continue
            members = tuple(m for m in item.members if m.name not in gone)
            if members:
                code.append(replace(item, members=members))
        elif item.name not in gone:
            code.append(item)
    smaller = replace(upload, tables=tuple(t for t in upload.tables if t.name not in gone),
                      sequences=tuple(s for s in upload.sequences if s.name not in gone), code=tuple(code))
    used = {s.ref for r in smaller.routines() for s in r.steps}
    return replace(smaller, synonyms=tuple(pair for pair in upload.synonyms if pair[0] in used))


def _candidates(upload: Upload) -> Iterator[Upload]:
    """Smaller uploads, in a fixed order: one object fewer (with what uses it), then one step fewer,
    then the code in one file, then fewer rows."""
    for item in reversed(upload.code):
        yield _remove(upload, {item.name})
        if isinstance(item, Package):
            for m in item.members:
                yield _remove(upload, {m.name})
    for s in reversed(upload.sequences):
        yield _remove(upload, {s.name})
    for t in reversed(upload.tables):
        yield _remove(upload, {t.name})
    from tests.randomised.generator import _replace_routine

    for r in upload.routines():
        keep_one = r.name.kind in ("function",) or r.name.kind == "view"
        for i, step in enumerate(r.steps):
            if r.name.kind == "view" and step.op == "from":
                continue
            if r.name.kind == "trigger" and step.op in ("set_new", "audit"):
                continue
            rest = r.steps[:i] + r.steps[i + 1:]
            if keep_one and not any(s.op in ("count", "sum", "call", "const", "dyn_select", "open_for", "from")
                                    for s in rest):
                continue
            if r.name.kind == "procedure" and not rest:
                continue
            yield _replace_routine(upload, r, replace(r, steps=rest))
    if len({item.file for item in upload.code}) > 1:
        yield replace(upload, code=tuple(replace(i, file=0) for i in upload.code))
    if upload.ddl_split:
        yield replace(upload, ddl_split=False)
    for t in upload.tables:
        if len(t.rows) > 1:
            smaller = replace(t, rows=t.rows[:1])
            yield replace(upload, tables=tuple(smaller if x == t else x for x in upload.tables))


def size(upload: Upload) -> int:
    return (len(upload.tables) + len(upload.sequences) + len(upload.routines())
            + sum(len(r.steps) for r in upload.routines()) + sum(len(t.rows) for t in upload.tables)
            + len({i.file for i in upload.code}) + int(upload.ddl_split))


def shrink(upload: Upload, still_fails: Callable[[Upload], bool], *, budget: int = 300) -> tuple[Upload, int]:
    """The smallest upload found that still fails, by greedy deterministic reduction; and the checks used.
    A candidate is kept if it is smaller and ``still_fails``; the search restarts from it."""
    checks = 0
    current = upload
    improved = True
    while improved and checks < budget:
        improved = False
        for candidate in _candidates(current):
            if size(candidate) >= size(current) or not candidate.routines():
                continue
            if not any(t.name.schema == UPLOAD_SCHEMA for t in candidate.tables):
                continue
            checks += 1
            if still_fails(candidate):
                current, improved = candidate, True
                break
            if checks >= budget:
                break
    return current, checks


def fails_like(failure: Failure, *, url: str | None = None) -> Callable[[Upload], bool]:
    """A predicate for shrink: the candidate breaks the same property with the same cause."""
    def predicate(candidate: Upload) -> bool:
        found, _ = check(candidate, url=url, determinism=failure.property == "deterministic",
                         wanted=(failure.property,))
        return any(f.property == failure.property and f.cause == failure.cause for f in found)
    return predicate
