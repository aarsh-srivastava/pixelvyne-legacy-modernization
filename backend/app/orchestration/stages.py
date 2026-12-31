"""What the engine converts and tests with, per run (M1 step A).

``run_migration`` (pipeline.py) does not open connections itself: it asks a stages factory
for an ``ObjectStages`` (a converter, a validate function and where Oracle's answers come
from) inside a ``with`` block, so connections close when the run ends, and tests can pass
fakes. Two factories:

* ``live_stages``: Oracle live (oracledb, as env.oracle_user) and PostgreSQL as pv_deployer
  and pv_runner: what run_repair.py --converter real did, and what scripts/migrate.py does.
* ``live_stages_with(dialect=...)``: the same for any source dialect (decision 14): its
  session, converter and error classes come from the dialect.
* ``recorded_stages``: PostgreSQL only; Oracle's side of every test is its recorded answer
  (ORACLE_EXPECTED, checked against live Oracle 23 by scripts/run_validation.py). Used by
  build_run_fixture.py and the integration tests, where no Oracle is available.

``llm`` is the Gemini fallback the converter may call (None: Gemini off). Neither factory
creates one: the engine does, behind the request budget.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import ContextManager, Literal

from app.contracts import (
    Converter,
    IRObject,
    MigrationOptions,
    ObjectType,
    TargetEnvironment,
    TestCase,
    TestStatus,
    ValidationResult,
    ValidationStatus,
)
from app.validation.golden_tests import MASKED_COLUMNS, golden_tests_for

ValidateFn = Callable[[IRObject, list[TestCase], int], ValidationResult]


@dataclass
class ObjectStages:
    converter: Converter
    validate: ValidateFn
    oracle_answers: Literal["live", "recorded"]
    stand_in: bool = False          # True when the converter or validation is a stand-in or fake


StagesFactory = Callable[[TargetEnvironment, list[IRObject], MigrationOptions, object], ContextManager[ObjectStages]]


def cases_for(object_id: str, with_edge_cases: bool = False) -> list[TestCase]:
    """The golden tests, plus (step 7d) the object's generated cases, golden first."""
    cases = list(golden_tests_for(object_id))
    if with_edge_cases:
        from app.validation.generators import generate

        cases += [c for c in generate() if c.object_id == object_id]
    return cases


def fix_check_cases(object_id: str, sources: list | None = None) -> list[TestCase]:
    """What a human fix of ``object_id`` is judged by (org_chart Option C, 8 Dec): its golden tests plus
    its generated cases that a fix can and must pass, golden first.

    The generated cases are added only when Oracle's recording of them applies to these ``sources``:
    the uploaded files are, text for text, the ones recorded on Oracle (edge_corpus.json's header). Any
    other upload has no recorded answers for them, so its fix is judged by the golden tests, as before.
    Left out even then: out-of-contract cases (their differences are reported, not fixed, without a
    separate decision: Aarsh, 16 Nov), and known non-passes that are not translation defects (an
    error-mapping gap is the harness's, so no fix could ever pass it). A translation defect such as
    DEF-7c-1 stays in: a fix has to cure it."""
    from app.validation.edge_catalogue import KNOWN_NON_PASSES
    from app.validation.generators import generate

    golden = list(golden_tests_for(object_id))
    if sources is None or not recording_applies_to(sources):
        return golden

    def counts(case: TestCase) -> bool:
        known = KNOWN_NON_PASSES.get(case.test_id)
        return (case.generation is not None and case.generation.in_contract
                and (known is None or known[0] == "translation_defect"))

    return golden + [c for c in generate() if c.object_id == object_id and counts(c)]


def recording_applies_to(sources: list) -> bool:
    """True if ``sources`` are the files edge_corpus.json was recorded for (names and text, CRLF as LF)."""
    import hashlib
    import json

    from app.validation import edge_corpus

    if not edge_corpus.DEFAULT_CORPUS.exists():
        return False
    recorded = json.loads(edge_corpus.DEFAULT_CORPUS.read_text(encoding="utf-8"))["header"].get("sources") or {}
    uploaded = {s.name: hashlib.sha256(s.text.replace("\r\n", "\n").encode()).hexdigest() for s in sources}
    return bool(recorded) and uploaded == recorded


def _edge_recording():
    """Oracle's recorded answers to the generated cases (edge_corpus.json, Oracle 23.26.3, 16 Nov), and why
    they cannot be used (None if they can). The corpus must match the current generator (version, seed,
    budget, case set) and its own results checksum; otherwise it is never used and a generated case
    fails closed. (Which uploads it applies to is decided by recording_applies_to.)"""
    from app.validation import edge_corpus, generators

    path = edge_corpus.DEFAULT_CORPUS
    if not path.exists():
        return None, f"{path.name} is not recorded"
    corpus = edge_corpus.load(path)
    cases = generators.generate()
    expected = {"format": edge_corpus.CORPUS_FORMAT, "generator_version": generators.GENERATOR_VERSION,
                "seed": generators.DEFAULT_SEED, "budget": generators.DEFAULT_BUDGET,
                "case_set_hash": generators.case_set_hash(cases)}
    for key, value in expected.items():
        if corpus.header.get(key) != value:
            return None, f"{path.name} header {key!r} differs from the current generator; re-record it on Oracle"
    if corpus.header.get("results_sha256") != edge_corpus.results_digest(corpus.results):
        return None, f"{path.name} results do not match their checksum (changed after recording)"
    return corpus, None


def _tables(objects: list[IRObject]) -> list[str]:
    """The tables every test watches, by key (validation/table_names.py): ``employees``, ``hr.employees``.
    A table of a schema the map leaves out has no PostgreSQL table to watch (its users go to review), and
    a table declared with a quoted, case-sensitive name is not watched either (features.quoted_case_names),
    nor any other table that cannot be migrated, because of a column type or where its foreign keys lead
    (table_support): the plan does not create it (21 Dec validation, 28 Dec audit)."""
    from app.contracts.object_ids import parse_object_id
    from app.schema.active import active_schema_map
    from app.validation.table_names import key_of_object

    from app.migration.table_support import tables_that_cannot_migrate

    schema_map, skipped = active_schema_map(), tables_that_cannot_migrate(objects)
    return sorted(key_of_object(o.object_id) for o in objects
                  if o.type == ObjectType.TABLE and parse_object_id(o.object_id).schema in schema_map
                  and o.object_id not in skipped)      # "Emp" would be watched as EMP / emp: never


def live_stages_with(oracledb=None, psycopg=None, dialect=None) -> StagesFactory:
    """live_stages with the driver modules given (run_repair.py's tests pass stand-ins), or
    with another source dialect (decision 14; ``oracledb`` is then ignored)."""
    if dialect is None:
        from app.orchestration.oracle_dialect import OracleDialect

        dialect = OracleDialect(driver=oracledb)

    @contextlib.contextmanager
    def stages(env, objects, options, llm) -> Iterator[ObjectStages]:
        with _live(env, objects, llm, dialect, psycopg) as opened:
            yield opened
    return stages


@contextlib.contextmanager
def _live(env: TargetEnvironment, objects: list[IRObject], llm, dialect, psycopg) -> Iterator[ObjectStages]:
    """The source through the dialect (its session, converter and error classes), PostgreSQL
    as pv_deployer and pv_runner."""
    if psycopg is None:
        import psycopg

    from app.migration.postgres_deployer import PostgresDeployer
    from app.validation.harness import validate_with

    by_id, tables = {o.object_id: o for o in objects}, _tables(objects)
    with dialect.source_session(env) as run_source, \
            psycopg.connect(env.deployer_url.get_secret_value()) as deployer, \
            psycopg.connect(env.runner_url.get_secret_value()) as runner:

        def validate(obj: IRObject, cases: list[TestCase], version: int) -> ValidationResult:
            return validate_with(run_source, runner, obj, cases, conversion_version=version, watch_tables=tables,
                                 masked_columns=MASKED_COLUMNS, objects=by_id, categorize_source=dialect.categorize)

        # The deployer re-checks the connection against the configured name before every deploy.
        converter = dialect.translator(PostgresDeployer(deployer, database=env.database_name), objects, llm)
        yield ObjectStages(converter=converter, validate=validate, oracle_answers="live")


live_stages: StagesFactory = live_stages_with()


def recorded_validate(runner, objects: dict[str, IRObject], tables: list[str]) -> ValidateFn:
    """Validate as harness.validate_object does, with Oracle's side from its recorded answers: the answer
    key (EXPECTED.md) for golden tests, and the Oracle 23 recording (edge_corpus.json) for generated
    cases, judged as the live harness judges them. A case with no usable recorded answer is an ERROR."""
    from app.contracts.models import ExecutionError, ExecutionResult, FieldDiff, TestOutcome
    from app.validation.answer_key import judge
    from app.validation.comparator import compare
    from app.validation.golden_tests import ORACLE_EXPECTED
    from app.validation.harness import _guarded
    from app.validation.postgres_runner import run_postgres

    recording: list = []   # loaded on the first generated case only

    def one(obj: IRObject, case: TestCase) -> TestOutcome:
        target = _guarded("postgres", run_postgres, runner, obj, case, tables, objects)
        if case.test_id in ORACLE_EXPECTED:
            return judge(case, target, MASKED_COLUMNS)
        if not recording:
            recording.append(_edge_recording())
        corpus, why = recording[0]
        source = corpus.results.get(case.test_id) if corpus is not None else None
        if source is None:
            reason = why or f"edge_corpus.json has no Oracle answer for {case.test_id}"
            missing = ExecutionResult(engine="oracle", test_id=case.test_id,
                                      error=ExecutionError(code="HARNESS", message=f"no recorded Oracle answer: {reason}"))
            return TestOutcome(test_id=case.test_id, status=TestStatus.ERROR, source=missing, target=target,
                               diffs=[FieldDiff(path="harness.source", target_value=reason, kind="error")])
        return compare(case, source, target, ordered_rows=bool(case.order_by), masked_columns=MASKED_COLUMNS)

    def validate(obj: IRObject, cases: list[TestCase], version: int) -> ValidationResult:
        outcomes = [one(obj, case) for case in cases]
        runner.rollback()
        passed, failed, errors = (sum(o.status is s for o in outcomes)
                                  for s in (TestStatus.PASSED, TestStatus.FAILED, TestStatus.ERROR))
        status = (ValidationStatus.REQUIRES_REPAIR if failed else
                  ValidationStatus.NEEDS_HUMAN if errors else ValidationStatus.PASSED)
        return ValidationResult(object_id=obj.object_id, conversion_version=version, tests=outcomes,
                                passed=passed, failed=failed, status=status)
    return validate


@contextlib.contextmanager
def recorded_stages(env: TargetEnvironment, objects: list[IRObject], options: MigrationOptions,
                    llm) -> Iterator[ObjectStages]:
    import psycopg

    from app.migration.postgres_deployer import PostgresDeployer
    from app.orchestration.oracle_dialect import ORACLE   # the recorded answers are Oracle's

    by_id = {o.object_id: o for o in objects}
    with psycopg.connect(env.deployer_url.get_secret_value()) as deployer, \
            psycopg.connect(env.runner_url.get_secret_value()) as runner:
        converter = ORACLE.translator(PostgresDeployer(deployer, database=env.database_name), objects, llm)
        yield ObjectStages(converter=converter, validate=recorded_validate(runner, by_id, _tables(objects)),
                           oracle_answers="recorded")
