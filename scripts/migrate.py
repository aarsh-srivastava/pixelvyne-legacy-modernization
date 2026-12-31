"""Migrate a folder of Oracle .sql files to PostgreSQL in one run (M1).

Reads every .sql file in the folder, prints the readiness report (what can proceed, what
stops and why, with file and line) before anything is converted, then runs the engine:
schema check, then convert, deploy, test and repair each object against live Oracle.
Writes the run as JSON (contract 0.11, every object with its final status) and the HTML
report next to it.

Safety (P0, the same rules as the worker's live engine):
* Non-production Oracle only. Tests execute the original code on Oracle, so the run is refused
  unless PV_ORACLE_NON_PRODUCTION=true (in the shell) confirms ORACLE_DSN is a non-production copy.
* One live run per target database: the run (and --with-generated) takes the worker's lock, so a
  CLI run and a worker run never use the same target at once; a second one is refused.
* Oracle time limits: ORACLE_CONNECT_TIMEOUT_SECONDS (10) and ORACLE_CALL_TIMEOUT_SECONDS (60).

From the repo root on your laptop, after the same setup as run_repair.py --converter real:
    export PV_ORACLE_NON_PRODUCTION=true            # the local Oracle container is a copy
    python scripts/seed_oracle.py
    python scripts/seed_target.py --schema-only
    python scripts/setup_target_roles.py
    python scripts/migrate.py                       # samples/oracle -> reports/
    python scripts/migrate.py path/to/sql -o reports/run1
    python scripts/migrate.py --objects calc_bonus apply_raise
    python scripts/migrate.py --gemini --gemini-budget 12     # opt-in: paid Gemini calls
    python scripts/migrate.py --with-generated     # M2 draft: also the generated tests, advisory

To let the run create the tables itself, in an EMPTY target, and copy the rows (docs/oracle-copy.md):
    python scripts/setup_target_roles.py --schema-owner      # no seed_target.py
    export TARGET_SCHEMA_OWNER_URL=postgresql://pv_schema_owner:...@localhost:5433/target
    PV_TARGET_PREPARATION=migrate python scripts/migrate.py

Connections, as for run_repair.py. None of them is written to the run, the report or the output.
* ORACLE_DSN, ORACLE_USER, ORACLE_PASSWORD, TARGET_DEPLOYER_URL, TARGET_RUNNER_URL and, with
  --gemini, REDIS_URL: the shell environment, else the laptop defaults in HOST_DEFAULTS
  (localhost). .env is NOT read for these six: its host names (oracle, target-db, redis) only
  resolve inside Docker.
* TARGET_DATABASE_NAME and, with --gemini, GEMINI_API_KEY: the shell environment, else .env,
  else app/config.py's default.

Exit codes:
    0  ALL PASSED      every object passed its tests and nothing awaits sign-off
    3  NEEDS SIGN-OFF  nothing stopped, but an object awaits review or ran no test
    1  NEEDS HUMAN     an object needs a human, errored, or was not converted because of
                       a blocker (packages, which are never deployed on their own, aside)
    2  NOT RUN         unusable input, or the target is not ready; nothing was converted
    4  FAILED          the run stopped unexpectedly (a database unreachable, an engine fault);
                       no run file was written. Objects may have been deployed: check the target.
                       Also when PV_TARGET_PREPARATION=migrate began and could not finish: the run
                       file is written, the tables were rolled back and nothing was converted
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from pydantic import SecretStr, ValidationError  # noqa: E402

try:
    from app.config import settings  # noqa: E402 - first app import: it validates the configuration
except ValidationError as refused:   # names only (hide_input_in_errors), never values; no traceback
    print("The configuration was refused: " + "; ".join(e["msg"] for e in refused.errors())
          + ". Nothing was run.")
    sys.exit(2)
from app.contracts import (  # noqa: E402
    MigrationInputError,
    MigrationOptions,
    MigrationRun,
    ObjectStatus,
    ObjectType,
    ReadinessReport,
    RunStatus,
    SourceFile,
    Stage,
    TargetEnvironment,
)
from app.contracts.pipeline import COMMIT_UNKNOWN  # noqa: E402
from app.orchestration.dialect import dialect_for  # noqa: E402
from app.orchestration.live_engine import (  # noqa: E402
    LiveRunRefused, LiveTargetUnreachable, confirmed_non_production, live_target_lock, schema_migrator,
)
from app.orchestration.pipeline import GEMINI_MAX_TRIES, PipelineEngine, StoppedWithTables, analyse  # noqa: E402
from app.orchestration.stages import live_stages  # noqa: E402
from app.schema.active import schema_map_in_use  # noqa: E402
from app.schema.cli import SchemaMapFileError, add_schema_map_argument, load_schema_map  # noqa: E402
from app.safe_errors import describe  # noqa: E402
from app.upload_schema import require_oracle_user_name  # noqa: E402

EXIT_ALL_PASSED, EXIT_NEEDS_HUMAN, EXIT_NOT_RUN, EXIT_NEEDS_SIGN_OFF, EXIT_FAILED = 0, 1, 2, 3, 4
NOT_SELECTED = "Not converted: not selected for this run (options.objects)."


#: Defaults for a run from your laptop, exactly as run_repair.py: the databases on localhost.
#: Deliberately not from settings, which reads .env, whose host names (oracle:1521,
#: target-db) only resolve inside the Docker network.
HOST_DEFAULTS = {
    "ORACLE_DSN": "localhost:1521/FREEPDB1",
    "ORACLE_USER": "legacy",
    "ORACLE_PASSWORD": "legacy",
    "TARGET_DEPLOYER_URL": "postgresql://pv_deployer:pv_deployer@localhost:5433/target",
    "TARGET_RUNNER_URL": "postgresql://pv_runner:pv_runner@localhost:5433/target",
    "REDIS_URL": "redis://localhost:6379/0",
}


def environment(gemini: bool) -> TargetEnvironment:
    """From the shell environment, with run_repair.py's defaults. Never printed or stored.

    Shell only, by design (F6): these six are never read from .env, whose host names only resolve
    inside Docker, so a deployment exports them to the process; app.config's own settings may come
    from .env. The defaults are for the local development sample only: outside PV_ENV=development
    every one must be given, and a missing one stops the run before anything starts."""
    needed = [n for n in HOST_DEFAULTS if gemini or n != "REDIS_URL"]
    if settings.PV_ENV != "development":
        missing = [n for n in needed if not os.getenv(n)]
        if missing:
            raise ValueError(f"{'PV_ENV=' + settings.PV_ENV if settings.PV_ENV else 'PV_ENV is not set'}: "
                             f"set {', '.join(missing)} in the shell (this script never reads them from .env); "
                             "the localhost defaults are for the development sample only")
    if not confirmed_non_production(os.getenv("PV_ORACLE_NON_PRODUCTION")):     # as the worker (P0)
        raise ValueError("Live runs execute the original code on Oracle during tests, so they are allowed only "
                         "against a non-production copy of Oracle. If ORACLE_DSN is such a copy, set "
                         "PV_ORACLE_NON_PRODUCTION=true in the shell")

    def get(name: str) -> str:
        return os.getenv(name, HOST_DEFAULTS[name])

    require_oracle_user_name(get("ORACLE_USER"))        # live Oracle, whatever PV_ENV says
    return TargetEnvironment(
        oracle_dsn=get("ORACLE_DSN"), oracle_user=get("ORACLE_USER"), oracle_password=get("ORACLE_PASSWORD"),
        deployer_url=get("TARGET_DEPLOYER_URL"), runner_url=get("TARGET_RUNNER_URL"),
        database_name=settings.TARGET_DATABASE_NAME,        # as run_repair.py: configured on its own
        redis_url=get("REDIS_URL") if gemini else None,     # as run_repair.py --gemini
    )


def target_preparation(dialect):
    """PV_TARGET_PREPARATION and, for "migrate", TARGET_SCHEMA_OWNER_URL: from the shell only, as the other URLs."""
    owner_url = os.getenv("TARGET_SCHEMA_OWNER_URL")
    return schema_migrator(os.getenv("PV_TARGET_PREPARATION", "prepared"),
                           SecretStr(owner_url) if owner_url else None, dialect)


def read_folder(folder: Path) -> list[SourceFile]:
    return [SourceFile.of(p.relative_to(folder).as_posix(), p.read_text(encoding="utf-8"))
            for p in sorted(folder.rglob("*.sql"))]


def print_readiness(report: ReadinessReport) -> None:
    print(f"Readiness: {len(report.can_proceed)} object(s) can proceed, {len(report.cannot_proceed)} cannot.")
    for entry in report.objects:
        if not entry.can_proceed:
            print(f"  STOPPED  {entry.object_id}  (blocked by {', '.join(entry.blocked_by)})")
    for f in report.findings:
        where = f"{f.source_file}:{f.line}" if f.line else (f.source_file or "-")
        print(f"  {f.severity.value:17} {f.code.value:22} {where:24} {f.object_id}")
        print(f"      {f.detail[:200]}")
    print()


class PrintProgress:
    def update(self, stage: Stage, object_id: str | None, done: int, total: int) -> None:
        if stage is Stage.OBJECTS and object_id:
            print(f"  [{done + 1}/{total}] {object_id}", flush=True)
        elif stage is Stage.SCHEMA:
            print("Preparing or checking the target schema ...", flush=True)


def exit_status(run: MigrationRun) -> tuple[int, str]:
    if run.status is RunStatus.FAILED and any(p.startswith(COMMIT_UNKNOWN) for p in run.problems):
        return EXIT_FAILED, ("Exit 4 (NOT KNOWN): the target may already hold the tables; look into it before another run. "
                             "Nothing was converted.")
    if run.status is RunStatus.FAILED:
        return EXIT_FAILED, "Exit 4 (FAILED): the tables could not be migrated; nothing was converted."
    if run.status is RunStatus.NOT_RUN:
        return EXIT_NOT_RUN, "Exit 2 (NOT RUN): the target is not ready; nothing was converted."
    stopped = [o.object_id for o in run.objects
               if o.status in (ObjectStatus.NEEDS_HUMAN, ObjectStatus.ERROR)
               or (o.status is ObjectStatus.NOT_CONVERTED and o.type is not ObjectType.PACKAGE
                   and o.reason != NOT_SELECTED)]
    if stopped:
        return EXIT_NEEDS_HUMAN, f"Exit 1 (NEEDS HUMAN): {len(stopped)} object(s) stopped: {', '.join(stopped)}."
    review = [o.object_id for o in run.objects if o.status is ObjectStatus.PASSED_NEEDS_REVIEW]
    if review:
        return EXIT_NEEDS_SIGN_OFF, (f"Exit 3 (NEEDS SIGN-OFF): nothing stopped, but {len(review)} object(s) await "
                                     f"review or testing: {', '.join(review)}.")
    return EXIT_ALL_PASSED, "Exit 0 (ALL PASSED): every object passed, nothing outstanding."


def write_outputs(run: MigrationRun, out_dir: Path) -> list[Path]:
    from app.reporting.run_report import render_run_report
    from app.validation.golden_tests import GOLDEN_TESTS

    out_dir.mkdir(parents=True, exist_ok=True)
    written = [out_dir / "migration_run.json", out_dir / "migration_report.html"]
    written[0].write_text(run.model_dump_json(indent=2) + "\n", encoding="utf-8")
    # the same report as the dashboard's download: evidence, every object, readiness, tickets
    descriptions = {c.test_id: c.description for cases in GOLDEN_TESTS.values() for c in cases}
    written[1].write_text(render_run_report(run, descriptions=descriptions), encoding="utf-8")
    return written


def oracle_connector(env: TargetEnvironment, driver):
    """Oracle connections for --with-generated, with the same limits as the run (P0): the settings
    ORACLE_CONNECT_TIMEOUT_SECONDS and ORACLE_CALL_TIMEOUT_SECONDS (10 s, 60 s)."""
    from app.orchestration.oracle_dialect import oracle_time_limits
    from app.orchestration.source_guard import require_disposable_copy

    def connect():
        connect_seconds, call_ms = oracle_time_limits()
        conn = driver.connect(user=env.oracle_user, password=env.oracle_password.get_secret_value(),
                              dsn=env.oracle_dsn, tcp_connect_timeout=connect_seconds)
        conn.call_timeout = call_ms
        require_disposable_copy(conn)
        return conn
    return connect


def run_generated_tests(sources: list[SourceFile], run: MigrationRun, env: TargetEnvironment,
                        out_dir: Path) -> Path:
    """M2 draft: the generated tests after the run, on live Oracle and the deployed conversion.

    Advisory: no status, exit code or repair changes (app/validation/generic_run.py says why).
    """
    import json

    import oracledb
    import psycopg

    from app.validation.generic_run import run_generated, summary_lines

    oracle_connect = oracle_connector(env, oracledb)
    objects = analyse(sources).objects
    # Also Oracle and the shared target: the same lock as the run (P0); env passed the same safeguards.
    with live_target_lock(env), psycopg.connect(env.runner_url.get_secret_value()) as runner:
        report = run_generated(objects, {o.object_id: o.status for o in run.objects},
                               oracle_connect=oracle_connect, postgres_runner=runner)
    names = {o.object_id: o.name for o in objects}
    print()
    for line in summary_lines(report, names):
        print(line)
    path = out_dir / "generated_tests.json"
    path.write_text(json.dumps(report.as_json(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", nargs="?", type=Path, default=ROOT / "samples" / "oracle",
                        help="folder of Oracle .sql files (default: samples/oracle)")
    parser.add_argument("-o", "--out", type=Path, default=ROOT / "reports", help="where to write the run and report")
    parser.add_argument("--objects", nargs="+", help="only these objects (names, package names or object_ids)")
    parser.add_argument("--gemini", action="store_true", help="allow paid Gemini calls (needs GEMINI_API_KEY)")
    parser.add_argument("--gemini-budget", type=int, default=3 * GEMINI_MAX_TRIES,
                        help=f"most Gemini requests in the run (default {3 * GEMINI_MAX_TRIES}: one object's worst case)")
    parser.add_argument("--with-edge-cases", action="store_true", help="also run each object's generated cases")
    parser.add_argument("--with-generated", action="store_true",
                        help="M2 draft: after the run, also the generated tests for any object (advisory)")
    parser.add_argument("--dialect", default="oracle", choices=["oracle"],
                        help="the source language (decision 14: only oracle exists)")
    add_schema_map_argument(parser)
    args = parser.parse_args(argv)
    dialect = dialect_for(args.dialect)

    if not args.folder.is_dir():
        print(f"{args.folder} is not a folder. Nothing was run.")
        return EXIT_NOT_RUN
    try:
        schema_map = load_schema_map(args.schema_map)
    except SchemaMapFileError as exc:
        print(f"{exc} Nothing was run.")
        return EXIT_NOT_RUN
    with schema_map_in_use(schema_map):      # the run follows the map, as an API run follows its snapshot (D1)
        return _migrate(args, dialect)


def _migrate(args, dialect) -> int:
    sources = read_folder(args.folder)
    try:
        options = MigrationOptions(objects=args.objects, gemini=args.gemini,
                                   gemini_request_budget=args.gemini_budget if args.gemini else 0,
                                   with_edge_cases=args.with_edge_cases)
        require_oracle_user_name(settings.ORACLE_USER)      # the parser's, which may come from .env
        env = environment(args.gemini)
    except ValueError as exc:   # bad options (e.g. a budget with Gemini off), before anything runs
        print(f"{exc}\nNothing was run.")
        return EXIT_NOT_RUN
    try:
        print(f"Sources: {len(sources)} file(s) from {args.folder}")
        print_readiness(analyse(sources, dialect).readiness)
        schema = target_preparation(dialect)
        with live_target_lock(env):      # one live run per target: the worker's lock (P0)
            run = PipelineEngine(live_stages, dialect=dialect).run_migration(
                sources, options, env, schema=schema, progress=PrintProgress())
    except LiveTargetUnreachable as exc:     # a database unreachable: exit 4, as documented
        print(str(exc))
        return EXIT_FAILED
    except LiveRunRefused as exc:            # e.g. another live run holds the target: nothing ran
        print(str(exc))
        return EXIT_NOT_RUN
    except StoppedWithTables as exc:
        print(f"\n{exc} No run file was written.")
        return EXIT_FAILED
    except MigrationInputError as exc:
        print(f"The input cannot be migrated:\n{exc}\nNothing was run.")
        return EXIT_NOT_RUN
    except Exception as exc:  # noqa: BLE001 - never exit 1 (NEEDS HUMAN) for a crash
        # Only the type is printed: a driver's message can name hosts and users.
        logging.getLogger("migrate").debug("run stopped: %s", describe(exc))
        print(f"\nThe run stopped unexpectedly ({type(exc).__name__}). No run file was written. If it got as "
              "far as converting, objects may have been deployed: check the target before running again.")
        return EXIT_FAILED

    if run.problems:
        print("\nIt is not known whether the tables were migrated. Nothing was converted and Gemini was not called:"
              if any(p.startswith(COMMIT_UNKNOWN) for p in run.problems) else
              "\nThe tables could not be migrated. Nothing was converted and Gemini was not called:"
              if run.status is RunStatus.FAILED else
              "\nThe target is not ready. Nothing was converted and Gemini was not called:")
        for problem in run.problems:
            print(f"  - {problem}")
    counts = run.metrics.objects
    print(f"\n{run.status.value}: {counts.total} objects: {counts.passed} passed, {counts.passed_needs_review} need "
          f"sign-off, {counts.needs_human} need a human, {counts.not_converted} not converted, {counts.error} errors; "
          f"{len(run.tickets)} repair ticket(s).")
    for path in write_outputs(run, args.out):
        print(f"Wrote {path}")
    if args.with_generated and run.status is RunStatus.COMPLETED:
        try:
            print(f"Wrote {run_generated_tests(sources, run, environment(args.gemini), args.out)}")
        except Exception as exc:  # noqa: BLE001 - advisory: never changes the run's outcome
            print(f"Generated tests not run ({type(exc).__name__}); the run above is unaffected.")
    code, why = exit_status(run)
    print(why)
    return code


if __name__ == "__main__":
    sys.exit(main())
