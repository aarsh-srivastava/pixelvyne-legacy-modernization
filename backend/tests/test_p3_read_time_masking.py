"""P3 (15 Dec): stored records are masked again when they are read, and reading never changes them.

Runs and jobs are covered in test_c1_sensitive_keys.py (#40). This covers the other paths that show
stored rows: expert-fix checks (detail and list) and the audit trail, and what a failed login records.
"""

from __future__ import annotations

import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

from app.config import settings  # noqa: E402
from app.contracts.readiness import REDACTED  # noqa: E402
from app.database.models import AuditEvent, FixVerificationRecord  # noqa: E402
from app.orchestration import migration_runs  # noqa: E402
from tests.test_auth import _login, _user  # noqa: E402
from tests.test_fix_api import EXPERT_FIX, ORG_CHART, fix_queue  # noqa: E402,F401 - fixture
from tests.test_migration_runs import api, app_db, fake_engine, new_project  # noqa: E402,F401

URL_SECRET = "postgresql://pv:StoredPw_5521@db/x"
SHAPED = "password=StoredPw_5521"


def _stored_fix(api, app_db) -> str:
    """A finished fix check written straight to the database, as an older version may have left it."""
    run_id = api.post(f"/api/v1/projects/{new_project(api, {'a.sql': '-- a'})}/runs").json()["run_id"]
    migration_runs.execute_run(run_id, fake_engine(), admin_url="postgresql://unused@localhost/x", pv_env="development")
    fix_id = api.post(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes", json={"code": EXPERT_FIX}).json()["id"]
    session, _ = app_db
    with session() as db:
        fix = db.get(FixVerificationRecord, uuid.UUID(fix_id))
        fix.status, fix.verdict = "done", "still_needs_intervention"
        fix.reason, fix.error = f"deploy failed: {URL_SECRET}", f"retry with {SHAPED}"
        fix.shown_code = f"-- {SHAPED}\nCREATE USER x IDENTIFIED BY StoredPw_5521;"
        fix.result = {"fix": {"compile_error": f"could not connect to {URL_SECRET}"}, "notes": [SHAPED]}
        db.commit()
    return fix_id, run_id


def test_fix_checks_are_masked_on_the_way_out(api, app_db, fix_queue):
    fix_id, run_id = _stored_fix(api, app_db)
    detail = api.get(f"/api/v1/fixes/{fix_id}")
    listed = api.get(f"/api/v1/runs/{run_id}/tickets/{ORG_CHART}/fixes")
    for response in (detail, listed):
        assert response.status_code == 200
        assert "StoredPw_5521" not in response.text, response.text
    got = detail.json()
    assert got["reason"] == f"deploy failed: {REDACTED}" and got["error"] == f"retry with password={REDACTED}"
    assert got["result"]["notes"] == [f"password={REDACTED}"] and got["verdict"] == "still_needs_intervention"
    assert "IDENTIFIED BY" in got["shown_code"]                                      # the code is still readable


def test_reading_a_fix_check_never_changes_it(api, app_db, fix_queue):
    fix_id, _ = _stored_fix(api, app_db)
    api.get(f"/api/v1/fixes/{fix_id}")
    session, _ = app_db
    with session() as db:
        assert db.get(FixVerificationRecord, uuid.UUID(fix_id)).error == f"retry with {SHAPED}"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)


def test_a_password_typed_as_the_email_is_never_recorded(api, app_db, on):
    admin = _user(app_db, "admin")
    assert _login(api, "Hunter2-is-my-password!", "x" * 12).status_code == 401
    assert _login(api, "Nobody@Example.com ", "y" * 12).status_code == 401
    _login(api, admin)
    events = api.get("/api/v1/audit").json()
    assert "Hunter2-is-my-password!".lower() not in str(events).lower()
    failed = [e for e in events if e["action"] == "login_failed"]
    assert {"actor": "(not an email address)", "detail": {"email": "(not an email address)"}} in \
        [{"actor": e["actor"], "detail": e["detail"]} for e in failed]
    assert any(e["actor"] == "nobody@example.com" for e in failed)                    # a real attempt still shows
    session, _ = app_db
    with session() as db:
        assert not db.query(AuditEvent).filter(AuditEvent.actor.ilike("%hunter2%")).count()


def test_older_audit_rows_are_masked_and_cleaned_on_the_way_out(api, app_db, on):
    session, _ = app_db
    with session() as db:
        db.add_all([AuditEvent(actor="s3cretPassw0rd", action="login_failed", detail={"email": "s3cretPassw0rd"}),
                    AuditEvent(actor="ops@example.com", action="note", target_id=URL_SECRET,
                               detail={"text": SHAPED, "nested": [{"url": URL_SECRET}]})])
        db.commit()
    admin = _user(app_db, "admin")
    _login(api, admin)
    text = api.get("/api/v1/audit").text
    assert "s3cretPassw0rd" not in text and "StoredPw_5521" not in text
    with session() as db:                                                             # the rows are unchanged
        assert db.query(AuditEvent).filter(AuditEvent.actor == "s3cretPassw0rd").count() == 1


@pytest.mark.parametrize("typed, recorded", [
    ("Nobody@Example.com ", "nobody@example.com"), ("a.b+c@sub.example.co.in", "a.b+c@sub.example.co.in"),
    ("Hunter@2024", "(not an email address)"), ("p@ss", "(not an email address)"),
    ("Pass@word.1", "(not an email address)"), ("correct horse battery", "(not an email address)"),
])
def test_only_text_that_reads_as_an_email_address_is_recorded(typed, recorded):
    from app.api.auth import _recorded_email

    assert _recorded_email(typed) == recorded
