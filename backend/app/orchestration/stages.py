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


def _tables(objects: list[IRObject]) -> list[str]:
    return sorted(o.name.lower() for o in objects if o.type == ObjectType.TABLE)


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
    """Validate as harness.validate_object does, with Oracle's side from its recorded answers."""
    from app.validation.answer_key import judge
    from app.validation.harness import _guarded
    from app.validation.postgres_runner import run_postgres

    def validate(obj: IRObject, cases: list[TestCase], version: int) -> ValidationResult:
        outcomes = [judge(case, _guarded("postgres", run_postgres, runner, obj, case, tables, objects), MASKED_COLUMNS)
                    for case in cases]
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
