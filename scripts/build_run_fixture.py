"""Build the MigrationRun sample fixture (contract 0.11) from a real run of the sample.

What runs is real: the parser, PreparedTargetSchema, the converter (Gemini OFF: no calls,
no key needed), the restricted deployer and the repair loop, on PostgreSQL. Only Oracle's
side of each test is its recorded answer (ORACLE_EXPECTED, checked against live Oracle 23
by scripts/run_validation.py), so no Oracle is needed. The run says so: oracle_answers is
"recorded". Since M1 the run is made by the engine itself (app.orchestration.pipeline,
with stages.recorded_stages); scripts/migrate.py runs the same engine against live Oracle.

Needs only the target-db container: it creates a throwaway database, loads
samples/postgres/01_schema.sql and 02_seed_data.sql, sets up the roles and the helper
(target_roles.ensure_roles, with the same role passwords the test suite uses), and drops
the database afterwards. The real target database is never touched.

From the repo root:
    python scripts/build_run_fixture.py
    python scripts/build_run_fixture.py -o reports/migration_run.json

Environment: PV_TEST_ADMIN_URL, a superuser URL (default as in backend/tests/target_pg.py).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.contracts import MigrationOptions, SourceFile, TargetEnvironment  # noqa: E402
from app.migration.prepared_target import PreparedTargetSchema  # noqa: E402
from app.migration.target_roles import ensure_roles  # noqa: E402
from app.orchestration.pipeline import PipelineEngine  # noqa: E402
from app.orchestration.stages import recorded_stages  # noqa: E402

ADMIN_URL = os.getenv("PV_TEST_ADMIN_URL", "postgresql://sandbox:sandbox@localhost:5433/postgres")
PASSWORDS = {"pv_deployer": "pv_deployer", "pv_runner": "pv_runner"}   # as backend/tests/target_pg.py
DEFAULT_OUT = ROOT / "backend" / "tests" / "fixtures" / "migration_run_sample.json"
ENGINE = "OracleToPostgresConverter + repair loop (scripts/build_run_fixture.py; Gemini off)"


def _url(base: str, *, database: str, user: str | None = None, password: str | None = None) -> str:
    parts = urlsplit(base)
    netloc = parts.netloc.rsplit("@", 1)[-1]
    if user:
        netloc = f"{user}:{password}@{netloc}"
    elif "@" in parts.netloc:
        netloc = parts.netloc
    return urlunsplit((parts.scheme, netloc, f"/{database}", "", ""))


def build(admin_url: str, sources: list[SourceFile] | None = None) -> dict:
    """The sample (or ``sources``, e.g. a deliberately broken sample in a test), run by the engine
    (M1: PipelineEngine with recorded answers) on a throwaway database."""
    import psycopg

    started = datetime.now(timezone.utc)
    sources = sources or [SourceFile.of(p.name, p.read_text(encoding="utf-8"))
                          for p in sorted((ROOT / "samples" / "oracle").glob("*.sql"))]
    name = f"pv_fixture_{uuid.uuid4().hex[:8]}"
    server = psycopg.connect(admin_url, autocommit=True, connect_timeout=5)
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with psycopg.connect(_url(admin_url, database=name), autocommit=True) as admin:
            for path in ("01_schema.sql", "02_seed_data.sql"):
                admin.execute((ROOT / "samples" / "postgres" / path).read_text(encoding="utf-8"))
            admin.autocommit = False
            ensure_roles(admin, deployer_password=PASSWORDS["pv_deployer"], runner_password=PASSWORDS["pv_runner"])
        env = TargetEnvironment(
            oracle_dsn="recorded-answers", oracle_user="legacy", oracle_password="not-used",
            deployer_url=_url(admin_url, database=name, user="pv_deployer", password=PASSWORDS["pv_deployer"]),
            runner_url=_url(admin_url, database=name, user="pv_runner", password=PASSWORDS["pv_runner"]),
            database_name=name)
        engine = PipelineEngine(recorded_stages, oracle_answers="recorded", label=ENGINE)
        run = engine.run_migration(sources, MigrationOptions(), env, schema=PreparedTargetSchema(),
                                   run_id=f"sample-{started:%Y%m%d%H%M%S}")
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()
    data = run.model_dump(mode="json")
    data["schema_result"]["database"] = "target"   # the throwaway name is noise in a committed fixture
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-o", "--output", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    data = build(ADMIN_URL)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    m = data["metrics"]["objects"]
    print(f"{data['status']}: {sum(m.values())} objects: {m['passed']} passed, {m['passed_needs_review']} need "
          f"sign-off, {m['needs_human']} need a human, {m['not_converted']} not converted, {m['error']} errors.")
    print(f"Wrote {args.output}")
    return 0 if data["status"] == "completed" else 1


if __name__ == "__main__":
    from app.schema.active import schema_map_in_use
    from app.schema.cli import load_schema_map

    with schema_map_in_use(load_schema_map(None)):     # the sample's map, said here: no default behind it
        sys.exit(main())
