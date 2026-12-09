"""Logs and failure alerts (app/observability.py)."""

from __future__ import annotations

import json
import logging

from app import observability
from app.config import settings
from tests.test_migration_runs import api, app_db, fake_engine, new_project  # noqa: F401 - fixtures


def _record(message, *args, exc=None):
    record = logging.LogRecord("app.x", logging.ERROR, __file__, 1, message, args, exc)
    record.run_id = "r1"
    return record


def test_a_json_log_line_carries_the_fields_and_never_a_credential():
    try:
        raise ConnectionError("cannot reach postgresql://admin:S3cretPw@db:5432/target")
    except ConnectionError as exc:
        info = (type(exc), exc, exc.__traceback__)
    line = observability.SafeFormatter(as_json=True).format(_record("connect %s; v_password := %s",
                                                                    "postgresql://u:Pw2@h/d", "'Pw3'", exc=info))
    body = json.loads(line)
    assert body["level"] == "ERROR" and body["logger"] == "app.x" and body["run_id"] == "r1"
    assert "ConnectionError" in body["exception"]
    for secret in ("S3cretPw", "Pw2", "Pw3"):
        assert secret not in line


def test_text_lines_are_redacted_too():
    line = observability.SafeFormatter(as_json=False).format(_record("IDENTIFIED BY tiger99"))
    assert "tiger99" not in line and "IDENTIFIED BY <redacted>" in line


def test_an_alert_is_logged_and_posted_to_the_webhook_and_never_raises(monkeypatch, caplog):
    sent = []

    class Ok:
        is_success = True

    import httpx

    monkeypatch.setattr(httpx, "post", lambda url, json, timeout: sent.append((url, json, timeout)) or Ok())
    monkeypatch.setattr(settings, "ALERT_WEBHOOK_URL", "https://hooks.example.com/T/B/X")
    # Alembic's fileConfig (run in-process by the migration test) disables existing loggers.
    monkeypatch.setattr(logging.getLogger("pixelvyne.alerts"), "disabled", False)
    caplog.set_level(logging.WARNING, "pixelvyne.alerts")
    assert observability.alert("run failed", "it stopped (password = hunter2)", run="r1") is True
    (url, body, timeout), = sent
    assert url.endswith("/X") and timeout == 5 and "hunter2" not in body["text"] and "run=r1" in body["text"]
    assert "ALERT run failed" in caplog.text and "hunter2" not in caplog.text

    def down(*a, **k):
        raise httpx.ConnectError("no route")
    monkeypatch.setattr(httpx, "post", down)
    assert observability.alert("run failed", "again") is False      # logged, not raised


def test_a_failed_run_sends_an_alert_and_a_completed_one_does_not(api, monkeypatch):
    from app.orchestration import migration_runs

    alerts = []
    monkeypatch.setattr(observability, "alert", lambda kind, text, **f: alerts.append((kind, text, f)))
    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    ok = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    migration_runs.execute_run(ok, fake_engine(), admin_url="postgresql://unused@localhost/x", pv_env="development")
    assert alerts == []
    bad = api.post(f"/api/v1/projects/{project}/runs").json()["run_id"]
    migration_runs.execute_run(bad, fake_engine(raises=RuntimeError("boom")), admin_url="x", pv_env="development")
    (kind, text, fields), = alerts
    assert kind == "run failed" and "RuntimeError" in text and str(fields["run"]) == bad
