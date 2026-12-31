"""A worker process that is killed (SIGKILL) just before or just after the migrator's commit. Run by test_killed_worker.py.

Arguments: the platform database's URL, the run's id, the target's name, "before" or "after"."""

import os
import signal
import sys

import psycopg
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.contracts import MigrationOptions
from app.migration.target_roles import SCHEMA_OWNER_ROLE
from app.orchestration import job_tracking, migration_runs
from app.orchestration.pipeline import PipelineEngine
from app.orchestration.stages import live_stages_with
from app.schema.migrator import LiveSchemaMigrator
from tests.test_live_schema_migrator import Oracle, Target

app_url, run_id, target_name, when = sys.argv[1:]


class Killed(psycopg.Connection):
    def commit(self):
        if when == "after":
            super().commit()
        os.kill(os.getpid(), signal.SIGKILL)


def engine(sources, *, run_id, progress, **_):
    target, oracle = Target(target_name), Oracle()
    schema = LiveSchemaMigrator(target.owner_url, oracle,
                                lambda url: (Killed if SCHEMA_OWNER_ROLE in url else psycopg.Connection).connect(url))
    return PipelineEngine(live_stages_with(dialect=oracle), dialect=oracle).run_migration(
        sources, MigrationOptions(), target.env, schema=schema, progress=progress, run_id=run_id)


migration_runs.SessionLocal = job_tracking.SessionLocal = sessionmaker(bind=create_engine(app_url), expire_on_commit=False)
print("ended:", migration_runs.execute_run(run_id, engine, admin_url="postgresql://unused:unused@127.0.0.1:1/x",
                                           pv_env="development"))
