"""Expert fixes through the API and the worker's body (G10 part 2, product half).

The real thing first: the sample's org_chart view needs a person (CONNECT BY, Gemini off);
an expert submits the recursive-CTE view through the API, the worker's body replays the run
on a fresh target and checks the fix, and the ticket is verified. Then the refusals."""

from __future__ import annotations

import uuid

import pytest

from app.orchestration import fix_runs, migration_runs
from tests.test_migration_runs import ADMIN_URL, api, app_db, new_project  # noqa: F401 - fixtures
from tests.test_pipeline_engine import SAMPLE

ORG_CHART = "view:legacy.org_chart"
EXPERT_FIX = """CREATE OR REPLACE VIEW org_chart AS
WITH RECURSIVE tree AS (
  SELECT emp_id, full_name, manager_id, 1 AS depth,
         CAST(' > ' || full_name AS text) AS path, strpos(full_name, ' > ') > 0 AS has_sep
    FROM employees WHERE manager_id IS NULL
  UNION ALL
  SELECT e.emp_id, e.full_name, e.manager_id, t.depth + 1,
         t.path || ' > ' || e.full_name, strpos(e.full_name, ' > ') > 0
    FROM employees e JOIN tree t ON e.manager_id = t.emp_id
)
SELECT emp_id, full_name, manager_id, depth,
       pv_compat.connect_by_path_checked(path, bool_or(has_sep) OVER ()) AS reporting_line
  FROM tree;
"""


def _completed_run(api) -> str:
    project = new_project(api, SAMPLE)
    run_id = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    assert migration_runs.execute_run(run_id, admin_url=ADMIN_URL, pv_env="development") == "completed"
    return run_id


@pytest.fixture
def fix_queue(api, monkeypatch):
    from app.orchestration import tasks

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(tasks.verify_fix, "apply_async", lambda args, task_id: sent.append((args[0], task_id)))
    return sent


def test_an_expert_fix_for_org_chart_is_verified_end_to_end(api, fix_queue):
    run_id = _completed_run(api)
    url = f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes"
    submitted = api.post(url, json={"code": EXPERT_FIX})
    assert submitted.status_code == 202, submitted.text
    fix = submitted.json()
    assert fix["status"] == "queued" and fix["verdict"] is None and fix_queue == [(fix["id"], fix_queue[0][1])]

    assert fix_runs.execute_fix(fix["id"], admin_url=ADMIN_URL, pv_env="development") == "done"
    done = api.get(f"/api/v1/fixes/{fix['id']}").json()
    assert done["verdict"] == "verified", done["reason"]
    assert done["result"]["fix"]["final_validation"]["failed"] == 0
    assert [f["id"] for f in api.get(url).json()] == [fix["id"]]
    run = api.get(f"/api/v1/runs/{run_id}").json()
    assert next(t for t in run["result"]["tickets"] if t["object_id"] == ORG_CHART)["status"] == "open"   # run unchanged


def test_a_wrong_fix_is_checked_and_still_needs_intervention(api, fix_queue):
    run_id = _completed_run(api)
    wrong = EXPERT_FIX.replace("t.depth + 1", "t.depth + 2")
    fix = api.post(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes", json={"code": wrong}).json()
    assert fix_runs.execute_fix(fix["id"], admin_url=ADMIN_URL, pv_env="development") == "done"
    done = api.get(f"/api/v1/fixes/{fix['id']}").json()
    assert done["verdict"] == "still_needs_intervention" and "did not pass" in done["reason"]


def test_fixes_are_refused_for_what_cannot_be_checked(api, app_db, fix_queue):
    from tests.test_migration_runs import fake_engine

    run_id = api.post(f"/api/v1/projects/{new_project(api, {'a.sql': 'CREATE TABLE t (x NUMBER);'})}/runs").json()["run_id"]
    url = f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes"
    assert api.post(url, json={"code": EXPERT_FIX}).status_code == 409          # the run is still queued
    migration_runs.execute_run(run_id, fake_engine(), admin_url="postgresql://unused@localhost/x", pv_env="development")
    assert api.post(f"/api/v1/runs/{run_id}/tickets/procedure:legacy.nope/fixes",
                    json={"code": "x"}).status_code == 404                        # no such ticket
    assert api.post(url, json={"code": "   "}).status_code == 422
    assert api.post(url, json={"code": "x" * (fix_runs.MAX_FIX_CHARS + 1)}).status_code == 422
    assert api.post(f"/api/v1/runs/{uuid.uuid4()}/tickets/{ORG_CHART}/fixes", json={"code": "x"}).status_code == 404
    assert api.get(f"/api/v1/fixes/{uuid.uuid4()}").status_code == 404
    assert fix_queue == []


def test_the_submitted_code_is_cleared_once_checked_and_only_a_redacted_copy_is_shown(api, app_db, fix_queue):
    from tests.test_migration_runs import fake_engine

    run_id = api.post(f"/api/v1/projects/{new_project(api, {'a.sql': 'CREATE TABLE t (x NUMBER);'})}/runs").json()["run_id"]
    migration_runs.execute_run(run_id, fake_engine(), admin_url="postgresql://unused@localhost/x", pv_env="development")
    code = "-- v_password := 'PlantedPw-Fix-46'\n" + EXPERT_FIX
    fix = api.post(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes", json={"code": code}).json()
    assert "PlantedPw-Fix-46" not in fix["shown_code"]

    seen = {}

    def verify(sources, **kw):
        seen.update(kw)
        from app.orchestration.human_fix import FixRefused

        raise FixRefused("the sources are not the run's own")

    assert fix_runs.execute_fix(fix["id"], verify, admin_url="x", pv_env="development") == "failed"
    assert seen["fixed_code"] == code                                   # the worker got the real code
    session, _ = app_db
    from app.database.models import FixVerificationRecord

    with session() as db:
        row = db.get(FixVerificationRecord, uuid.UUID(fix["id"]))
        assert row.code is None and "PlantedPw" not in row.shown_code and "cannot be checked" in row.error


def test_a_redelivered_check_is_never_run_twice(api, app_db, fix_queue):
    from tests.test_migration_runs import fake_engine

    run_id = api.post(f"/api/v1/projects/{new_project(api, {'a.sql': 'CREATE TABLE t (x NUMBER);'})}/runs").json()["run_id"]
    migration_runs.execute_run(run_id, fake_engine(), admin_url="postgresql://unused@localhost/x", pv_env="development")
    fix = api.post(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes", json={"code": EXPERT_FIX}).json()
    session, _ = app_db
    from app.database.models import FixVerificationRecord

    with session() as db:
        db.get(FixVerificationRecord, uuid.UUID(fix["id"])).status = "running"
        db.commit()
    calls = []
    assert fix_runs.execute_fix(fix["id"], lambda *a, **k: calls.append(1), admin_url="x", pv_env="d") == "failed"
    assert calls == [] and "submit it again" in api.get(f"/api/v1/fixes/{fix['id']}").json()["error"]


def test_a_fix_that_cannot_be_queued_does_not_stay_queued(api, monkeypatch):
    from app.orchestration import tasks
    from tests.test_migration_runs import fake_engine

    run_id = api.post(f"/api/v1/projects/{new_project(api, {'a.sql': 'CREATE TABLE t (x NUMBER);'})}/runs").json()["run_id"]
    migration_runs.execute_run(run_id, fake_engine(), admin_url="postgresql://unused@localhost/x", pv_env="development")

    def down(*a, **k):
        raise ConnectionError("broker down")
    monkeypatch.setattr(tasks.verify_fix, "apply_async", down)
    assert api.post(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes", json={"code": EXPERT_FIX}).status_code == 503
    (fix,) = api.get(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes").json()
    assert fix["status"] == "failed" and "not reachable" in fix["error"]


# ------------------------------------------------------------------ a failed fix is never stored as verified

def _fix_on_fake_run(api) -> str:
    from tests.test_migration_runs import fake_engine

    run_id = api.post(f"/api/v1/projects/{new_project(api, {'a.sql': 'CREATE TABLE t (x NUMBER);'})}/runs").json()["run_id"]
    migration_runs.execute_run(run_id, fake_engine(), admin_url="postgresql://unused@localhost/x", pv_env="development")
    return api.post(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes", json={"code": EXPERT_FIX}).json()["id"]


def _repair(failed: int, *, no_tests: bool = False):
    """The sample's passing repair run of org_chart's neighbour, with ``failed`` of its tests failing."""
    import json
    from pathlib import Path

    from app.contracts import RepairRun

    fixture = json.loads((Path(__file__).with_name("fixtures") / "migration_run_sample.json").read_text("utf-8"))
    repair = RepairRun.model_validate(next(o["repair"] for o in fixture["objects"]
                                           if o.get("repair") and o["status"] == "passed"))
    if failed:
        tests = repair.final_validation.tests
        broken = [t.model_copy(update={"status": "failed"}) for t in tests[:failed]] + tests[failed:]
        validation = repair.final_validation.model_copy(update={"tests": broken, "passed": len(tests) - failed,
                                                                "failed": failed})
        repair = repair.model_copy(update={"final_validation": validation})
    if no_tests:   # a final run that passed, but ran zero tests (Patch 8 review, 8 Dec)
        validation = repair.final_validation.model_copy(update={"tests": [], "passed": 0, "failed": 0})
        repair = repair.model_copy(update={"final_validation": validation})
    return repair


@pytest.mark.parametrize("case", ["still_needs", "refused", "crash", "verified_without_fix",
                                  "verified_with_failing_tests", "impact_incomplete_with_failing_tests",
                                  "verified_with_no_tests", "impact_incomplete_with_no_tests"])
def test_a_fix_that_did_not_pass_is_never_stored_as_verified(api, fix_queue, case):
    from types import SimpleNamespace

    from app.contracts import TicketStatus
    from app.orchestration.human_fix import FixRefused

    fix_id = _fix_on_fake_run(api)

    def verify(sources, **kw):
        if case == "refused":
            raise FixRefused("the sources are not the run's own")
        if case == "crash":
            raise RuntimeError("deployer went away")
        status = {"still_needs": TicketStatus.STILL_NEEDS_INTERVENTION,
                  "impact_incomplete_with_failing_tests": TicketStatus.VERIFIED_IMPACT_INCOMPLETE,
                  "impact_incomplete_with_no_tests": TicketStatus.VERIFIED_IMPACT_INCOMPLETE}.get(
                      case, TicketStatus.VERIFIED)
        if case == "verified_without_fix":
            fix = None
        elif case.endswith("_no_tests"):
            fix = _repair(failed=0, no_tests=True)
        else:
            fix = _repair(failed=0 if case == "still_needs" else 1)
        return SimpleNamespace(status=status, reason="r", fix=fix, retested=[])

    final = fix_runs.execute_fix(fix_id, verify, admin_url="x", pv_env="development")
    got = api.get(f"/api/v1/fixes/{fix_id}").json()
    assert got["verdict"] not in ("verified", "verified_impact_incomplete"), got
    if case == "still_needs":
        assert final == "done" and got["verdict"] == "still_needs_intervention"
    else:
        assert final == "failed" and got["status"] == "failed" and got["verdict"] is None and got["error"]
    if case.endswith("_no_tests"):
        assert got["error"] == fix_runs.NO_TESTS
    elif case.startswith(("verified", "impact")):
        assert got["error"] == fix_runs.UNPROVEN


def test_a_verified_fix_with_its_passing_test_run_is_stored_as_verified(api, fix_queue):
    from types import SimpleNamespace

    from app.contracts import TicketStatus

    fix_id = _fix_on_fake_run(api)
    verify = lambda sources, **kw: SimpleNamespace(status=TicketStatus.VERIFIED, reason="ok",  # noqa: E731
                                                   fix=_repair(failed=0), retested=[])
    assert fix_runs.execute_fix(fix_id, verify, admin_url="x", pv_env="development") == "done"
    assert api.get(f"/api/v1/fixes/{fix_id}").json()["verdict"] == "verified"


def test_fix_passed_needs_at_least_one_test_and_all_of_them_passing():
    """Patch 8 review, 8 Dec: a final run of zero tests counted as a pass (status_for_repair gives
    passed_needs_review for it), so a fix could be stored as "verified, passed its 0 test(s)"."""
    assert fix_runs.fix_passed(_repair(failed=0)) is True
    assert fix_runs.fix_passed(_repair(failed=0, no_tests=True)) is False
    assert fix_runs.fix_passed(_repair(failed=1)) is False
    assert fix_runs.fix_passed(None) is False
