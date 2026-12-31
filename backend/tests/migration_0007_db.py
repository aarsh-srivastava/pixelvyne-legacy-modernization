"""Throwaway databases for the tests of migration 0007: made at any revision, damaged on purpose, dumped.

``Db.old`` runs Alembic as it was before the guard: env.py of 233623f (alembic_env_233623f.txt, an exact
copy) with revisions 0001 to 0006 only, so a database can be built that lost its snapshots.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config

from app.config import settings

ADMIN_URL = os.getenv("PV_TEST_ADMIN_URL", "postgresql://sandbox:sandbox@localhost:5433/postgres")
BACKEND = Path(__file__).resolve().parents[1]
FROZEN = ("migration_runs", "fix_verifications", "audit_events")


def _with_name(name: str) -> str:
    from app.orchestration.demo_engine import with_database

    return with_database(ADMIN_URL, name)


def tool(name: str, *args: str, **kw: Any) -> subprocess.CompletedProcess:
    if shutil.which(name) is None:         # worded so that PV_REQUIRE_DB=1 turns it into a failure
        pytest.skip(f"PostgreSQL tool {name} not reachable (not installed)")
    return subprocess.run([name, *args], check=True, capture_output=True, **kw)


class Db:
    def __init__(self, server: psycopg.Connection, tmp: Path):
        self.server, self.tmp, self.name = server, tmp, f"pv_m7_{uuid.uuid4().hex[:10]}"
        server.execute(f'CREATE DATABASE "{self.name}"')
        self.url = _with_name(self.name)
        self.sqlalchemy_url = self.url.replace("postgresql://", "postgresql+psycopg://", 1)

    # -------------------------------------------------------------- Alembic

    def _config(self, scripts: Path, output: io.StringIO | None = None) -> Config:
        settings.APP_DATABASE_URL = self.sqlalchemy_url          # restored by the fixture
        config = Config(output_buffer=output, stdout=io.StringIO())
        config.set_main_option("script_location", str(scripts))
        return config

    def alembic(self, verb: str, revision: str) -> None:
        getattr(command, verb)(self._config(BACKEND / "alembic"), revision)

    def offline(self, verb: str, revision: str, output: io.StringIO) -> None:
        getattr(command, verb)(self._config(BACKEND / "alembic", output), revision, sql=True)

    def old(self, verb: str, revision: str) -> None:
        scripts = self.tmp / "old_alembic"
        if not scripts.exists():
            (scripts / "versions").mkdir(parents=True)
            (scripts / "env.py").write_text((BACKEND / "tests" / "alembic_env_233623f.txt").read_text("utf-8"), "utf-8")
            for number in range(1, 7):
                source = next((BACKEND / "alembic" / "versions").glob(f"{number:04d}_*.py"))
                shutil.copy(source, scripts / "versions" / source.name)
        getattr(command, verb)(self._config(scripts), revision)

    # -------------------------------------------------------------- rows

    def sql(self, statement: str, *params: Any) -> list[tuple]:
        with psycopg.connect(self.url, autocommit=True) as conn:
            cursor = conn.execute(statement, params or None)
            return cursor.fetchall() if cursor.description else []

    def revision(self) -> str | None:
        rows = self.sql("SELECT version_num FROM alembic_version")
        return rows[0][0] if rows else None

    def project(self, name: str, schema_map: dict | None = None) -> str:
        """As main's code inserts it; with a map, as #53's does."""
        values = ("INSERT INTO projects (id, name, source_dialect, target_dialect, status{0}) "
                  "VALUES (gen_random_uuid(), %s, 'oracle', 'postgresql', 'created'{1}) RETURNING id")
        if schema_map is None:
            return str(self.sql(values.format("", ""), name)[0][0])
        return str(self.sql(values.format(", schema_map", ", %s::jsonb"), name, json.dumps(schema_map))[0][0])

    def run(self, project: str, objects: list[str] | None, *, schema_map: dict | None = None, status: str = "completed",
            **more: Any) -> str:
        """A run whose stored result names ``objects`` (None: no result), with a ticket for the first."""
        result = None if objects is None else {
            "discovered": objects, "objects": [{"object_id": o, "reason": None} for o in objects],
            "tickets": [{"object_id": o, "ticket_id": f"r/{o}"} for o in objects[:1]], **more}
        columns, values = "", ""
        params: list[Any] = [project, status, json.dumps([{"path": "a.sql", "sha256": "x", "size_bytes": 1, "content": "-- a"}]),
                             None if result is None else json.dumps(result)]
        if schema_map is not None:
            columns, values = ", schema_map", ", %s::jsonb"
            params.append(json.dumps(schema_map))
        return str(self.sql(f"INSERT INTO migration_runs (id, project_id, status, inputs, result{columns}) "
                            f"VALUES (gen_random_uuid(), %s, %s, %s::jsonb, %s::jsonb{values}) RETURNING id", *params)[0][0])

    def fix(self, run: str, object_id: str, status: str = "done") -> str:
        return str(self.sql("INSERT INTO fix_verifications (id, run_id, object_id, ticket_id, status, code, shown_code) VALUES "
                            "(gen_random_uuid(), %s, %s, %s, %s, 'SELECT 1', 'SELECT 1') RETURNING id",
                            run, object_id, f"r/{object_id}", status)[0][0])

    def user(self) -> str:
        return str(self.sql("INSERT INTO users (id, email, name, role, password_hash, active, failed_logins) VALUES "
                            "(gen_random_uuid(), %s, 'E', 'engineer', 'x', true, 0) RETURNING id",
                            f"{uuid.uuid4().hex[:8]}@example.com")[0][0])

    def event(self, project: str, detail: Any, *, action: str = "schema_map_changed", user: str | None = None,
              actor: str | None = None, target_type: str = "project") -> None:
        if actor is None:                  # as the application writes it: the user's own email
            actor = self.sql("SELECT email FROM users WHERE id = %s", user)[0][0] if user else "e@example.com"
        self.sql("INSERT INTO audit_events (id, user_id, actor, action, target_type, target_id, detail) VALUES "
                 "(gen_random_uuid(), %s, %s, %s, %s, %s, %s::jsonb)", user, actor, action, target_type, project,
                 json.dumps(detail))

    def old_put(self, project: str, new_map: dict, *, user: str, event: bool = True) -> int:
        """PUT /schema-map as #53's code does it: the change, then (a second commit) an event with no state."""
        before, = self.sql("SELECT schema_map FROM projects WHERE id = %s", project)[0]
        version, = self.sql("UPDATE projects SET schema_map = %s::jsonb, schema_map_version = schema_map_version + 1 "
                            "WHERE id = %s RETURNING schema_map_version", json.dumps(new_map), project)[0]
        if event:
            self.event(project, {"before": before, "after": new_map, "version": version}, user=user)
        return version

    def state(self, project: str) -> tuple[Any, str | None, int]:
        return self.sql("SELECT schema_map, schema_map_state, schema_map_version FROM projects WHERE id = %s", project)[0]

    def repair(self, project: str) -> dict[str, Any]:
        """0007's latest record of the project."""
        return self.sql("SELECT detail FROM audit_events WHERE action = 'schema_map_repair' AND target_id = %s "
                        "ORDER BY at DESC LIMIT 1", project)[0][0]

    def frozen(self) -> dict[tuple[str, str], str]:
        """Every run, fix check and audit row as text, without the two columns 0006 and 0007 add (as NULL)."""
        return {(table, str(key)): row for table in FROZEN for key, row in self.sql(
            f"SELECT id, (to_jsonb(t) - 'schema_map_established' - CASE WHEN to_jsonb(t)->'schema_map' = 'null' "
            f"THEN 'schema_map' ELSE '' END)::text FROM {table} t")}

    # -------------------------------------------------------------- dumps

    def sha(self) -> str:
        """SHA-256 of a full pg_dump. \\restrict and \\unrestrict lines hold a random key."""
        dump = tool("pg_dump", self.url).stdout
        kept = [line for line in dump.splitlines() if not line.startswith((b"\\restrict", b"\\unrestrict"))]
        return hashlib.sha256(b"\n".join(kept)).hexdigest()

    def copy(self, how: str) -> Db:
        """This database dumped and restored into a new one."""
        target, file = Db(self.server, self.tmp), self.tmp / f"{uuid.uuid4().hex}.dump"
        try:
            if how == "psql -1":
                tool("pg_dump", "-f", str(file), self.url)
                tool("psql", "-X", "-q", "-1", "-v", "ON_ERROR_STOP=1", "-f", str(file), target.url)
            else:
                tool("pg_dump", "-Fc", "-f", str(file), self.url)
                tool("pg_restore", *(["--single-transaction"] if how == "single transaction" else []), "-d", target.url,
                     str(file))
        except BaseException:
            target.drop()
            raise
        return target

    def drop(self) -> None:
        self.server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND "
                            "pid <> pg_backend_pid()", (self.name,))
        self.server.execute(f'DROP DATABASE IF EXISTS "{self.name}"')


@pytest.fixture
def make_db(tmp_path, monkeypatch):
    """make_db(): an empty database. make_db(other, how): a restored copy of it. All dropped at the end."""
    try:
        server = psycopg.connect(_with_name("postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL not reachable ({type(exc).__name__})")
    monkeypatch.setattr(settings, "APP_DATABASE_URL", settings.APP_DATABASE_URL)      # put back at the end
    made: list[Db] = []

    def make(source: Db | None = None, how: str = "plain") -> Db:
        made.append(Db(server, tmp_path) if source is None else source.copy(how))
        return made[-1]

    try:
        yield make
    finally:
        for db in made:
            db.drop()
        server.close()


@pytest.fixture
def db(make_db):
    return make_db()
