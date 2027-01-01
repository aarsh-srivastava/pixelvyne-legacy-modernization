"""Assemble a MigrationRun (contract 0.11) from what the engine's stages produced.

The engine's own side of the contract: it knows each object's route and turns repair runs,
schema outcomes and Gemini call records into ObjectOutcomes. ``build_migration_run`` gives
every discovered object exactly one outcome or raises: an object with no repair run, no
schema outcome and no stated reason is a silent skip, which is a bug in the caller.

Used by scripts/build_run_fixture.py today, and by run_migration (M1) next.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict
from datetime import datetime
from typing import Literal

from app.contracts.pipeline import SUCCESS, TRIGGER_NOTE
from app.contracts import (
    GeminiCall,
    IRObject,
    MigrationOptions,
    MigrationRun,
    ObjectOutcome,
    ObjectStatus,
    ObjectType,
    ReadinessReport,
    RepairRun,
    RepairTicket,
    Route,
    RunMetrics,
    RunStatus,
    SchemaMigrationResult,
    SourceFile,
    status_for_repair,
    status_for_schema,
)
from app.contracts.readiness import redact
from app.migration.caught_errors import RoutineEffects
from app.migration.features import Handling, package_symbols, column_types, detect_features, known_names, quoted_case_names
from app.migration.sequence_flow import generated_columns

_ROUTE_BY_HANDLING = {Handling.RULE: Route.RULES, Handling.LLM: Route.GEMINI, Handling.REVIEW: Route.REVIEW}
#: Why a package is never converted on its own (the converter's D1 decision).
PACKAGE_REASON = "Not deployed on its own: its members are converted, deployed and tested one by one (D1)."


def routes_for(objects: Iterable[IRObject]) -> dict[str, Route]:
    """Each object's route, classified the way the converter classifies it (features.py).

    Same context as the converter, readiness and triage: the packages and the uploaded objects'
    names. Without the names, a call from one uploaded function to another was an "unknown
    construct", so the route said review while the converter converted it by rules, and a passing
    object then broke the contract (a review route cannot pass): the whole run failed (H1, 10 Dec).
    """
    objects = list(objects)
    names = known_names(objects)
    packages = package_symbols(objects)
    columns = column_types(objects)
    unsupported, generated = quoted_case_names(objects), generated_columns(objects)
    effects = RoutineEffects(objects)
    routes = {}
    for obj in objects:
        if obj.type in (ObjectType.TABLE, ObjectType.SEQUENCE):
            routes[obj.object_id] = Route.SCHEMA
        elif obj.type == ObjectType.PACKAGE:
            routes[obj.object_id] = Route.NONE
        else:
            handling = detect_features(obj.source_code, package=obj.package, packages=packages,
                                       names=names, columns=columns, references=[obj.object_id, *obj.depends_on],
                                       unsupported=unsupported, effects=effects, generated=generated).handling
            routes[obj.object_id] = _ROUTE_BY_HANDLING[handling]
    return routes


def _redact_strings(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _redact_strings(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_redact_strings(v) for v in value)
    return value


def redacted_outcome(outcome: ObjectOutcome) -> ObjectOutcome:
    """The outcome with every credential-shaped text blanked (contract redact()): converted
    code, compiler and test messages, reasons, test values. The run is serialised to the API,
    the stored run, the reports and the CLI's run file; none of them may carry a password the
    customer's code holds (security test of every serialised output, 27 Nov). The deployed
    object itself is not changed: only the record of it."""
    dumped = outcome.model_dump(mode="python")
    cleaned = _redact_strings(dumped)
    return outcome if cleaned == dumped else ObjectOutcome.model_validate(cleaned)


def gemini_calls(records: Iterable) -> list[GeminiCall]:
    """llm_service.CallRecords (dataclasses) as contract GeminiCalls."""
    return [GeminiCall(**asdict(r)) for r in records]


def _naming_triggers(outcomes: list[ObjectOutcome], objects: list[IRObject]) -> list[ObjectOutcome]:
    """A table or view passes without its trigger, which it does not rely on; its own reason then says that the
    trigger did not pass, so that its line alone does not read as if everything on it worked."""
    statuses = {o.object_id: o.status for o in outcomes}
    missing: dict[str, list[str]] = {}
    for obj in sorted(objects, key=lambda o: o.object_id):
        if obj.trigger is not None and statuses[obj.object_id] not in SUCCESS:
            missing.setdefault(obj.trigger.table, []).append(f"{obj.object_id} ({statuses[obj.object_id].value})")
    return [o if o.object_id not in missing or o.status not in SUCCESS else o.model_copy(update={"reason": (
        f"{o.reason}{TRIGGER_NOTE}{', '.join(missing[o.object_id])} did not pass")}) for o in outcomes]


def build_migration_run(
    *,
    run_id: str,
    started_at: datetime,
    finished_at: datetime,
    engine: str,
    stand_in: bool,
    oracle_answers: Literal["live", "recorded"],
    options: MigrationOptions,
    sources: list[SourceFile],
    objects: list[IRObject],
    routes: Mapping[str, Route] | None = None,
    schema_result: SchemaMigrationResult,
    repairs: Mapping[str, RepairRun],
    calls: Mapping[str, list[GeminiCall]] | None = None,
    not_converted: Mapping[str, str] | None = None,
    blocked_by: Mapping[str, list[str]] | None = None,
    errors: Mapping[str, str] | None = None,
    problems: list[str] | None = None,
    status: RunStatus = RunStatus.COMPLETED,
    readiness: ReadinessReport,
    needs_sign_off: Collection[str] = (),
    make_tickets: Callable[[list[ObjectOutcome]], list[RepairTicket]] | None = None,
) -> MigrationRun:
    """One outcome per object, then the run (whose validator checks every promise again).

    ``not_converted`` gives the reason for each object deliberately left alone (packages need
    none: PACKAGE_REASON); ``errors`` the reason for each object the engine failed on outside
    the repair loop (status error). When ``status`` is not_run, every routine and view is
    not_converted with the run's problems as the reason. ``readiness`` (0.8) is passed through
    as built; ``make_tickets`` gets the outcomes and returns the tickets (readiness.build_tickets).
    The run's validator checks both against the outcomes. ``needs_sign_off``: the tables and sequences
    that are ready, but whose full definition nobody read; the schema result says why.
    """
    calls, not_converted, blocked_by = calls or {}, dict(not_converted or {}), blocked_by or {}
    errors = errors or {}
    routes = routes if routes is not None else routes_for(objects)   # the dialect's routes (decision 14)
    outcomes = []
    for obj in objects:
        route, base = routes[obj.object_id], {"object_id": obj.object_id, "type": obj.type,
                                              "source_file": obj.source_file}
        schema = schema_result.outcome(obj.object_id) if route is Route.SCHEMA else None
        repair = repairs.get(obj.object_id)
        if route is Route.SCHEMA:
            if schema is None:
                raise ValueError(f"no schema outcome for {obj.object_id}")
            ends = status_for_schema(schema)
            if ends is ObjectStatus.PASSED and obj.object_id in needs_sign_off:
                ends = ObjectStatus.PASSED_NEEDS_REVIEW
            outcomes.append(ObjectOutcome(**base, route=route, status=ends, reason=schema.reason))
        elif status in (RunStatus.NOT_RUN, RunStatus.FAILED):
            outcomes.append(ObjectOutcome(**base, route=route, status=ObjectStatus.NOT_CONVERTED,
                                          reason=("Not converted: the run did not start. " if status is RunStatus.NOT_RUN else
                                                  "Not converted: the tables could not be migrated. ") + "; ".join(problems or [])))
        elif obj.object_id in errors:   # the engine failed on it outside the repair loop (always unexplained, A16)
            outcomes.append(ObjectOutcome(**base, route=route, status=ObjectStatus.ERROR, reason=errors[obj.object_id],
                                          gemini_calls=calls.get(obj.object_id, [])))   # sent before it failed
        elif repair is not None:
            outcomes.append(ObjectOutcome(**base, route=route, status=status_for_repair(repair), reason=repair.reason,
                                          category=repair.category, repair=repair,
                                          gemini_calls=calls.get(obj.object_id, [])))
        elif obj.type == ObjectType.PACKAGE or obj.object_id in not_converted:
            outcomes.append(ObjectOutcome(**base, route=route, status=ObjectStatus.NOT_CONVERTED,
                                          reason=not_converted.get(obj.object_id, PACKAGE_REASON),
                                          blocked_by=blocked_by.get(obj.object_id, [])))
        else:
            raise ValueError(f"{obj.object_id} has no repair run, schema outcome or reason: a silent skip")
    if status is RunStatus.COMPLETED:
        outcomes = _naming_triggers(outcomes, objects)
    outcomes = [redacted_outcome(o) for o in outcomes]
    problems = [redact(p) for p in problems or []]
    return MigrationRun(
        run_id=run_id, status=status, started_at=started_at, finished_at=finished_at, engine=engine,
        stand_in=stand_in, oracle_answers=oracle_answers, options=options, sources=[s.ref() for s in sources],
        discovered=[o.object_id for o in objects], schema_result=schema_result, objects=outcomes,
        problems=problems, metrics=RunMetrics.of(outcomes, schema_result, len(objects)),
        readiness=readiness, tickets=make_tickets(outcomes) if make_tickets else [],
    )
