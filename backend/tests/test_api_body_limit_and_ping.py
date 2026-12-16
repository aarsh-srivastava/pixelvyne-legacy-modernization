"""Audit of 15 Dec: a cap on every request body, and the queue's test job in development only."""

from __future__ import annotations

import pytest

from app.config import settings
from app.security.body_limit import MAX_JSON_BODY, MB, limit_for


def test_the_limits():
    assert limit_for("POST", "/api/v1/projects/abc/files") == 2 * settings.MAX_UPLOAD_MB * MB + MB
    assert limit_for("POST", "/api/v1/projects") == MAX_JSON_BODY
    assert limit_for("GET", "/api/v1/projects/abc/files") == MAX_JSON_BODY
    assert limit_for("POST", "/api/v1/runs/r/tickets/view:legacy.v/fixes") == MAX_JSON_BODY


def test_a_fix_of_the_largest_allowed_size_fits_even_fully_escaped():
    import json

    from app.orchestration.fix_runs import MAX_FIX_CHARS

    assert len(json.dumps({"code": "é" * MAX_FIX_CHARS})) < MAX_JSON_BODY


psycopg = pytest.importorskip("psycopg")

from tests.test_migration_runs import api, app_db, new_project  # noqa: E402,F401 - fixtures


def test_a_body_over_the_limit_is_refused_by_its_length(api):
    before = len(api.get("/api/v1/projects").json())
    body = b'{"name": "' + b"x" * MAX_JSON_BODY + b'"}'
    response = api.post("/api/v1/projects", content=body, headers={"content-type": "application/json"})
    assert response.status_code == 413 and "larger than 4 MB" in response.json()["detail"]
    assert len(api.get("/api/v1/projects").json()) == before


def test_a_body_with_no_length_is_counted_as_it_arrives(api):
    def chunks():
        yield b'{"name": "'
        for _ in range(5):
            yield b"x" * MB
        yield b'"}'
    response = api.post("/api/v1/projects", content=chunks(), headers={"content-type": "application/json"})
    assert response.status_code == 413


def test_ordinary_requests_and_uploads_near_the_limit_are_unchanged(api, monkeypatch):
    from app.api import projects

    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    assert api.get(f"/api/v1/projects/{project}/files").status_code == 200
    monkeypatch.setattr(projects.settings, "MAX_UPLOAD_MB", 1)
    over = b"INSERT INTO t VALUES (1);\n" * 50_000                                  # 1.3 MB: the route's own answer
    response = api.post(f"/api/v1/projects/{project}/files", files=[("files", ("b.sql", over, "text/plain"))])
    assert response.status_code == 413 and "b.sql is larger than 1 MB" in response.json()["detail"]
    huge = b"x" * (3 * MB + 10)                                                     # past 2 x 1 MB + 1 MB
    response = api.post(f"/api/v1/projects/{project}/files", files=[("files", ("c.sql", huge, "text/plain"))])
    assert response.status_code == 413 and "The request is larger than 3 MB" in response.json()["detail"]


def test_a_refusal_still_carries_cors_headers(api):
    origin = settings.CORS_ORIGINS[0]
    response = api.post("/api/v1/projects", content=b"x" * (MAX_JSON_BODY + 1),
                        headers={"content-type": "application/json", "origin": origin})
    assert response.status_code == 413 and response.headers.get("access-control-allow-origin") == origin


# ------------------------------------------------------------------ the queue's test job

@pytest.fixture
def queued(monkeypatch):
    from app.orchestration import tasks

    sent = []
    monkeypatch.setattr(tasks.ping, "apply_async", lambda args, task_id: sent.append(task_id))
    from app.orchestration import router
    monkeypatch.setattr(router.ping, "apply_async", lambda args, task_id: sent.append(task_id))
    return sent


def test_the_test_job_runs_in_development(api, queued):
    assert api.post("/api/v1/jobs/ping?seconds=0").status_code == 202 and len(queued) == 1


@pytest.mark.parametrize("env", ["pilot", "production"])
def test_the_test_job_is_not_found_outside_development(api, queued, monkeypatch, env):
    monkeypatch.setattr(settings, "PV_ENV", env)
    monkeypatch.setattr(settings, "AUTH_ENABLED", False)        # past the login check, to reach the route
    assert api.post("/api/v1/jobs/ping?seconds=0").status_code == 404 and queued == []
