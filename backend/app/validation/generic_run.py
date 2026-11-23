"""The M2 generated tests in a migration run (DRAFT): advisory, after the engine's run.

``scripts/migrate.py --with-generated`` runs this once the engine has converted and tested
every object. It changes no object's status, starts no repair and calls no Gemini: the
golden tests still decide passed / needs_human. What it adds is a second opinion per object,
the generated cases (generic.py) run on live Oracle and on the deployed conversion, each
difference classed by 7c's triage, written next to the run as ``generated_tests.json``.

Why advisory: some differences are known and not defects (an error-code mapping awaiting a
decision, out-of-contract inputs), and letting them fail an object would send it to repair
or to a human for nothing. Whether generated cases should gate the status is an M2 decision.

Only objects that passed (or await sign-off) are run: anything else has no conversion that
stood up to the golden tests, so a difference there would say nothing new. Oracle runs as
the recorder does it: a fresh session after any case that ended in an error.
"""

from __future__ import annotations

import contextlib
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from app.contracts import IRObject, ObjectStatus, ObjectType
from app.contracts.models import ExecutionResult, TestCase
from app.validation import generic

RUN_STATUSES = (ObjectStatus.PASSED, ObjectStatus.PASSED_NEEDS_REVIEW)


@dataclass
class Difference:
    test_id: str
    object_id: str
    failure_class: str
    in_contract: bool
    reason: str
    inputs: dict


@dataclass
class GeneratedReport:
    generator_version: str
    cases: int = 0
    per_object: dict[str, dict] = field(default_factory=dict)   # object_id -> {cases, passed, differences}
    differences: list[Difference] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)         # object_id -> why not run

    def as_json(self) -> dict:
        from app.validation.edge_corpus import _encode

        return {"generator_version": self.generator_version, "cases": self.cases, "per_object": self.per_object,
                "skipped": self.skipped, "advisory": True,
                "differences": [{**d.__dict__, "inputs": _encode(d.inputs)} for d in self.differences]}


def run_generated(
    objects: list[IRObject],
    statuses: dict[str, ObjectStatus],
    *,
    oracle_connect: Callable[[], object],
    postgres_runner,
    run_oracle=None,
    run_postgres=None,
) -> GeneratedReport:
    """Generate from a sample of Oracle's data, run each case on both engines, class differences."""
    from app.validation import triage
    from app.validation.comparator import compare
    from app.validation.harness import _guarded

    if run_oracle is None:
        from app.validation.oracle_runner import run_oracle
    if run_postgres is None:
        from app.validation.postgres_runner import run_postgres

    by_id = {o.object_id: o for o in objects}
    tables = sorted(o.name.lower() for o in objects if o.type == ObjectType.TABLE)
    noise = generic.noise_columns(objects)
    routing = triage.routing_reasons(objects)
    report = GeneratedReport(generator_version=generic.GENERATOR_VERSION)

    ora = oracle_connect()
    try:
        data = generic.sample_data(ora.cursor(), generic.sample_columns(objects),
                                   templates=generic.templates_for(objects))
        ora.rollback()
        generated = generic.generate(objects, generic.columns_of(objects), data)
        for object_id, cases in generated.items():
            status = statuses.get(object_id)
            if status not in RUN_STATUSES:
                report.skipped[object_id] = f"not run: {status.value if status else 'not in the run'}"
                continue
            found: list[Difference] = []
            for case in cases:
                obj = by_id[object_id]
                source = _guarded("oracle", run_oracle, ora, obj, case, tables, by_id)
                if source.error:
                    with contextlib.suppress(Exception):
                        ora.close()
                    ora = oracle_connect()
                target = _guarded("postgres", run_postgres, postgres_runner, obj, case, tables, by_id)
                difference = _judge(case, source, target, obj, noise, routing, compare, triage)
                if difference:
                    found.append(difference)
            postgres_runner.rollback()
            report.cases += len(cases)
            report.differences += found
            report.per_object[object_id] = {"cases": len(cases), "passed": len(cases) - len(found),
                                            "differences": len(found)}
    finally:
        with contextlib.suppress(Exception):
            ora.close()
    return report


def _judge(case: TestCase, source: ExecutionResult, target: ExecutionResult, obj: IRObject, noise, routing,
           compare, triage) -> Difference | None:
    outcome = compare(case, source, target, ordered_rows=bool(case.order_by), masked_columns=noise)
    result = triage.classify(case, outcome, object_name=obj.name, routing=routing)
    if result is None:
        return None
    return Difference(case.test_id, case.object_id, result.failure_class.value, result.in_contract,
                      result.reason[:500], dict(case.inputs))


def summary_lines(report: GeneratedReport, names: dict[str, str]) -> Iterable[str]:
    """What migrate.py prints: one line per object, then the differences by class."""
    yield (f"Generated tests (M2 draft, advisory: statuses above are unchanged): {report.cases} case(s), "
           f"{len(report.differences)} difference(s) from Oracle.")
    for object_id, counts in sorted(report.per_object.items()):
        yield f"  {names.get(object_id, object_id):22} {counts['cases']:>4} cases, {counts['differences']} differ"
    for object_id, why in sorted(report.skipped.items()):
        yield f"  {names.get(object_id, object_id):22} {why}"
    classes = Counter((d.failure_class, d.in_contract) for d in report.differences)
    for (cls, in_contract), n in sorted(classes.items()):
        yield f"  {n} x {cls}{'' if in_contract else ' (out of contract)'}"
