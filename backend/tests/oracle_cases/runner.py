"""Run the Oracle case collection through PixelVyne's real analysis and pipeline, and judge each object.

Two levels, both deterministic (no random order, no Gemini, no Oracle; the clock only for masked columns, see server_clock):

* ``observe_analysis``: orchestration.pipeline.analyse (parser, dependency graph, routes, readiness), with
  the case's schema map in force. No database.
* ``observe_pipeline``: PipelineEngine.run_migration on a throwaway PostgreSQL database, the way the demo
  engine runs it: the real converter (rules; Gemini off), the restricted deployer, the repair loop and
  validation as pv_runner, with Oracle's side of each test written by hand in the case (``test:`` lines),
  never computed by PostgreSQL. The target's tables and sequences are created by the product's own planner
  (schema/ddl.plan_schema) from the case's DDL, as tests/test_multi_schema_pipeline.py does; a case with
  ``target: sample`` runs through demo_engine.run_demo_migration exactly (sample tables, golden tests).

``judge_analysis`` and ``judge_pipeline`` compare an observation with the case's expectations and return
verdicts, most serious kind first (KINDS):

    silent_drop            an object of the upload is in no result and no finding says so
    incorrect_pass         passed although it must not pass, or converted and deployed (passed_needs_review)
                           although it must be stopped
    crash                  an exception, an error outcome, or a run the contract validator rejected
    wrong_conversion       a hand-written test failed, or the converted code failed on PostgreSQL: it behaves
                           differently from Oracle (untested, the object would end passed_needs_review)
    test_order             the test ran before the other half of a dependency cycle was deployed; the converted
                           code itself is not shown to be wrong
    comparator_gap         both databases raised the equivalent error, but the comparator has no common category
    unnecessary_refusal    refused although a correct conversion is plausible and supported
    analysis               the analysis differs from the case (objects, routes, dependencies, findings)
    other                  any other difference (run status, a pass expected but not tested ...)
"""

from __future__ import annotations

import contextlib
import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any, NamedTuple

from tests.oracle_cases.catalogue import CLOCK, Case

PASSWORDS = {"pv_deployer": "pv_deployer", "pv_runner": "pv_runner"}   # as tests/target_pg.py
KINDS = ("silent_drop", "incorrect_pass", "crash", "wrong_conversion", "test_order", "comparator_gap",
         "unnecessary_refusal", "analysis", "other")
#: Oracle error, PostgreSQL SQLSTATE: the same event, for which the product's comparator has no common category.
EQUIVALENT_ERRORS = frozenset({("ORA-06502", "22003"), ("ORA-06592", "20000")})


class Verdict(NamedTuple):
    """One difference between a case and what the product did. ``object_id`` is "" for the whole upload or run."""

    kind: str
    object_id: str
    text: str


def sources_of(case: Case) -> list:
    from app.contracts import SourceFile

    return [SourceFile.of(name, text) for name, text in case.files.items()]


@contextlib.contextmanager
def schema_map_of(case: Case) -> Iterator[None]:
    if case.schema_map is None:
        yield
        return
    from app.schema.active import schema_map_in_use

    with schema_map_in_use(case.schema_map):
        yield


def _crash(exc: BaseException) -> str:
    """The exception's type and frames (app.safe_errors, never its message), paths relative to the repository."""
    from pathlib import Path

    from app.safe_errors import describe

    root = str(Path(__file__).resolve().parents[3])
    return describe(exc).replace(root + "/", "").replace(root, "")


# --- analysis -------------------------------------------------------------------------------------------


def observe_analysis(case: Case) -> dict[str, Any]:
    """What analyse() makes of the case: per object its type, route, dependencies, readiness and findings."""
    from app.contracts import MigrationInputError
    from app.orchestration.pipeline import analyse
    from app.schema.schema_map import SchemaMapError

    try:
        with schema_map_of(case):
            analysis = analyse(sources_of(case))
    except (MigrationInputError, SchemaMapError) as exc:     # refused with a reason: an outcome, not a crash
        return {"input": "refused", "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 - a crash is an observation
        return {"crash": _crash(exc)}
    readiness = {e.object_id: e for e in analysis.readiness.objects}
    findings: dict[str, list[str]] = {}
    for finding in analysis.readiness.findings:
        findings.setdefault(finding.object_id, []).append(finding.code.value)
    objects = {}
    for obj in analysis.objects:
        entry = readiness.get(obj.object_id)
        objects[obj.object_id] = {
            "route": analysis.routes[obj.object_id].value,
            "depends_on": sorted(obj.depends_on),
            "can_proceed": entry.can_proceed if entry else None,
            "findings": sorted(set(findings.get(obj.object_id, []))),
        }
    return {"input": "accepted", "objects": dict(sorted(objects.items()))}


def judge_analysis(case: Case, seen: dict[str, Any]) -> list[Verdict]:
    """Every way the analysis differs from the case."""
    if "crash" in seen:
        return [Verdict("crash", "", f"analyse() raised {seen['crash']}")]
    if case.input_refused:
        return [] if seen["input"] == "refused" else [
            Verdict("incorrect_pass", "", "the upload was accepted; it must be refused")]
    if seen["input"] == "refused":
        return [Verdict("unnecessary_refusal", "", f"the whole upload was refused: {seen['reason']}")]
    out: list[Verdict] = []
    objects = seen["objects"]
    for object_id in sorted(set(case.expect) - set(objects)):
        out.append(Verdict("silent_drop", object_id, "not discovered: it is in no result and no finding names it"))
    for object_id in sorted(set(objects) - set(case.expect)):
        out.append(Verdict("analysis", object_id, "discovered, but the upload has no such object"))
    for object_id, route in case.routes.items():
        if object_id in objects and objects[object_id]["route"] != route:
            out.append(Verdict("analysis", object_id, f"route {objects[object_id]['route']}, expected {route}"))
    for a, b in case.deps:
        if a in objects and b not in objects[a]["depends_on"]:
            out.append(Verdict("analysis", a, f"does not depend on {b} (depends on {objects[a]['depends_on']})"))
    for a, b in case.nodeps:
        if a in objects and b in objects[a]["depends_on"]:
            out.append(Verdict("analysis", a, f"depends on {b}, which it does not use"))
    for object_id, code in case.findings:
        if object_id in objects and code not in objects[object_id]["findings"]:
            out.append(Verdict("analysis", object_id, f"no {code} finding (has {objects[object_id]['findings']})"))
    for object_id in case.blocked:
        if object_id in objects and objects[object_id]["can_proceed"]:
            out.append(Verdict("analysis", object_id, "can proceed; the readiness report must stop it"))
    return out


# --- pipeline -------------------------------------------------------------------------------------------


def _source_answer(test) -> Any:
    from app.contracts.models import ExecutionError, ExecutionResult, TableDiff

    oracle = test.oracle
    error = oracle.get("error")
    return ExecutionResult(
        engine="oracle", test_id=test.test_id, return_value=oracle.get("return"), out_params=oracle.get("out", {}),
        rows=oracle.get("rows"), table_diffs=[TableDiff(**d) for d in oracle.get("table_diffs", [])],
        error=ExecutionError(code=error["code"], message=error.get("message", error["code"])) if error else None)


def test_cases_for(case: Case):
    """The engine's tests_for: the case's hand-written tests only (never the sample's golden tests)."""
    from app.contracts import TestCase

    by_object: dict[str, list] = {}
    for t in case.tests:
        by_object.setdefault(t.object_id, []).append(TestCase(
            test_id=t.test_id, object_id=t.object_id, description=t.description or "hand-written case test",
            inputs=t.inputs, fixture_rows=t.fixture_rows, order_by=list(t.order_by), action=t.action,
            origin="golden"))

    def tests_for(object_id: str, with_edge_cases: bool = False) -> list:
        return list(by_object.get(object_id, []))
    return tests_for


def hand_answer_stages(case: Case):
    """recorded_stages with Oracle's answers from the case: the real converter and deployer, PostgreSQL as
    pv_runner, compared by the product's comparator (as tests/test_multi_schema_pipeline.py does)."""
    answers = {t.test_id: t for t in case.tests}

    @contextlib.contextmanager
    def stages(env, objects, options, llm):
        import psycopg

        from app.contracts import TestStatus, ValidationResult, ValidationStatus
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
                for test_case in cases:
                    masked = answers[test_case.test_id].masked
                    started = server_clock(env) if masked else None
                    target = _guarded("postgres", run_postgres, runner, obj, test_case, tables, by_id)
                    source = _source_answer(answers[test_case.test_id])
                    if masked:
                        target = clock_marked(target, masked, (started, server_clock(env)))
                    outcomes.append(compare(test_case, source, target, ordered_rows=bool(test_case.order_by)))
                runner.rollback()
                failed = sum(o.status is TestStatus.FAILED for o in outcomes)
                errors = sum(o.status is TestStatus.ERROR for o in outcomes)
                return ValidationResult(
                    object_id=obj.object_id, conversion_version=version, tests=outcomes,
                    passed=len(outcomes) - failed - errors, failed=failed,
                    status=(ValidationStatus.REQUIRES_REPAIR if failed else
                            ValidationStatus.NEEDS_HUMAN if errors else ValidationStatus.PASSED))

            yield ObjectStages(converter=converter, validate=validate, oracle_answers="recorded", stand_in=True)
    return stages


@contextlib.contextmanager
def case_actions_trusted(case: Case) -> Iterator[None]:
    """The case's own trigger actions added to the trusted set (validation/actions.py) for this run only.

    They are statements committed in this repository (the case files), as the golden tests' actions are; every
    other check (one plain INSERT / UPDATE / DELETE, pv_runner only, rolled back) still applies unchanged.
    """
    from unittest import mock

    from app.validation import actions

    extra = frozenset(actions.check_statement(t.action) for t in case.tests if t.action)
    if not extra:
        yield
        return
    trusted = actions.trusted_actions() | extra
    with mock.patch.object(actions, "trusted_actions", lambda: trusted):
        yield


def midday_zone(utc_hour: int) -> str:
    """The fixed-offset time zone in which it is between 12:00 and 13:00 when it is ``utc_hour`` in UTC."""
    return f"Etc/GMT{utc_hour - 12:+d}"          # these names count west of Greenwich as positive


def server_clock(env) -> dt.datetime:
    """The database server's clock in the time zone of the target database, whole seconds (as SYSDATE has).

    Read on its own connection, so the tested session is left alone. _prepare set a time zone in which it is
    about midday: midnight is hours away, so a value that lost its time of day can never be inside the window
    by chance, and the zone's clock is never put forward or back. If that does not hold, nothing is judged."""
    import psycopg

    with psycopg.connect(env.runner_url.get_secret_value(), autocommit=True) as conn:
        now = conn.execute("SELECT date_trunc('second', clock_timestamp())::timestamp").fetchone()[0]
    if not 11 <= now.hour <= 15:
        raise RuntimeError(f"the target's clock should be about midday, not {now:%H:%M} (is PGTZ set?)")
    return now


def clock_marked(result, masked: dict[str, set[str]], window: tuple[dt.datetime, dt.datetime]):
    """The result with every masked column that holds the current time replaced by CLOCK: a value between the
    server's clock just before and just after the test (``window``, no margin). NULL and any other value stay
    as they are, so a stamp that never happened, a wrong one, or one that lost its time of day (TRUNC(SYSDATE))
    still differs from Oracle's answer."""
    first, last = window

    def mark(table: str, row: dict[str, Any]) -> dict[str, Any]:
        def is_clock(column: str, value: Any) -> bool:
            return (column in masked.get(table, ()) and isinstance(value, dt.datetime) and value.tzinfo is None
                    and first <= value <= last)
        return {c: CLOCK if is_clock(c, v) else v for c, v in row.items()}

    diffs = [d.model_copy(update={
        "inserted": [mark(d.table, r) for r in d.inserted], "deleted": [mark(d.table, r) for r in d.deleted],
        "updated": [{**u, "before": mark(d.table, u["before"]), "after": mark(d.table, u["after"])} for u in d.updated],
    }) for d in result.table_diffs]
    return result.model_copy(update={"table_diffs": diffs})


def _admin(admin_url: str, database: str | None = None):
    import psycopg
    from psycopg.conninfo import make_conninfo

    info = make_conninfo(admin_url, dbname=database) if database else admin_url
    return psycopg.connect(info, autocommit=True, connect_timeout=10)


def _environment(admin_url: str, database: str):
    from app.contracts import TargetEnvironment
    from app.orchestration.demo_engine import with_database

    def url(role: str) -> str:
        return with_database(admin_url, database, user=role, password=PASSWORDS[role])
    return TargetEnvironment(oracle_dsn="recorded-answers", oracle_user="legacy", oracle_password="not-used",
                             deployer_url=url("pv_deployer"), runner_url=url("pv_runner"), database_name=database)


def _prepare(admin, case: Case, sources) -> dict[str, Any]:
    """Create the target from the product's plan of the case's DDL; what the plan refused, and setup errors."""
    from app.migration.target_roles import ensure_roles
    from app.orchestration.pipeline import analyse
    from app.schema.ddl import plan_schema

    objects = analyse(sources).objects
    tables = [o.object_id for o in objects if o.type.value == "table"]
    sequences = [o.object_id for o in objects if o.type.value == "sequence"]
    plan = plan_schema([s.text for s in sources], expected_tables=tables, expected_sequences=sequences)
    setup_errors = []
    for schema in plan.target_schemas:
        if schema != "public":
            admin.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    for statement in plan.statements:
        try:
            admin.execute(statement)
        except Exception as exc:  # noqa: BLE001 - the planner's statement failing is a finding
            setup_errors.append(f"{type(exc).__name__} on: {statement[:160]}")
    admin.autocommit = False
    ensure_roles(admin, deployer_password=PASSWORDS["pv_deployer"], runner_password=PASSWORDS["pv_runner"])
    for schema in plan.target_schemas:
        if schema == "public":
            continue
        admin.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO pv_deployer, pv_runner')
        admin.execute(f'GRANT SELECT, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA "{schema}" TO pv_deployer')
        admin.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO pv_runner')
        admin.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{schema}" TO pv_runner')
    admin.commit()
    admin.autocommit = True
    if any(t.masked for t in case.tests):        # see server_clock; for sessions opened from now on
        hour = admin.execute("SELECT extract(hour FROM clock_timestamp() AT TIME ZONE 'UTC')::int").fetchone()[0]
        admin.execute(f'ALTER DATABASE "{admin.info.dbname}" SET TimeZone TO \'{midday_zone(hour)}\'')
    return {"refused": dict(sorted(plan.refused.items())), "setup_errors": setup_errors}


def _summary(run) -> dict[str, Any]:
    objects = {}
    cyclic = {f.object_id for f in run.readiness.findings if f.code.value == "DEPENDENCY_CYCLE"}
    for outcome in run.objects:
        repair = outcome.repair
        tested = (repair.final_validation or repair.last_validation) if repair else None
        failed, unjudged, target_errors, same_event = [], [], [], []
        if tested is not None:
            failed = sorted(t.test_id for t in tested.tests if t.status.value == "failed")
            unjudged = sorted(t.test_id for t in tested.tests if t.status.value == "error")
            target_errors = sorted({t.target.error.message[:200] for t in tested.tests if t.status.value == "error"
                                    and t.target is not None and t.target.error is not None})
            same_event = sorted(t.test_id for t in tested.tests if t.status.value == "failed" and t.source.error
                                and t.target.error and (t.source.error.code, t.target.error.code) in EQUIVALENT_ERRORS)
        deployed = bool(repair and any(a.compiled_ok for a in repair.attempts))
        objects[outcome.object_id] = {
            "status": outcome.status.value, "route": outcome.route.value,
            "reason": " ".join(outcome.reason.split())[:400], "deployed": deployed,
            "tests": len(tested.tests) if tested else 0, "failed_tests": failed, "unjudged_tests": unjudged,
            "target_errors": target_errors, "same_event_tests": same_event,
            "in_cycle": outcome.object_id in cyclic,
            "category": outcome.category.value if outcome.category else None,
        }
    return {"status": run.status.value, "problems": [p[:300] for p in run.problems],
            "objects": dict(sorted(objects.items()))}


def observe_pipeline(case: Case, admin_url: str, *, hand_tests: bool = True) -> dict[str, Any]:
    """The run of the case on a throwaway database on ``admin_url``'s server (dropped afterwards).

    ``hand_tests=False`` runs it as an ordinary upload is run: no object has a test, so nothing can pass and
    every converted object ends passed_needs_review. It shows what a customer would see for the same code."""
    if not hand_tests:
        import dataclasses

        case = dataclasses.replace(case, tests=[])
    from app.contracts import MigrationInputError, MigrationOptions
    from app.migration.prepared_target import PreparedTargetSchema
    from app.orchestration.pipeline import PipelineEngine

    sources = sources_of(case)
    if case.input_refused:
        return {"skipped": "the upload is refused before any database is touched"}
    if case.target == "sample":
        from app.orchestration.demo_engine import run_demo_migration

        try:
            with schema_map_of(case):
                run = run_demo_migration(sources, admin_url=admin_url, pv_env="development", run_id=f"oc-{case.id}")
        except MigrationInputError as exc:
            return {"input": "refused", "reason": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"crash": _crash(exc)}
        return {"target": "sample", **_summary(run)}

    name = f"pv_oc_{uuid.uuid4().hex[:10]}"
    server = _admin(admin_url)
    try:
        server.execute(f'CREATE DATABASE "{name}"')
        try:
            with schema_map_of(case):
                try:
                    with _admin(admin_url, name) as admin:
                        prepared = _prepare(admin, case, sources)
                except MigrationInputError as exc:
                    return {"input": "refused", "reason": str(exc)}
                except Exception as exc:  # noqa: BLE001 - analysis or planning crashed: an observation
                    return {"crash": _crash(exc)}
                engine = PipelineEngine(hand_answer_stages(case), oracle_answers="recorded",
                                        label="oracle case collection (rules; Gemini off; hand-written answers)",
                                        tests_for=test_cases_for(case), redis_check=lambda url: None,
                                        gemini_configured=lambda: False)
                try:
                    with case_actions_trusted(case):
                        run = engine.run_migration(sources, MigrationOptions(gemini=False), _environment(admin_url, name),
                                                   schema=PreparedTargetSchema(), run_id=f"oc-{case.id}")
                except MigrationInputError as exc:
                    return {"input": "refused", "reason": str(exc)}
                except Exception as exc:  # noqa: BLE001
                    return {"crash": _crash(exc), "target": "planned", **prepared}
            return {"target": "planned", **prepared, **_summary(run)}
        finally:
            server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                           "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
            server.execute(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        server.close()


_STOPPED = ("needs_human", "not_converted")
_NOT_DEPLOYED_YET = ("function ", "schema ", "procedure ")


def _judge_tests(got: dict[str, Any], where: str) -> tuple[str, str] | None:
    """What the object's hand-written tests showed, or None when none failed."""
    really_failed = [t for t in got["failed_tests"] if t not in got["same_event_tests"]]
    if really_failed:
        return "wrong_conversion", f"{where}; failing hand tests {really_failed}"
    if got["unjudged_tests"] and got["target_errors"]:
        errors = "; ".join(got["target_errors"])
        if got["in_cycle"] and errors.startswith(_NOT_DEPLOYED_YET) and "does not exist" in errors:
            return "test_order", f"{where}; tested before the rest of its cycle was deployed ({errors})"
        return "wrong_conversion", (f"{where}; the converted code fails on PostgreSQL in tests "
                                    f"{got['unjudged_tests']} ({errors}), which the product reports as a harness problem")
    if got["same_event_tests"]:
        return "comparator_gap", f"{where}; both sides raise the equivalent error in {got['same_event_tests']}"
    if got["unjudged_tests"]:
        return "other", f"{where}; tests the harness could not judge {got['unjudged_tests']}"
    return None


def judge_pipeline(case: Case, seen: dict[str, Any]) -> list[Verdict]:
    """Every way the run differs from the case. A failing hand test is a verdict whatever class is expected."""
    if "skipped" in seen:
        return []
    if "crash" in seen:
        return [Verdict("crash", "", f"run_migration raised {seen['crash']}")]
    if seen.get("input") == "refused":
        return [Verdict("unnecessary_refusal", "", f"the whole upload was refused: {seen['reason']}")]
    out: list[Verdict] = []
    for error in seen.get("setup_errors", []):
        out.append(Verdict("crash", "", f"a statement of the product's plan failed on PostgreSQL: {error}"))
    if seen["status"] != case.run:
        out.append(Verdict("other", "", f"run {seen['status']}, expected {case.run}: {'; '.join(seen['problems'])[:300]}"))
    for object_id, cls in case.expect.items():
        got = seen["objects"].get(object_id)
        if got is None:
            continue          # reported by the analysis verdicts
        status = got["status"]
        where = f"{status} ({got['reason'][:160]})"
        tests = _judge_tests(got, where)
        if status == "error":
            out.append(Verdict("crash", object_id, where))
        elif status == "passed" and cls in ("not_pass", "stop"):
            out.append(Verdict("incorrect_pass", object_id, f"{where}; expected {cls}"))
        elif status == "passed_needs_review" and cls == "stop":
            out.append(Verdict("incorrect_pass", object_id, f"{where}; converted and deployed, expected stop"))
        elif tests:
            out.append(Verdict(tests[0], object_id, tests[1]))
        elif status in _STOPPED and cls in ("pass", "convert") and case.run == "completed":
            out.append(Verdict("unnecessary_refusal", object_id, f"{where}; expected {cls}"))
        elif cls == "pass" and status != "passed":
            out.append(Verdict("other", object_id, f"{where}; expected pass"))
    return out


def worst(verdicts: list[Verdict]) -> str | None:
    kinds = {v.kind for v in verdicts}
    return next((k for k in KINDS if k in kinds), None)


#: How the product words a refusal that only says "no rule for this yet" (its allow-list and Gemini boundary).
NO_RULE = ("no deterministic rule", "has no rule", "have no rule", "no tested rule", "not on the allow-list",
           "not in the upload or the allow-list", "are not deployed yet", "expected BEFORE or AFTER or INSTEAD")


def no_rule_refusal(outcome: dict[str, Any]) -> bool:
    """A code object stopped by its own missing rule: a coverage gap, whatever the case expects."""
    reason = outcome["reason"].lower()
    return (outcome["status"] == "needs_human" and outcome["route"] != "schema"
            and any(text.lower() in reason for text in NO_RULE))
