"""The engine as the worker runs it for the demo (2 Dec 2026): the real pipeline on a throwaway target.

What runs is real: the parser, readiness, the converter (rules; Gemini OFF, no calls), the
restricted deployer, the repair loop and PostgreSQL validation. Two parts are stood in, and the
run says so in its own fields:

* Oracle's side of each test is its recorded answer (``oracle_answers: "recorded"``), as in
  scripts/build_run_fixture.py, because no live Oracle runs are authorised yet;
* the target's tables and test data come from the sample (``sample_target/``), because M3, which
  will create them from the customer's Oracle schema, is not built yet. Code that needs other
  tables is reported by the engine's own schema check (``problems``, status not_run).

Each run gets its own PostgreSQL database on the target server, created and dropped here, so runs
never see each other's objects and a repeated run starts clean. Development only: the restricted
roles get the test-suite passwords, so outside PV_ENV=development this refuses to run.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from app.contracts import MigrationOptions, MigrationRun, ProgressSink, SourceFile, TargetEnvironment
from app.migration.prepared_target import PreparedTargetSchema
from app.migration.target_roles import ensure_roles
from app.orchestration.pipeline import PipelineEngine
from app.orchestration.stages import recorded_stages

SAMPLE_TARGET = Path(__file__).with_name("sample_target")
TARGET_FILES = ("01_schema.sql", "02_seed_data.sql")
ROLE_PASSWORDS = {"pv_deployer": "pv_deployer", "pv_runner": "pv_runner"}   # as tests/target_pg.py
ENGINE_LABEL = "OracleToPostgresConverter + repair loop (demo worker; Gemini off; sample target)"


def with_database(url: str, database: str, *, user: str | None = None, password: str | None = None) -> str:
    """``url`` (postgresql://...) pointed at ``database``, optionally as another user."""
    parts = urlsplit(url)
    if parts.scheme not in ("postgresql", "postgres"):
        raise ValueError("the target admin URL must be a postgresql:// URL")
    netloc = parts.netloc
    if user:
        netloc = f"{quote(user, safe='')}:{quote(password or '', safe='')}@{netloc.rsplit('@', 1)[-1]}"
    return urlunsplit(("postgresql", netloc, f"/{database}", "", ""))


class DemoModeRefused(RuntimeError):
    """The demo engine runs only with PV_ENV=development."""


def run_demo_migration(sources: list[SourceFile], *, admin_url: str, pv_env: str | None,
                       run_id: str, progress: ProgressSink | None = None) -> MigrationRun:
    """Run the engine on ``sources`` against a fresh database on the target server.

    ``admin_url``: a superuser on the target server (settings.TARGET_DATABASE_URL in Docker).
    The database is dropped afterwards whatever happens; the result is the engine's MigrationRun.
    """
    if pv_env != "development":
        raise DemoModeRefused("the demo engine runs only with PV_ENV=development")
    import psycopg

    name = f"pv_run_{uuid.uuid4().hex[:10]}"
    server = psycopg.connect(with_database(admin_url, "postgres"), autocommit=True, connect_timeout=10)
    try:
        server.execute(f'CREATE DATABASE "{name}"')
        try:
            with psycopg.connect(with_database(admin_url, name), autocommit=True) as admin:
                for file in TARGET_FILES:
                    admin.execute((SAMPLE_TARGET / file).read_text(encoding="utf-8"))
                admin.autocommit = False
                ensure_roles(admin, deployer_password=ROLE_PASSWORDS["pv_deployer"],
                             runner_password=ROLE_PASSWORDS["pv_runner"])

            def role_url(role: str) -> str:
                return with_database(admin_url, name, user=role, password=ROLE_PASSWORDS[role])

            env = TargetEnvironment(
                oracle_dsn="recorded-answers", oracle_user="legacy", oracle_password="not-used",
                deployer_url=role_url("pv_deployer"), runner_url=role_url("pv_runner"), database_name=name)
            engine = PipelineEngine(recorded_stages, oracle_answers="recorded", label=ENGINE_LABEL)
            return engine.run_migration(sources, MigrationOptions(), env, schema=PreparedTargetSchema(),
                                        progress=progress, run_id=run_id)
        finally:
            server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                           "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
            server.execute(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        server.close()
