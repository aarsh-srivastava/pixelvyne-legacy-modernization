"""Run objects through the repair loop: convert, validate on Oracle and PostgreSQL,
send failures back, retry up to 3 times.

Default: the SCRIPTED STAND-IN converter (prepared files in samples/postgres/repairs/),
on the four objects it has prepared repairs for. From the repo root on your laptop:
    python scripts/seed_oracle.py
    python scripts/seed_target.py              # deploys the careless conversions
    python scripts/run_repair.py all           # or one object: calc_bonus
    python scripts/run_repair.py all --json repair_runs.json

--converter real (step 7b): the real OracleToPostgresConverter on all 8 sample objects,
deploying as pv_deployer and validating as pv_runner against live Oracle. Since M1 this
runs through the engine (app.orchestration.pipeline, as scripts/migrate.py does), with the
same flags and output; --gemini-budget (default 12) caps the run's Gemini requests:
    python scripts/seed_oracle.py
    python scripts/seed_target.py --schema-only    # tables, sequences, data; no stand-ins
    python scripts/setup_target_roles.py
    python scripts/run_repair.py all --converter real
    python scripts/run_repair.py all --converter real --gemini   # opt-in: paid Gemini calls
    python scripts/run_repair.py org_chart --converter real --with-edge-cases   # + generated cases (7d)

--with-edge-cases (step 7d, real converter only) adds the object's generated cases
(app/validation/generators.py, default seed and budget) to its golden tests, so the loop
also sees failures only a generated case finds, such as DEF-7c-1. They run live on Oracle
and PostgreSQL like the golden tests; the recorded corpus is not used or changed.

Gemini is OFF unless --gemini is given AND GEMINI_API_KEY is configured. Without it,
org_chart (CONNECT BY, no deterministic rule) is reported as needing Gemini, which is the
honest result, not a failure of the object. The run changes the target database; run
scripts/seed_target.py again to reset it.

Exit codes (both converters; the last line printed says which and why):
    0  ALL PASSED      every object passed its golden tests and nothing awaits sign-off
    3  NEEDS SIGN-OFF  no object needs a human to continue, but at least one passed with a
                       flag for human review (PASSED_NEEDS_REVIEW) or ran no test at all
    1  NEEDS HUMAN     at least one object stopped: tests still fail, no repair route, the
                       harness could not judge it, or it needs Gemini (takes precedence over 3)
    2  NOT RUN         bad arguments, unknown object, --gemini without a key, or a target
                       not prepared for the real converter (the pre-flight check below);
                       nothing was converted and Gemini was not called
    4  FAILED          (--converter real) the real execution path stopped unexpectedly: a
                       database lost, an engine fault. Only the exception's type is printed.
                       Objects already deployed may remain: check the target before running
                       again. Failures before it (arguments, parsing the sample, importing the
                       drivers) are not covered: this is a development harness, not migrate.py
Only 0 means "fully passed, nothing outstanding". 3 is not a failure, but it is not done.

Pre-flight (--converter real, approved by Aarsh on 17 Nov as F1): before the converter is built,
read-only catalogue checks confirm the deployer and runner connections really run as pv_deployer
and pv_runner on the database named by TARGET_DATABASE_NAME (default target; configured on its own,
never taken from the connection URLs), every sample table and sequence exists in public, both
roles hold the rights setup_target_roles.py grants (USAGE and CREATE checked separately), the
pv_compat helper is installed and usable, and, with --gemini, that Redis answers. Any failure
prints every problem with its fix and exits 2: no object is converted, no Gemini call is made.

With --gemini, each object's Gemini calls (and cache hits) are listed after the summary, and
with --json they are also written next to the report as <name>.calls.json: model, try, elapsed
time, outcome (ok, http_504, client_timeout, ...), timeout, prompt and response sizes, cache
status. Never prompt or response text, keys or URLs.
"""

from __future__ import annotations

import argparse
import logging
import contextlib
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from pydantic import ValidationError  # noqa: E402

try:
    from app.config import settings  # noqa: E402 - first app import: it validates the configuration
except ValidationError as refused:   # names only (hide_input_in_errors), never values; no traceback
    print("The configuration was refused: " + "; ".join(e["msg"] for e in refused.errors())
          + ". Nothing was run.")
    sys.exit(2)
from app.contracts import ObjectType  # noqa: E402
from app.migration.compat import COMPAT_SCHEMA  # noqa: E402
from app.migration.prepared_target import (  # noqa: E402, F401 - the F1 pre-flight, moved there in 0.7
    DEPLOYER_TABLE_PRIVILEGES,
    PLATFORM_HELPER_ARGTYPES,
    RESET_HINT,
    ROLES_HINT,
    RUNNER_SEQUENCE_PRIVILEGES,
    RUNNER_TABLE_PRIVILEGES,
    PreparedTargetSchema,
    foreign_routines,
    preflight,
)
from app.orchestration.repair_loop import (  # noqa: E402
    RepairDeps,
    RepairOutcome,
    run_repair_loop,
)
from app.orchestration.run_order import in_test_order  # noqa: E402
from app.safe_errors import describe  # noqa: E402
from app.orchestration.scripted_converter import ScriptedConverter  # noqa: E402
from app.orchestration.stages import _tables as watched_tables  # noqa: E402
from app.parsers.oracle_parser import parse_sources  # noqa: E402
from app.validation.golden_tests import (  # noqa: E402
    GOLDEN_TESTS,
    MASKED_COLUMNS,
    golden_tests_for,
)
from app.validation.harness import validate_object  # noqa: E402

ORACLE_USER = os.getenv("ORACLE_USER", "legacy")
ORACLE_PASSWORD = os.getenv("ORACLE_PASSWORD", "legacy")
ORACLE_DSN = os.getenv("ORACLE_DSN", "localhost:1521/FREEPDB1")
TARGET_URL = os.getenv("TARGET_DATABASE_URL_HOST", "postgresql://sandbox:sandbox@localhost:5433/target")
TARGET_DEPLOYER_URL = os.getenv("TARGET_DEPLOYER_URL", "postgresql://pv_deployer:pv_deployer@localhost:5433/target")
TARGET_RUNNER_URL = os.getenv("TARGET_RUNNER_URL", "postgresql://pv_runner:pv_runner@localhost:5433/target")
#: Not settings.REDIS_URL: .env names the Docker host "redis", which a laptop cannot resolve.
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
REPAIRS = ROOT / "samples" / "postgres" / "repairs"

EXIT_ALL_PASSED, EXIT_NEEDS_HUMAN, EXIT_NOT_RUN, EXIT_NEEDS_SIGN_OFF, EXIT_FAILED = 0, 1, 2, 3, 4

OUTCOME_LABEL = {
    RepairOutcome.PASSED: "PASSED",
    RepairOutcome.PASSED_NEEDS_REVIEW: "VALIDATION PASSED, semantic sign-off required",
    RepairOutcome.NEEDS_HUMAN: "NEEDS HUMAN",
}


def cases_for(object_id: str, with_edge_cases: bool = False) -> list:
    """The golden tests, plus (step 7d) the object's generated cases, golden first."""
    cases = list(golden_tests_for(object_id))
    if with_edge_cases:
        from app.validation.generators import generate

        cases += [c for c in generate() if c.object_id == object_id]
    return cases


def prepared_repairs(objects) -> dict[str, list[Path]]:
    """object_id -> samples/postgres/repairs/<name>.1.sql, <name>.2.sql, ..."""
    return {o.object_id: sorted(REPAIRS.glob(f"{o.name.lower()}.*.sql")) for o in objects}


def describe_source(version: int, prepared: int) -> str:
    if version == 1:
        return "as deployed by seed_target.py"
    if version - 1 <= prepared:
        return f"prepared repair {version - 1}"
    return "no prepared repair left, same code"


def show(run, prepared: int | None) -> None:
    print(f"\n{run.object_id}")
    for a in run.attempts:
        if prepared is None:  # the real converter
            source = f"{a.tool.value}" + (f", {a.model}" if a.model else "") + (", needs sign-off" if a.needs_review
                                                                               else "")
        else:
            source = describe_source(a.version, prepared)
        if not a.compiled_ok:
            code = f" [{a.failure_code}]" if a.failure_code else ""
            print(f"  attempt {a.attempt}  ({source})  did not deploy{code}: {a.compile_error}")
            continue
        verdict = f"{a.passed} passed, {a.failed} failed" + (f", {a.errors} harness errors" if a.errors else "")
        print(f"  attempt {a.attempt}  ({source})  {verdict}  [{a.status.value}]")
        if a.feedback_summary:
            for line in a.feedback_summary.splitlines()[1:]:
                print(f"      {line}")
    print(f"  -> {OUTCOME_LABEL[run.outcome]}: {run.reason}")


def redis_problem(url: str) -> str | None:
    """None if Redis answers PING within 5 s; otherwise why (host and port only, never credentials)."""
    import redis

    parts = urlsplit(url)
    where = f"{parts.hostname or '?'}:{parts.port or 6379}"
    try:
        redis.Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5).ping()
    except redis.RedisError as exc:
        return (f"Redis at {where} does not answer ({type(exc).__name__}); the Gemini cache is required before any "
                "Gemini call: docker compose up -d redis, and check REDIS_URL")
    return None


def show_calls(per_run: list[tuple]) -> None:
    """The Gemini calls (and cache hits) of each object's run."""
    print("\nGemini calls (per object; sizes only, never prompt or response text)")
    for run, calls in per_run:
        if not calls:
            print(f"  {run.object_id:40} no Gemini call")
            continue
        for c in calls:
            got = "-" if c.response_chars is None else c.response_chars
            print(f"  {run.object_id:40} try {c.attempt}  {c.elapsed_ms / 1000:7.1f} s  {c.outcome:16} "
                  f"timeout {c.timeout_s} s  prompt {c.prompt_chars}  response {got}  cache {c.cache}")


def calls_json(per_run: list[tuple]) -> list[dict]:
    def plain(call) -> dict:   # contract GeminiCall (engine) or llm_service.CallRecord
        return call.model_dump(mode="json") if hasattr(call, "model_dump") else asdict(call)

    return [{"object_id": run.object_id, "run_id": run.run_id, "calls": [plain(c) for c in calls]}
            for run, calls in per_run]


def calls_path(report: Path) -> Path:
    """reports/x.json -> reports/x.calls.json"""
    return report.with_name(report.stem + ".calls.json")


def fully_passed(run) -> bool:
    """PASSED on tests that actually ran: at least one, all of them passing, no review flag."""
    tested = run.final_validation
    return (run.outcome == RepairOutcome.PASSED and tested is not None and len(tested.tests) > 0
            and tested.passed == len(tested.tests))


def exit_status(runs, not_converted=()) -> tuple[int, str]:
    """The process exit code for these runs, and one line saying why (see the module docstring).

    ``not_converted``: objects the engine did not convert (blocked by a failure, M1's G5). They
    have no repair run, so they are named here next to the stopped ones, never instead of them."""
    not_converted = list(not_converted)
    if not runs and not not_converted:
        return EXIT_NOT_RUN, "Exit 2 (NOT RUN): no object was run."
    stopped = [r.object_id for r in runs if r.outcome == RepairOutcome.NEEDS_HUMAN]
    if stopped or not_converted:
        parts = [f"{len(stopped)} object(s) stopped: {', '.join(stopped)}"] if stopped else []
        parts += [f"{len(not_converted)} object(s) were not converted: {', '.join(not_converted)}"] if not_converted else []
        return EXIT_NEEDS_HUMAN, f"Exit 1 (NEEDS HUMAN): {'; '.join(parts)}."
    outstanding = [r.object_id for r in runs if not fully_passed(r)]
    if outstanding:
        return EXIT_NEEDS_SIGN_OFF, (f"Exit 3 (NEEDS SIGN-OFF): no hard failure, but {len(outstanding)} object(s) "
                                     f"await review or testing: {', '.join(outstanding)}.")
    return EXIT_ALL_PASSED, f"Exit 0 (ALL PASSED): all {len(runs)} object(s) passed, nothing outstanding."


def finish(runs, not_converted=()) -> int:
    code, why = exit_status(runs, not_converted)
    print(why)
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("object", help="object name, or 'all' for every object with golden tests")
    parser.add_argument("--json", type=Path, help="also write the runs to this JSON file")
    parser.add_argument("--converter", choices=["stand-in", "real"], default="stand-in",
                        help="stand-in (default): prepared repair files; real: OracleToPostgresConverter")
    parser.add_argument("--gemini", action="store_true",
                        help="with --converter real: allow paid Gemini calls (needs GEMINI_API_KEY)")
    parser.add_argument("--with-edge-cases", action="store_true",
                        help="with --converter real: also run the object's generated cases (step 7d)")
    parser.add_argument("--gemini-budget", type=int, default=12,
                        help="with --gemini: most Gemini requests in the run (default 12: one object's worst "
                             "case, 3 attempts of up to 4 tries)")
    args = parser.parse_args()
    if settings.PV_ENV != "development":   # the module's defaults are the development sample's only
        needed = ["ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD", "TARGET_DEPLOYER_URL", "TARGET_RUNNER_URL",
                  "TARGET_DATABASE_URL_HOST", *(["REDIS_URL"] if args.gemini else [])]
        missing = [n for n in needed if not os.getenv(n)]
        if missing:
            print(f"{'PV_ENV=' + settings.PV_ENV if settings.PV_ENV else 'PV_ENV is not set'}: set "
                  f"{', '.join(missing)} in the shell (this script never reads them from .env); the localhost defaults "
                  "are for the development sample only. Nothing was run.")
            return EXIT_NOT_RUN
    if args.with_edge_cases and args.converter != "real":
        print("--with-edge-cases only applies to --converter real.")
        return EXIT_NOT_RUN
    if args.gemini and args.converter != "real":
        print("--gemini only applies to --converter real.")
        return EXIT_NOT_RUN
    if args.gemini and not settings.GEMINI_API_KEY:
        print("--gemini was given, but GEMINI_API_KEY is not configured. Nothing was run.")
        return EXIT_NOT_RUN

    sources = {p.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "samples" / "oracle").glob("*.sql"))}
    objects = parse_sources(sources)
    by_id = {o.object_id: o for o in objects}
    tables = watched_tables(objects)     # by key (employees, hr.employees), mapped schemas only (F3)
    wanted = args.object.lower()
    if args.converter == "real":
        targets = [o for o in in_test_order(objects, golden_tests_for)
                   if wanted in ("all", o.name.lower(), (o.package or "").lower())]
    else:
        targets = [o for o in objects if o.object_id in GOLDEN_TESTS and wanted in ("all", o.name.lower())
                   and prepared_repairs([o])[o.object_id]]
        targets.sort(key=lambda o: list(GOLDEN_TESTS).index(o.object_id))
    if not targets:
        print(f"No object named '{wanted}' with golden tests. Nothing was run.")
        return EXIT_NOT_RUN

    if str(ROOT / "scripts") not in sys.path:      # also when loaded by tests
        sys.path.insert(0, str(ROOT / "scripts"))
    from dev_only import require_disposable_copy, require_non_production, require_oracle_user

    require_non_production("run_repair.py")      # before any Oracle connection (P1)
    require_oracle_user("run_repair.py")
    import oracledb
    import psycopg

    if args.converter == "real":
        from app.orchestration.live_engine import LiveRunRefused

        try:
            return run_real(args, objects, by_id, tables, targets, oracledb, psycopg)
        except LiveRunRefused as exc:     # not a throwaway copy of Oracle: nothing was converted
            print(str(exc))
            return EXIT_NOT_RUN
        except Exception as exc:  # noqa: BLE001 - as migrate.py: a crash is exit 4, never 1 or a traceback
            logging.getLogger("run_repair").debug("run stopped: %s", describe(exc))
            print(f"\nExit 4 (FAILED): the run stopped unexpectedly ({type(exc).__name__}). If it got as far as "
                  "converting, objects may have been deployed: check the target before running again.")
            return EXIT_FAILED

    runs = []
    with oracledb.connect(user=ORACLE_USER, password=ORACLE_PASSWORD, dsn=ORACLE_DSN) as ora, \
            psycopg.connect(TARGET_URL) as pg:
        require_disposable_copy(ora, "run_repair.py")

        def validate(obj, cases, version):
            return validate_object(ora, pg, obj, cases, conversion_version=version,
                                   watch_tables=tables, masked_columns=MASKED_COLUMNS)

        repairs = prepared_repairs(targets)
        deps = RepairDeps(converter=ScriptedConverter(pg, repairs), validate=validate)
        print("Converter: SCRIPTED STAND-IN (prepared files), not the real converter.")
        for obj in targets:
            run = run_repair_loop(deps, obj, golden_tests_for(obj.object_id))
            show(run, len(repairs[obj.object_id]))
            runs.append(run)

    print("\nSummary")
    for run in runs:
        print(f"  {run.object_id:32} {len(run.attempts)} attempt(s)  {OUTCOME_LABEL[run.outcome]}")
    print("\nThe target database now holds the repaired versions. "
          "Run scripts/seed_target.py to reset it.\n")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps([r.model_dump(mode="json") for r in runs], indent=2), encoding="utf-8")
        print(f"Wrote {args.json}")
    return finish(runs)


def run_real(args, objects, by_id, tables, targets, oracledb, psycopg) -> int:
    """--converter real, run by the M1 engine (app.orchestration.pipeline): the same pre-flight
    (PreparedTargetSchema), converter, repair loop and output as before."""
    from app.contracts import MigrationOptions, RunStatus, SourceFile, Stage, TargetEnvironment
    from app.orchestration.pipeline import PipelineEngine
    from app.orchestration.stages import live_stages_with

    # Configured on its own (TARGET_DATABASE_NAME), never derived from the URLs being checked (Aarsh, 17 Nov).
    expected_db = settings.TARGET_DATABASE_NAME
    sources = [SourceFile.of(p.name, p.read_text(encoding="utf-8"))
               for p in sorted((ROOT / "samples" / "oracle").glob("*.sql"))]
    budget = getattr(args, "gemini_budget", 12)   # the flag's default, for callers that build args by hand
    options = MigrationOptions(objects=[t.object_id for t in targets], gemini=args.gemini,
                               gemini_request_budget=budget if args.gemini else 0,
                               with_edge_cases=args.with_edge_cases)
    try:
        env = TargetEnvironment(oracle_dsn=ORACLE_DSN, oracle_user=ORACLE_USER, oracle_password=ORACLE_PASSWORD,
                                deployer_url=TARGET_DEPLOYER_URL, runner_url=TARGET_RUNNER_URL,
                                database_name=expected_db, redis_url=REDIS_URL if args.gemini else None)
    except ValueError as exc:   # the values are never echoed (TargetEnvironment hides its input)
        fields = sorted({str(e["loc"][0]) for e in getattr(exc, "errors", lambda: [])()})
        print(f"The connection settings are not usable ({', '.join(fields) or 'see above'}): TARGET_DEPLOYER_URL "
              "and TARGET_RUNNER_URL must be postgresql:// URLs. Nothing was run.")
        return EXIT_NOT_RUN
    sequences = [o for o in objects if o.type == ObjectType.SEQUENCE]

    class Started:
        """Prints the pre-flight result and the converter once the target is ready, before conversion."""

        def update(self, stage, object_id, done, total):
            if stage is Stage.OBJECTS and object_id is None and done == 0:
                print(f"Pre-flight: OK (database {expected_db}, {len(tables)} tables, {len(sequences)} sequences, "
                      f"roles, {COMPAT_SCHEMA} helper" + (", Redis)" if args.gemini else ")"))
                print("Converter: REAL (OracleToPostgresConverter). "
                      + (f"Gemini: ON, live calls (model {settings.GEMINI_MODEL}, timeout "
                         f"{settings.GEMINI_TIMEOUT_SECONDS} s, budget {budget} requests)."
                         if args.gemini else "Gemini: OFF (no paid calls)."))
                if args.with_edge_cases:
                    print("Cases: golden tests plus each object's generated cases (--with-edge-cases).")

    # The engine calls this script's run_repair_loop and redis_problem when the run needs them, and
    # opens the drivers given here, so tests can stand in for each. main() has checked the Gemini key.
    engine = PipelineEngine(live_stages_with(oracledb, psycopg),
                            repair_loop=lambda deps, obj, cases: run_repair_loop(deps, obj, cases),
                            redis_check=lambda url: redis_problem(url), gemini_configured=lambda: True)
    run = engine.run_migration(sources, options, env, schema=PreparedTargetSchema(), progress=Started())
    if run.status is RunStatus.NOT_RUN:
        # F1 pre-flight (in PreparedTargetSchema): nothing was converted, Gemini was not called.
        print("Pre-flight: the target is not ready for the real converter. Nothing was converted and Gemini "
              "was not called.")
        for problem in run.problems:
            print(f"  - {problem}")
        return EXIT_NOT_RUN

    runs, per_run = [], []
    for obj in targets:
        outcome = run.outcome(obj.object_id)
        if outcome is None or outcome.repair is None:   # stopped before conversion (readiness, G2)
            print(f"\n{obj.object_id}\n  -> NOT CONVERTED: {outcome.reason if outcome else 'not in the run'}")
            continue
        show(outcome.repair, None)
        runs.append(outcome.repair)
        per_run.append((outcome.repair, outcome.gemini_calls))

    print("\nSummary (real converter)")
    for repair in runs:
        tested = repair.last_validation
        score = f"{tested.passed}/{len(tested.tests)} tests" if tested else "not tested"
        note = f"  ({repair.attempts[-1].failure_code})" if repair.attempts[-1].failure_code else ""
        print(f"  {repair.object_id:40} {len(repair.attempts)} attempt(s)  {score:12} "
              f"{OUTCOME_LABEL[repair.outcome]}{note}")
    targeted = {t.object_id for t in targets}
    not_converted = [o for o in run.objects if o.repair is None and o.object_id in targeted]
    for outcome in not_converted:   # no repair run, so not in the JSON either: listed here instead
        print(f"  {outcome.object_id:40} not converted: {outcome.reason}")
    if args.gemini:
        show_calls(per_run)
    print("\nThe target database now holds the real converter's output. "
          "Run scripts/seed_target.py again to reset it.\n")
    if args.json:
        args.json.write_text(json.dumps([r.model_dump(mode="json") for r in runs], indent=2), encoding="utf-8")
        print(f"Wrote {args.json}" + (f" ({len(runs)} repair run(s); the {len(not_converted)} object(s) not "
                                      "converted have none and are listed above)" if not_converted else ""))
        if args.gemini:
            calls_path(args.json).write_text(json.dumps(calls_json(per_run), indent=2), encoding="utf-8")
            print(f"Wrote {calls_path(args.json)}")
    # Never silently: an object the engine did not convert is not "all passed", and it never hides
    # the objects that stopped (review of 25 Nov: the line named only the not-converted ones).
    return finish(runs, [o.object_id for o in not_converted])


def _gemini_calls(gemini: bool):
    """llm_service.recording() when Gemini may be called; otherwise an empty list (no SDK import)."""
    if not gemini:
        return contextlib.nullcontext([])
    from app.services import llm_service

    return llm_service.recording()


if __name__ == "__main__":
    from app.schema.active import schema_map_in_use
    from app.schema.cli import load_schema_map

    with schema_map_in_use(load_schema_map(None)):     # the sample's map, said here: no default behind it
        sys.exit(main())
