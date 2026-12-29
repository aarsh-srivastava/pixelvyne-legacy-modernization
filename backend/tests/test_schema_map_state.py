"""A run or a fix check needs an established schema map (design v3 of migration 0007, section 9: R1-R7, F1-F4,
A1-A5, N1). Each test's name starts with its id in the design."""

from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
import uuid
from types import SimpleNamespace

import pytest

psycopg = pytest.importorskip("psycopg")

from app.config import settings  # noqa: E402
from app.contracts import TicketStatus  # noqa: E402
from app.database.models import AuditEvent, FixVerificationRecord, Job, MigrationRunRecord, Project  # noqa: E402
from app.orchestration import fix_runs, leases, migration_runs  # noqa: E402
from app.schema import map_state  # noqa: E402
from app.schema.active import NoSchemaMapInUse, active_schema_map  # noqa: E402
from tests.test_auth import _login, _user  # noqa: E402
from tests.test_fix_api import ORG_CHART, _repair, fix_queue  # noqa: E402,F401
from tests.test_migration_0007 import BACKEND  # noqa: E402
from tests.test_migration_runs import api, app_db, fake_engine, new_project, run_queued  # noqa: E402,F401

FILES = {"a.sql": "CREATE TABLE t (x NUMBER);"}
LEGACY = {"legacy": "public"}
HR = {"hr": "hr_target", "legacy": "public"}
BLOCKS = {"missing": ((None, None), map_state.MISSING_REASON),
          "unverified": ((LEGACY, "unverified"), map_state.UNVERIFIED_REASON)}


def set_project(app_db, project: str, schema_map, state, version: int | None = None) -> None:
    with app_db[0]() as db:
        row = db.get(Project, uuid.UUID(project))
        row.schema_map, row.schema_map_state = schema_map, state
        row.schema_map_version = version or row.schema_map_version
        db.commit()


def set_run(app_db, run_id: str, schema_map) -> None:
    """As a run made before 0007: no mark that its map was established."""
    with app_db[0]() as db:
        row = db.get(MigrationRunRecord, uuid.UUID(run_id))
        row.schema_map, row.schema_map_established = schema_map, None
        db.commit()


def run_row(app_db, run_id: str) -> MigrationRunRecord:
    with app_db[0]() as db:
        return db.get(MigrationRunRecord, uuid.UUID(run_id))


def fix_row(app_db, fix_id: str) -> FixVerificationRecord:
    with app_db[0]() as db:
        return db.get(FixVerificationRecord, uuid.UUID(fix_id))


def put(api, project: str, schema_map: dict) -> dict:
    url = f"/api/v1/projects/{project}/schema-map"
    got = api.put(url, json={"schema_map": schema_map, "version": api.get(url).json()["version"]})
    assert got.status_code == 200, got.text
    return got.json()


def start(api, project: str):
    return api.post(f"/api/v1/projects/{project}/runs")


def queued(api) -> tuple[str, str]:
    project = new_project(api, FILES)
    return project, start(api, project).json()["run_id"]


def never(*args, **kw):
    raise AssertionError("the engine or the check must not be called")


# ------------------------------------------------------------------ runs

@pytest.mark.parametrize("state", BLOCKS)
@pytest.mark.parametrize("files", [FILES, None])
def test_R1_a_blocked_project_starts_no_run(api, app_db, state, files):
    project = new_project(api, files)
    values, reason = BLOCKS[state]
    set_project(app_db, project, *values)
    refused = start(api, project)
    assert (refused.status_code, refused.json()["detail"]) == (409, reason)
    with app_db[0]() as db:
        for model in (MigrationRunRecord, Job):
            assert db.query(model).filter(model.project_id == uuid.UUID(project)).count() == 0


@pytest.mark.parametrize("state", BLOCKS)
def test_R2_R3_a_queued_run_of_a_blocked_project_fails_before_the_lease_and_stays_failed(api, app_db, state, monkeypatch):
    from app.database import revision
    from app.orchestration import tasks

    project, run_id = queued(api)
    values, reason = BLOCKS[state]
    set_project(app_db, project, *values)
    assert run_queued(api, run_id, never) == "failed"
    first = run_row(app_db, run_id)
    assert first.error == reason and first.lease is None and first.started_at is None and first.result is None
    assert api.get(f"/api/v1/jobs/{first.job_id}").json()["status"] == "failed"

    # R3: delivered again; and by the real task, after #54's retry for a database at another revision.
    set_project(app_db, project, LEGACY, "established")
    assert run_queued(api, run_id, never) == "failed"
    monkeypatch.setattr("app.orchestration.live_engine.run_configured_engine", never)
    looks = iter([revision.Revision("behind", "x"), *[revision.Revision("current", "ok")] * 3])
    monkeypatch.setattr(revision, "check", lambda engine: next(looks))
    assert tasks.migrate.apply(args=[run_id]).get() == "failed"
    again = run_row(app_db, run_id)
    assert (again.error, again.finished_at, again.lease) == (first.error, first.finished_at, None)


@pytest.mark.parametrize("state", BLOCKS)
def test_R3_a_retry_after_a_revision_mismatch_meets_the_same_check(api, app_db, state, monkeypatch):
    """The first delivery is put back by #54's check; the project is blocked before the retry."""
    from app.database import revision
    from app.orchestration import tasks

    project, run_id = queued(api)

    def check(engine):
        if not seen:
            seen.append(1)
            set_project(app_db, project, *BLOCKS[state][0])
            return revision.Revision("behind", "x")
        return revision.Revision("current", "ok")

    seen: list[int] = []
    monkeypatch.setattr(revision, "check", check)
    monkeypatch.setattr("app.orchestration.live_engine.run_configured_engine", never)
    tasks.migrate.apply(args=[run_id])
    row = run_row(app_db, run_id)
    assert (row.status, row.error, row.lease) == ("failed", BLOCKS[state][1], None)


def test_R4_an_old_queued_run_with_an_equal_snapshot_runs(api, app_db):
    project, run_id = queued(api)
    set_run(app_db, run_id, {'"LEGACY"': "public", "HR": "hr_target"})
    set_project(app_db, project, HR, "established", version=7)
    seen = []
    engine = fake_engine()
    assert run_queued(api, run_id, lambda s, **kw: (seen.append(active_schema_map()), engine(s, **kw))[1]) == "completed"
    assert seen == [HR]


@pytest.mark.parametrize("snapshot, text", [
    (HR, map_state.RUN_DIFFERS), (None, map_state.RUN_WITHOUT_MAP),
    ({"hr": "hr_target"}, "The run's schema map cannot be used: The upload schema legacy must be in the map"),
    ({"legacy": "public", "hr": "pg_catalog"}, "The run's schema map cannot be used: ")])
def test_R5_an_old_queued_run_with_another_map_fails_with_the_reason(api, app_db, snapshot, text):
    _, run_id = queued(api)
    set_run(app_db, run_id, snapshot)
    assert run_queued(api, run_id, never) == "failed"
    row = run_row(app_db, run_id)
    assert row.error.startswith(text) and row.lease is None


@pytest.mark.parametrize("change, reason", [
    ((None, None), map_state.MISSING_REASON), ((LEGACY, "unverified"), map_state.UNVERIFIED_REASON),
    ((HR, "established"), map_state.RUN_DIFFERS)])
def test_R6_a_change_between_the_check_and_the_claim_is_caught(api, app_db, monkeypatch, change, reason):
    project, run_id = queued(api)
    claim = leases.claim

    def slow_claim(db, row):
        set_project(app_db, project, *change)
        return claim(db, row)

    monkeypatch.setattr(leases, "claim", slow_claim)
    assert run_queued(api, run_id, never) == "failed"
    row = run_row(app_db, run_id)
    assert row.error == reason and row.lease is not None                  # it had been claimed


def test_R7_a_map_changed_after_queueing_fails_the_run(api, app_db):
    project, run_id = queued(api)
    assert run_row(app_db, run_id).schema_map_established is True
    put(api, project, HR)
    assert run_queued(api, run_id, never) == "failed"
    assert run_row(app_db, run_id).error == map_state.RUN_DIFFERS
    second = start(api, project).json()["run_id"]
    assert run_queued(api, second, fake_engine()) == "completed"


# ------------------------------------------------------------------ fix checks

def completed(api) -> tuple[str, str]:
    project, run_id = queued(api)
    assert run_queued(api, run_id, fake_engine()) == "completed"
    return project, run_id


def submit(api, run_id: str):
    return api.post(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes", json={"code": "CREATE VIEW x AS SELECT 1"})


def check_fix(fix_id: str, verify) -> str:
    return fix_runs.execute_fix(fix_id, verify, admin_url="x", pv_env="development")


def verified(seen: list):
    def verify(sources, **kw):
        seen.append(active_schema_map())
        return SimpleNamespace(status=TicketStatus.VERIFIED, reason="ok", fix=_repair(failed=0), retested=[])
    return verify


def refused_everywhere(api, app_db, run_id: str, queued_fix: str, reason: str) -> None:
    """409 at submit with nothing queued, and the queued fix fails in the worker before the lease."""
    def count() -> int:
        with app_db[0]() as db:
            return db.query(FixVerificationRecord).filter_by(run_id=uuid.UUID(run_id)).count()

    before = count()
    got = submit(api, run_id)
    assert got.status_code == 409 and got.json()["detail"].startswith(reason)
    assert count() == before
    assert check_fix(queued_fix, never) == "failed"
    row = fix_row(app_db, queued_fix)
    assert row.error.startswith(reason) and row.lease is None and row.started_at is None and row.verdict is None
    assert check_fix(queued_fix, never) == "failed"                        # delivered again


def test_F1_a_fix_on_an_old_run_with_an_equal_snapshot_is_checked_under_it(api, app_db, fix_queue):
    project, run_id = completed(api)
    set_run(app_db, run_id, {"LEGACY": "public", "hr": "hr_target"})
    set_project(app_db, project, HR, "established")
    fix = submit(api, run_id)
    assert fix.status_code == 202, fix.text
    seen: list = []
    assert check_fix(fix.json()["id"], verified(seen)) == "done" and seen == [HR]


@pytest.mark.parametrize("snapshot, project_values, reason", [
    (HR, (LEGACY, "established"), map_state.FIX_DIFFERS),
    ({"hr": "x"}, (LEGACY, "established"), "The run's schema map cannot be used: "),
    (LEGACY, *BLOCKS["unverified"]), (LEGACY, *BLOCKS["missing"])])
def test_F2_any_other_old_run_is_refused_at_submit_and_in_the_worker(api, app_db, fix_queue, snapshot, project_values, reason):
    project, run_id = completed(api)
    fix = submit(api, run_id).json()["id"]
    set_run(app_db, run_id, snapshot)
    set_project(app_db, project, *project_values)
    refused_everywhere(api, app_db, run_id, fix, reason)


def test_F3_a_run_with_no_snapshot_is_never_fix_checked(api, app_db, fix_queue):
    """Its objects are all in legacy, and the project has exactly {legacy: public}, established (C6)."""
    _, run_id = completed(api)
    fix = submit(api, run_id).json()["id"]
    set_run(app_db, run_id, None)
    refused_everywhere(api, app_db, run_id, fix, map_state.FIX_WITHOUT_MAP)


def test_F4_a_run_made_after_0007_follows_the_same_rule(api, app_db, fix_queue):
    project, run_id = completed(api)
    fix = submit(api, run_id).json()["id"]
    put(api, project, HR)
    refused_everywhere(api, app_db, run_id, fix, map_state.FIX_DIFFERS)
    assert put(api, project, {"LEGACY": "public"})["version"] == 3          # the same contents again
    fix = submit(api, run_id)
    assert fix.status_code == 202
    seen: list = []
    assert check_fix(fix.json()["id"], verified(seen)) == "done" and seen == [LEGACY]


def test_F4_a_change_between_the_check_and_the_claim_is_caught(api, app_db, fix_queue, monkeypatch):
    project, run_id = completed(api)
    fix = submit(api, run_id).json()["id"]
    claim = leases.claim
    monkeypatch.setattr(leases, "claim", lambda db, row: (set_project(app_db, project, HR, "established"), claim(db, row))[1])
    assert check_fix(fix, never) == "failed" and fix_row(app_db, fix).error == map_state.FIX_DIFFERS


# ------------------------------------------------------------------ the API

def events(app_db, project: str, action: str) -> list[AuditEvent]:
    with app_db[0]() as db:
        return db.query(AuditEvent).filter_by(action=action, target_id=project).order_by(AuditEvent.at).all()


def test_A1_reading_never_changes_a_state(api, app_db):
    project = new_project(api, FILES)
    set_project(app_db, project, *BLOCKS["unverified"][0])
    for _ in range(5):
        shown = api.get(f"/api/v1/projects/{project}/schema-map").json()
        assert shown == {"schema_map": LEGACY, "version": 1, "state": "unverified", "upload_schema": "legacy",
                         "blocked_reason": map_state.UNVERIFIED_REASON}
        listed = next(p for p in api.get("/api/v1/projects").json() if p["id"] == project)
        assert listed == api.get(f"/api/v1/projects/{project}").json()
        assert (listed["schema_map_state"], listed["schema_map_blocked_reason"]) == ("unverified", map_state.UNVERIFIED_REASON)


def test_A2_a_confirmation_that_is_not_allowed_changes_nothing(api, app_db, monkeypatch):
    project = new_project(api, FILES)
    url = f"/api/v1/projects/{project}/schema-map/confirm"
    good = {"version": 1, "reason": "checked with the owner"}
    set_project(app_db, project, *BLOCKS["unverified"][0])
    for reason in (None, "", "   ", "x" * 501, "a\x00b"):
        assert api.post(url, json={"version": 1, "reason": reason}).status_code == 422, reason
    assert api.post(url, json={"version": 1}).status_code == 422
    stale = api.post(url, json={**good, "version": 2})
    assert stale.status_code == 409 and "it is now version 1" in stale.json()["detail"]

    set_project(app_db, project, {"legacy": "public", "hr": "pg_catalog", "a b": "x"}, "unverified")
    invalid = api.post(url, json=good)
    assert invalid.status_code == 422 and len(invalid.json()["detail"]["problems"]) == 2
    set_project(app_db, project, None, None)
    assert api.post(url, json=good).status_code == 409
    assert api.post(f"/api/v1/projects/{uuid.uuid4()}/schema-map/confirm", json=good).status_code == 404

    set_project(app_db, project, *BLOCKS["unverified"][0])
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    _login(api, _user(app_db, "viewer"))
    assert api.post(url, json=good).status_code == 403
    monkeypatch.setattr(settings, "AUTH_ENABLED", False)
    shown = api.get(f"/api/v1/projects/{project}/schema-map").json()
    assert (shown["state"], shown["version"]) == ("unverified", 1) and events(app_db, project, "schema_map_confirmed") == []


def test_A3_a_confirmed_map_is_established_recorded_and_lets_a_run_start(api, app_db, monkeypatch):
    project = new_project(api, FILES)
    set_project(app_db, project, *BLOCKS["unverified"][0])
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    engineer = _user(app_db, "engineer")
    _login(api, engineer)
    got = api.post(f"/api/v1/projects/{project}/schema-map/confirm", json={"version": 1, "reason": "  checked  "})
    assert got.status_code == 200, got.text
    assert (got.json()["state"], got.json()["version"], got.json()["blocked_reason"]) == ("established", 2, None)
    event, = events(app_db, project, "schema_map_confirmed")
    assert event.detail == {"before": LEGACY, "after": LEGACY, "previous_state": "unverified", "state": "established",
                            "version": 2, "reason": "checked"}
    assert event.actor == engineer and event.user_id is not None and event.at is not None and event.target_type == "project"
    assert start(api, project).status_code == 202


def test_A3_a_change_and_its_event_are_stored_together_or_not_at_all(api, app_db, monkeypatch):
    project = new_project(api, FILES)
    set_project(app_db, project, *BLOCKS["unverified"][0])

    def broken(*args, **kw):
        raise RuntimeError("no event")

    monkeypatch.setattr("app.api.projects.audit_event", broken)
    url = f"/api/v1/projects/{project}/schema-map"
    with pytest.raises(RuntimeError):
        api.post(url + "/confirm", json={"version": 1, "reason": "x"})
    with pytest.raises(RuntimeError):
        api.put(url, json={"version": 1, "schema_map": HR})
    with pytest.raises(RuntimeError):
        api.post("/api/v1/projects", json={"name": "never stored"})
    shown = api.get(url).json()
    assert (shown["schema_map"], shown["state"], shown["version"]) == (LEGACY, "unverified", 1)
    assert "never stored" not in [p["name"] for p in api.get("/api/v1/projects").json()]


def test_A4_setting_a_missing_map_establishes_it(api, app_db):
    project = new_project(api, FILES)
    set_project(app_db, project, None, None)
    shown = api.get(f"/api/v1/projects/{project}/schema-map").json()
    assert (shown["schema_map"], shown["state"], shown["blocked_reason"]) == (None, "missing", map_state.MISSING_REASON)
    assert put(api, project, HR)["state"] == "established"
    event, = events(app_db, project, "schema_map_changed")
    assert event.detail == {"before": None, "after": HR, "previous_state": "missing", "state": "established",
                            "version": 2, "reason": None}
    assert start(api, project).status_code == 202


@pytest.mark.parametrize("user, expected", [("legacy", (LEGACY, "established")), ("", (None, "missing")),
                                            ("  ", (None, "missing")), ("not a name", (None, "missing"))])
def test_A5_a_new_project_gets_its_map_from_oracle_user_or_none(api, app_db, monkeypatch, user, expected):
    monkeypatch.setattr(settings, "ORACLE_USER", user)
    created = api.post("/api/v1/projects", json={"name": "new"}).json()
    shown = api.get(f"/api/v1/projects/{created['id']}/schema-map").json()
    assert (shown["schema_map"], shown["state"]) == expected and created["schema_map_state"] == expected[1]
    event, = events(app_db, created["id"], "project_created")
    assert (event.detail["schema_map"], event.detail["state"], event.detail["version"]) == (*expected, 1)
    assert event.detail["source"] and event.detail["name"] == "new"


WITH_57 = importlib.util.find_spec("app.upload_schema") is not None


@pytest.mark.parametrize("user, schema", [
    ("PAYROLL", "payroll"),
    (None, "legacy"),                                       # unset, in development: the built-in default
    ("not-used", "legacy" if WITH_57 else None),            # #57's placeholder; without #57 nothing starts
    ("not used", None)])
def test_A5_in_a_fresh_process_the_map_follows_the_check_at_start_up(user, schema):
    env = {k: v for k, v in os.environ.items() if k not in ("ORACLE_USER", "PV_ENGINE")} | {"PV_ENV": "development"}
    if user is not None:
        env["ORACLE_USER"] = user
    code = "import app.main; from app.schema.map_state import new_project_map as n; print(n()[:2])"
    done = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    if schema is None:
        assert done.returncode != 0 and "ValueError" in done.stderr
    else:
        assert done.stdout.strip().endswith(str(({schema: "public"}, "established"))), done.stderr


# ------------------------------------------------------------------ no default anywhere

@pytest.mark.no_schema_map
def test_N1_nothing_returns_a_default_map():
    from app.migration.sql_translator import translate_sql
    from app.schema.ddl import plan_schema

    with pytest.raises(NoSchemaMapInUse):
        active_schema_map()
    with pytest.raises(NoSchemaMapInUse):
        plan_schema(["CREATE TABLE t (x NUMBER);"], expected_tables=["table:legacy.t"], expected_sequences=[])
    with pytest.raises(NoSchemaMapInUse):
        translate_sql("SELECT legacy.s.NEXTVAL FROM dual")
    for project in (None, SimpleNamespace(schema_map=None, schema_map_state=None),
                    SimpleNamespace(schema_map=LEGACY, schema_map_state="unverified"),
                    SimpleNamespace(schema_map=LEGACY, schema_map_state=None)):
        with pytest.raises(map_state.SchemaMapBlocked):
            migration_runs.frozen_schema_map(project)
        for for_fix in (False, True):
            got, reason = map_state.map_for_run(SimpleNamespace(schema_map=LEGACY), project, for_fix=for_fix)
            assert got == {} and reason in (map_state.MISSING_REASON, map_state.UNVERIFIED_REASON)
    established = SimpleNamespace(schema_map=LEGACY, schema_map_state="established")
    assert map_state.map_for_run(SimpleNamespace(schema_map=None), established)[0] == {}


@pytest.mark.no_schema_map
def test_N1_a_real_run_and_every_page_need_no_map_but_the_runs_own(api):
    """The pipeline, the report and every read of the API, with no map set outside the run."""
    from tests.test_migration_runs import ADMIN_URL
    from tests.test_pipeline_engine import SAMPLE

    project = new_project(api, SAMPLE)
    run_id = start(api, project).json()["run_id"]
    assert migration_runs.execute_run(run_id, admin_url=ADMIN_URL, pv_env="development") == "completed"
    for path in (f"/projects/{project}", f"/projects/{project}/runs", f"/runs/{run_id}", f"/runs/{run_id}/report",
                 f"/runs/{run_id}/report?format=json", f"/runs/{run_id}/tickets/{ORG_CHART}/fixes"):
        assert api.get("/api/v1" + path).status_code == 200, path


def test_N1_the_default_map_is_used_only_where_it_is_chosen():
    users = set()
    for path in (BACKEND / "app").rglob("*.py"):
        names = {n.id for n in ast.walk(ast.parse(path.read_text("utf-8"))) if isinstance(n, ast.Name)}
        if "default_schema_map" in names:
            users.add(path.relative_to(BACKEND).as_posix())
    assert users == {"app/schema/cli.py"}


@pytest.mark.parametrize("script", ["build_run_fixture", "run_edge_cases", "run_repair", "run_validation", "migrate",
                                    "record_generic"])
def test_N1_every_command_line_tool_says_which_map_it_uses(script):
    tree = ast.parse((BACKEND.parent / "scripts" / f"{script}.py").read_text("utf-8"))
    blocks = [ast.unparse(item.context_expr) for n in ast.walk(tree) if isinstance(n, ast.With) for item in n.items]
    assert any(b.startswith("schema_map_in_use(") for b in blocks), script
