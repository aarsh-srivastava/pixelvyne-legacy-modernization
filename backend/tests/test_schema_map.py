"""Schema maps (milestone "schema-aware migration", part A): rules, API, run snapshots, migration 0006."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from app.schema.schema_map import (
    MAX_ENTRIES,
    SchemaMapError,
    default_schema_map,
    target_for,
    upload_schema,
    validate_schema_map,
)

UPLOAD = upload_schema()


# ------------------------------------------------------------------ rules

def test_the_default_is_the_upload_schema_to_public():
    assert UPLOAD == "legacy"                                   # ORACLE_USER unset in tests
    assert default_schema_map() == {"legacy": "public"}
    assert validate_schema_map(default_schema_map()) == {"legacy": "public"}


def test_keys_are_normalised_like_object_ids_and_the_result_is_sorted():
    # "HR" quoted in upper case is HR; a quoted mixed-case "Hr" is another schema and is refused (F1).
    got = validate_schema_map({"LEGACY": "public", '"HR"': "hr_target", "Sales$1": "sales"})
    assert got == {"hr": "hr_target", "legacy": "public", "sales$1": "sales"}
    assert list(got) == sorted(got)


@pytest.mark.parametrize("raw, problem", [
    (None, "must be an object"), ([], "must be an object"), ({}, "empty"),
    ({"legacy": "public", "LEGACY": "public"}, "are the same Oracle schema"),
    ({"legacy": "public", '"LEGACY"': "x"}, "are the same Oracle schema"),
    ({"legacy": "public", '"Legacy"': "x"}, "quoted, case-sensitive Oracle schema name"),
    ({"legacy": "public", "my schema": "x"}, "not an Oracle schema name PixelVyne can map"),
    ({"legacy": "public", "a.b": "x"}, "not an Oracle schema name"),
    ({"legacy": "public", 1: "x"}, "not an Oracle schema name"),
    ({"legacy": "public", "hr": 5}, "must be a name"),
    ({"legacy": "public", "hr": "public"}, "both map to public"),
    ({"legacy": "public", "hr": "t", "fin": "t"}, "both map to t"),
    ({"hr": "hr_target"}, "upload schema legacy must be in the map"),
    ({"legacy": "legacy_pg"}, "must map to public for now"),
    ({"legacy": "public", "hr": "Hr_Target"}, "not a plain lower-case identifier"),
    ({"legacy": "public", "hr": "hr; DROP TABLE x"}, "not a plain lower-case identifier"),
    ({"legacy": "public", "hr": "select"}, "reserved"),
    ({"legacy": "public", "hr": "pg_catalog"}, "system schema"),
    ({"legacy": "public", "hr": "information_schema"}, "system schema"),
    ({"legacy": "public", "hr": "a" * 64}, "not a plain lower-case identifier"),
])
def test_an_unusable_map_is_refused_with_its_reason(raw, problem):
    with pytest.raises(SchemaMapError) as caught:
        validate_schema_map(raw)
    assert any(problem in p for p in caught.value.problems), caught.value.problems


def test_every_problem_is_reported_at_once():
    with pytest.raises(SchemaMapError) as caught:
        validate_schema_map({"hr": "select", "fin": "pg_x", "a b": "t"})
    assert len(caught.value.problems) == 4                      # three bad entries and the missing upload schema


def test_too_many_entries_are_refused():
    many = {"legacy": "public", **{f"s{i}": f"t{i}" for i in range(MAX_ENTRIES)}}
    with pytest.raises(SchemaMapError, match=f"at most {MAX_ENTRIES}"):
        validate_schema_map(many)
    validate_schema_map(dict(list(many.items())[:MAX_ENTRIES]))


def test_lookups_never_fall_back_to_public():
    schema_map = validate_schema_map({"legacy": "public", "hr": "hr_target"})
    assert target_for(schema_map, "HR") == "hr_target" and target_for(schema_map, '"HR"') == "hr_target"
    assert target_for(schema_map, '"Legacy"') is None and target_for(schema_map, '"legacy"') is None    # F1
    assert target_for(schema_map, "finance") is None and target_for(schema_map, "bad name") is None


def test_there_is_no_helper_that_reads_a_missing_map_as_the_default():
    import app.schema.schema_map as module

    assert not hasattr(module, "effective_schema_map")          # removed by migration 0007


# ------------------------------------------------------------------ API and run snapshots (PostgreSQL)

psycopg = pytest.importorskip("psycopg")

from app.config import settings  # noqa: E402
from app.database.models import AuditEvent, MigrationRunRecord, Project  # noqa: E402
from tests.test_auth import _login, _user  # noqa: E402
from tests.test_migration_runs import ADMIN_URL, _with_db, api, app_db, new_project  # noqa: E402,F401


def test_a_new_project_starts_with_the_default_map(api):
    project = new_project(api)
    got = api.get(f"/api/v1/projects/{project}/schema-map")
    assert got.status_code == 200
    assert got.json() == {"schema_map": {"legacy": "public"}, "version": 1, "upload_schema": "legacy",
                          "state": "established", "blocked_reason": None}


def test_a_change_is_validated_versioned_and_audited(api, app_db):
    project = new_project(api)
    put = api.put(f"/api/v1/projects/{project}/schema-map",
                  json={"schema_map": {"LEGACY": "public", "HR": "hr_target"}, "version": 1})
    assert put.status_code == 200, put.text
    assert put.json() == {"schema_map": {"hr": "hr_target", "legacy": "public"}, "version": 2, "upload_schema": "legacy",
                          "state": "established", "blocked_reason": None}
    assert api.get(f"/api/v1/projects/{project}/schema-map").json()["version"] == 2
    session, _ = app_db
    with session() as db:
        event = db.query(AuditEvent).filter(AuditEvent.action == "schema_map_changed",
                                            AuditEvent.target_id == project).one()
        assert event.target_id == project
        assert event.detail == {"before": {"legacy": "public"}, "after": {"hr": "hr_target", "legacy": "public"},
                                "previous_state": "established", "state": "established", "version": 2,
                                "reason": None}


def test_an_invalid_map_is_refused_and_nothing_changes(api):
    project = new_project(api)
    bad = api.put(f"/api/v1/projects/{project}/schema-map",
                  json={"schema_map": {"legacy": "public", "hr": "public", "x y": "z"}, "version": 1})
    assert bad.status_code == 422
    problems = bad.json()["detail"]["problems"]
    assert any("both map to public" in p for p in problems) and any("x y" in p for p in problems)
    assert api.get(f"/api/v1/projects/{project}/schema-map").json() == {
        "schema_map": {"legacy": "public"}, "version": 1, "upload_schema": "legacy", "state": "established",
        "blocked_reason": None}


def test_a_change_based_on_a_stale_version_is_refused(api):
    project = new_project(api)
    first = api.put(f"/api/v1/projects/{project}/schema-map",
                    json={"schema_map": {"legacy": "public", "hr": "hr_a"}, "version": 1})
    second = api.put(f"/api/v1/projects/{project}/schema-map",            # read version 1 too, before the first
                     json={"schema_map": {"legacy": "public", "hr": "hr_b"}, "version": 1})
    assert first.status_code == 200 and second.status_code == 409
    assert "now version 2" in second.json()["detail"]
    assert api.get(f"/api/v1/projects/{project}/schema-map").json()["schema_map"] == {"hr": "hr_a", "legacy": "public"}


def test_unknown_projects_are_404(api):
    missing = uuid.uuid4()
    assert api.get(f"/api/v1/projects/{missing}/schema-map").status_code == 404
    assert api.put(f"/api/v1/projects/{missing}/schema-map",
                   json={"schema_map": {"legacy": "public"}, "version": 1}).status_code == 404


def test_viewers_may_read_but_not_change_it(api, app_db, monkeypatch):
    project = new_project(api)
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    viewer = _user(app_db, "viewer")
    _login(api, viewer)
    assert api.get(f"/api/v1/projects/{project}/schema-map").status_code == 200
    assert api.put(f"/api/v1/projects/{project}/schema-map",
                   json={"schema_map": {"legacy": "public", "hr": "h"}, "version": 1}).status_code == 403
    api.cookies.clear()
    assert api.get(f"/api/v1/projects/{project}/schema-map").status_code == 401


def test_a_run_keeps_its_own_snapshot(api, app_db):
    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    api.put(f"/api/v1/projects/{project}/schema-map",
            json={"schema_map": {"legacy": "public", "hr": "hr_target"}, "version": 1})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    api.put(f"/api/v1/projects/{project}/schema-map",                    # changed after the run was created
            json={"schema_map": {"legacy": "public", "hr": "hr_other", "finance": "fin"}, "version": 2})
    shown = api.get(f"/api/v1/runs/{run_id}").json()
    assert shown["schema_map"] == {"hr": "hr_target", "legacy": "public"}
    session, _ = app_db
    with session() as db:
        assert db.get(MigrationRunRecord, uuid.UUID(run_id)).schema_map == {"hr": "hr_target", "legacy": "public"}


def test_a_run_never_starts_with_a_map_the_api_would_refuse(api, app_db):
    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    session, _ = app_db
    with session() as db:                                                # changed outside the API
        db.get(Project, uuid.UUID(project)).schema_map = {"legacy": "public", "hr": "pg_catalog"}
        db.commit()
    refused = api.post(f"/api/v1/projects/{project}/runs")
    assert refused.status_code == 422 and "schema map cannot be used" in refused.json()["detail"]
    assert refused.json()["detail"].endswith("system schema, not a migration target. Fix it before starting a run.")
    with session() as db:
        assert db.query(MigrationRunRecord).filter(MigrationRunRecord.project_id == uuid.UUID(project)).count() == 0


def test_runs_from_before_schema_maps_still_read(api, app_db):
    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    session, _ = app_db
    with session() as db:
        db.get(MigrationRunRecord, uuid.UUID(run_id)).schema_map = None
        db.commit()
    shown = api.get(f"/api/v1/runs/{run_id}")
    assert shown.status_code == 200 and shown.json()["schema_map"] is None


# ------------------------------------------------------------------ migration 0006 on a throwaway database

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def blank_db(monkeypatch):
    try:
        server = psycopg.connect(_with_db(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL not reachable ({type(exc).__name__})")
    name = f"pv_alembic_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    url = _with_db(ADMIN_URL, name)
    monkeypatch.setattr(settings, "APP_DATABASE_URL", url.replace("postgresql://", "postgresql+psycopg://", 1))
    try:
        yield url
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                       (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


def _alembic(direction: str, revision: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    getattr(command, direction)(cfg, revision)


def _columns(url: str, table: str) -> dict[str, tuple[str, str, str | None]]:
    with psycopg.connect(url) as conn:
        rows = conn.execute("SELECT column_name, data_type, is_nullable, column_default FROM information_schema.columns "
                            "WHERE table_name = %s", (table,)).fetchall()
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


def test_0006_upgrades_existing_rows_and_downgrades_cleanly(blank_db):
    _alembic("upgrade", "0005")
    with psycopg.connect(blank_db, autocommit=True) as conn:              # a project and a run from before
        project = conn.execute("INSERT INTO projects (id, name, source_dialect, target_dialect, status) "
                               "VALUES (gen_random_uuid(), 'old', 'oracle', 'postgresql', 'created') RETURNING id"
                               ).fetchone()[0]
        conn.execute("INSERT INTO migration_runs (id, project_id, status, inputs) VALUES (gen_random_uuid(), %s, "
                     "'completed', '[]'::jsonb)", (project,))
    _alembic("upgrade", "0006")
    with psycopg.connect(blank_db) as conn:
        assert conn.execute("SELECT schema_map, schema_map_version FROM projects").fetchone() == ({"legacy": "public"}, 1)
        assert conn.execute("SELECT schema_map FROM migration_runs").fetchone() == (None,)
        conn.execute("INSERT INTO projects (id, name, source_dialect, target_dialect, status) "
                     "VALUES (gen_random_uuid(), 'raw insert', 'oracle', 'postgresql', 'created')")
        assert conn.execute("SELECT schema_map, schema_map_version FROM projects WHERE name = 'raw insert'"
                            ).fetchone() == ({"legacy": "public"}, 1)            # the server defaults
    projects = _columns(blank_db, "projects")
    assert projects["schema_map"][:2] == ("jsonb", "NO") and projects["schema_map_version"][:2] == ("integer", "NO")
    assert _columns(blank_db, "migration_runs")["schema_map"][:2] == ("jsonb", "YES")
    _alembic("downgrade", "0005")
    assert "schema_map" not in _columns(blank_db, "projects") and "schema_map" not in _columns(blank_db, "migration_runs")
    with psycopg.connect(blank_db) as conn:                                # the rows themselves survive
        assert conn.execute("SELECT count(*) FROM projects").fetchone() == (2,)
        assert conn.execute("SELECT count(*) FROM migration_runs").fetchone() == (1,)
    _alembic("upgrade", "head")
    assert "schema_map" in _columns(blank_db, "projects")


def test_the_migrated_schema_matches_the_models(blank_db):
    """head (as migrations build it) and the models (as tests build it) agree on the new columns."""
    from sqlalchemy import create_engine

    from app.database.models import Base

    _alembic("upgrade", "head")
    migrated = {t: _columns(blank_db, t) for t in ("projects", "migration_runs")}
    with psycopg.connect(_with_db(ADMIN_URL, "postgres"), autocommit=True) as server:
        other = f"pv_models_{uuid.uuid4().hex[:8]}"
        server.execute(f'CREATE DATABASE "{other}"')
        try:
            engine = create_engine(_with_db(ADMIN_URL, other).replace("postgresql://", "postgresql+psycopg://", 1))
            Base.metadata.create_all(engine)
            engine.dispose()
            modelled = {t: _columns(_with_db(ADMIN_URL, other), t) for t in ("projects", "migration_runs")}
        finally:
            server.execute(f'DROP DATABASE IF EXISTS "{other}"')
    for table in migrated:
        for column in ("schema_map", "schema_map_version"):
            if column in migrated[table] or column in modelled[table]:
                assert migrated[table][column][:2] == modelled[table][column][:2], (table, column)
