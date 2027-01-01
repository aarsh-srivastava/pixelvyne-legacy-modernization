"""The worker's engine choice and the live engine (P0, 10 Dec 2026).

``run_configured_engine`` is what the worker runs (migration_runs.execute_run). It picks the engine
from ``PV_ENGINE``:

* ``demo``: demo_engine.run_demo_migration, unchanged (development only);
* ``live``: the pipeline scripts/migrate.py runs: live Oracle (as ORACLE_USER, with connect and call
  time limits), the prepared target as pv_deployer and pv_runner, PreparedTargetSchema, Gemini off;
* unset: ``demo`` with PV_ENV=development; anywhere else the run is refused (no silent default).

Safety rules of the live engine (Aarsh's decisions of 10 Dec):

* **Non-production Oracle only.** Tests execute the Oracle originals (each call is rolled back, but
  sequence draws, autonomous transactions and outside effects are not), so a live run is refused
  unless the operator confirms with ``PV_ORACLE_NON_PRODUCTION=true`` that ORACLE_DSN is a copy.
  The worker and scripts/migrate.py both refuse without it. It is a fail-closed confirmation by the
  operator, not a check of the database's identity. The database's side: the connected schema must own
  the marker table PV_DISPOSABLE_COPY (source_guard.py), checked on the connection that runs the
  tests before anything runs on it or is deployed to the target.
* **Restricted roles only.** TARGET_DEPLOYER_URL and TARGET_RUNNER_URL; no admin connection. The
  target is prepared beforehand (setup_target_roles.py, the tables): if it is not, the engine's own
  schema check reports it and nothing is deployed. With ``PV_TARGET_PREPARATION=migrate`` the run creates the
  tables itself in an empty target, as pv_schema_owner (TARGET_SCHEMA_OWNER_URL), and copies the rows;
  that role is used for nothing else, and no converted code runs as it.
* **One live run per target database.** Live runs share the prepared target, so a second one fails
  at once. The lock is a PostgreSQL session advisory lock held on its own connection for the whole
  run: released when the run ends or fails, and by PostgreSQL itself if the worker dies. The worker
  and scripts/migrate.py take the same lock (same key, in the target database), so they exclude
  each other too. It identifies the database the deployer URL reaches: two different databases
  (or servers) are two targets.
* **No secrets out.** Settings are SecretStr; refusals name settings, never values; masking covers
  the two URLs (security/masking.py).
* **No live fix checks yet** (fix_runs.py): the demo checks a fix by replaying the whole run, which
  live would do against Oracle and the shared target. That needs its own design.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

from app.contracts import MigrationOptions, MigrationRun, ProgressSink, SourceFile, TargetEnvironment

#: The advisory lock key every live run takes in the target database ("PVLIVE"). Advisory locks are
#: per database, so the lock is per target.
LIVE_LOCK_KEY = 0x50564C495645
LIVE_LABEL = "PipelineEngine: OracleToPostgresConverter + repair loop (worker; live Oracle; Gemini off)"
LIVE_TARGET_SETTINGS = ("TARGET_DEPLOYER_URL", "TARGET_RUNNER_URL")

NOT_CHOSEN = ("PV_ENGINE is not set. Outside development the engine must be chosen explicitly: set "
              "PV_ENGINE=live (the demo engine runs only with PV_ENV=development). Nothing was run.")
DEMO_OUTSIDE_DEVELOPMENT = ("PV_ENGINE=demo runs only with PV_ENV=development (the sample and Oracle's recorded "
                            "answers). Outside development set PV_ENGINE=live. Nothing was run.")
NON_PRODUCTION = ("Live runs execute the original code on Oracle during tests, so they are allowed only against "
                  "a non-production copy of Oracle. If ORACLE_DSN is such a copy, set "
                  "PV_ORACLE_NON_PRODUCTION=true. Nothing was run.")
NO_SCHEMA_OWNER = ("PV_TARGET_PREPARATION=migrate needs TARGET_SCHEMA_OWNER_URL (pv_schema_owner on the empty target, "
                   "from setup_target_roles.py --schema-owner). Nothing was run.")
UNKNOWN_PREPARATION = ('PV_TARGET_PREPARATION must be "prepared" (the default) or "migrate". Nothing was run.')
BUSY = ("Another live run is using this target database. Live runs share the prepared target, so only one "
        "runs at a time: start this run again when the other has finished. Nothing was run.")
UNREACHABLE = ("The target database could not be reached as the deployer role (TARGET_DEPLOYER_URL) to start "
               "the live run. Check the target and the setting. Nothing was run.")


class LiveRunRefused(RuntimeError):
    """A live run cannot start. The message names settings, never values: it is shown to the user."""


class LiveTargetUnreachable(LiveRunRefused):
    """The target could not be reached to take the lock (the CLI exits 4 for it, as for any database)."""


def engine_name(pv_env: str | None, configured: str | None) -> str:
    """The engine to run: PV_ENGINE, else "demo" in development. The demo only ever in development."""
    name = configured or ("demo" if pv_env == "development" else None)
    if name is None:
        raise LiveRunRefused(NOT_CHOSEN)
    if name == "demo" and pv_env != "development":
        raise LiveRunRefused(DEMO_OUTSIDE_DEVELOPMENT)
    return name


def confirmed_non_production(value: object) -> bool:
    """PV_ORACLE_NON_PRODUCTION as the worker (a bool setting) or the CLI (a shell string) gives it."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def run_configured_engine(sources: list[SourceFile], *, admin_url: str, pv_env: str | None, run_id: str,
                          progress: ProgressSink | None = None) -> MigrationRun:
    """The worker's engine (migration_runs.execute_run's default)."""
    from app.config import settings

    if engine_name(pv_env, settings.PV_ENGINE) == "demo":
        from app.orchestration.demo_engine import run_demo_migration

        return run_demo_migration(sources, admin_url=admin_url, pv_env=pv_env, run_id=run_id, progress=progress)
    return run_live_migration(sources, run_id=run_id, progress=progress)


def live_environment(settings: Any) -> TargetEnvironment:
    """The live TargetEnvironment from the settings, or a refusal naming what is missing."""
    from pydantic import ValidationError

    if not confirmed_non_production(settings.PV_ORACLE_NON_PRODUCTION):
        raise LiveRunRefused(NON_PRODUCTION)

    def value(name: str) -> str:
        secret = getattr(settings, name, None)
        return secret.get_secret_value() if secret is not None else ""

    missing = [name for name in LIVE_TARGET_SETTINGS if not value(name)]
    if missing:
        raise LiveRunRefused(f"Live runs need {' and '.join(missing)} (the restricted roles on the prepared "
                             "target, from setup_target_roles.py). Nothing was run.")
    try:
        return TargetEnvironment(
            oracle_dsn=settings.ORACLE_DSN, oracle_user=settings.ORACLE_USER, oracle_password=settings.ORACLE_PASSWORD,
            deployer_url=value("TARGET_DEPLOYER_URL"), runner_url=value("TARGET_RUNNER_URL"),
            database_name=settings.TARGET_DATABASE_NAME)
    except ValidationError as exc:     # field names only: pydantic's text would echo the values
        names = sorted({str(e["loc"][0]) for e in exc.errors() if e.get("loc")})
        fields = {"oracle_dsn": "ORACLE_DSN", "oracle_user": "ORACLE_USER", "oracle_password": "ORACLE_PASSWORD",
                  "deployer_url": "TARGET_DEPLOYER_URL", "runner_url": "TARGET_RUNNER_URL",
                  "database_name": "TARGET_DATABASE_NAME"}
        raise LiveRunRefused(f"These live settings are not valid: {', '.join(fields.get(n, n) for n in names)}. "
                             "The target URLs must be postgresql:// URLs. Nothing was run.") from None


@contextlib.contextmanager
def live_target_lock(env: TargetEnvironment) -> Iterator[None]:
    """Hold the target's live-run lock for the block, or refuse at once if another run holds it."""
    import psycopg

    try:
        conn = psycopg.connect(env.deployer_url.get_secret_value(), autocommit=True, connect_timeout=10)
    except psycopg.Error:
        raise LiveTargetUnreachable(UNREACHABLE) from None
    try:
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LIVE_LOCK_KEY,)).fetchone()[0]:
            raise LiveRunRefused(BUSY)
        try:
            yield
        finally:
            with contextlib.suppress(psycopg.Error):     # a lost connection has released it already
                conn.execute("SELECT pg_advisory_unlock(%s)", (LIVE_LOCK_KEY,))
    finally:
        conn.close()


def source_dialect():
    """The source dialect of live runs (tests replace it with a stand-in for Oracle)."""
    from app.orchestration.oracle_dialect import ORACLE

    return ORACLE


def schema_migrator(preparation: str | None, owner_url: Any, dialect: Any) -> Any:
    """Who makes the target's tables: ``prepared`` checks what is there, ``migrate`` creates and copies them.

    The only place that reads the choice, for the worker and scripts/migrate.py. Any other word is refused, and
    ``migrate`` without the owner's URL (a SecretStr) is refused, never replaced by ``prepared``."""
    if preparation == "prepared":
        from app.migration.prepared_target import PreparedTargetSchema

        return PreparedTargetSchema()
    if preparation != "migrate":
        raise LiveRunRefused(UNKNOWN_PREPARATION)
    if owner_url is None or not owner_url.get_secret_value().startswith(("postgresql://", "postgres://")):
        raise LiveRunRefused(NO_SCHEMA_OWNER)
    from app.schema.migrator import LiveSchemaMigrator

    return LiveSchemaMigrator(owner_url, dialect)


def run_live_migration(sources: list[SourceFile], *, run_id: str, progress: ProgressSink | None = None,
                       settings: Any = None) -> MigrationRun:
    """The pipeline as scripts/migrate.py runs it, with the worker's settings, under the target lock."""
    from app.orchestration.pipeline import PipelineEngine
    from app.orchestration.stages import live_stages_with

    if settings is None:
        from app.config import settings
    env = live_environment(settings)
    dialect = source_dialect()
    schema = schema_migrator(settings.PV_TARGET_PREPARATION, settings.TARGET_SCHEMA_OWNER_URL, dialect)
    with live_target_lock(env):
        engine = PipelineEngine(live_stages_with(dialect=dialect), dialect=dialect, label=LIVE_LABEL)
        return engine.run_migration(sources, MigrationOptions(), env, schema=schema,
                                    progress=progress, run_id=run_id)
