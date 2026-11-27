"""Logins, roles and the audit trail (app/security/auth.py, app/api/auth.py)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings, settings
from app.database.models import AuditEvent, User, UserSession
from app.security import auth
from tests.test_migration_runs import api, app_db, new_project  # noqa: F401 - fixtures

PASSWORD = "correct horse battery"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)


def _user(app_db, role: str, email: str | None = None, active: bool = True) -> str:
    session, _ = app_db
    email = email or f"{role}-{uuid.uuid4().hex[:6]}@example.com"
    with session() as db:
        db.add(User(email=email, name=role.title(), role=role, password_hash=auth.hash_password(PASSWORD),
                    active=active, failed_logins=0))
        db.commit()
    return email


def _login(api, email, password=PASSWORD):
    api.cookies.clear()
    return api.post("/api/v1/auth/login", json={"email": email, "password": password})


# --- passwords -----------------------------------------------------------------------------------

def test_passwords_are_salted_scrypt_and_checked_in_constant_time():
    a, b = auth.hash_password(PASSWORD), auth.hash_password(PASSWORD)
    assert a != b and a.startswith("scrypt$16384$8$1$") and PASSWORD not in a
    assert auth.verify_password(PASSWORD, a) and not auth.verify_password(PASSWORD + "!", a)
    assert not auth.verify_password(PASSWORD, "md5$whatever") and not auth.verify_password(PASSWORD, "garbage")
    with pytest.raises(ValueError, match="12 characters"):
        auth.check_password_rules("short")


def test_logins_can_be_off_only_on_a_development_machine(monkeypatch):
    for name in ("APP_DATABASE_URL", "TARGET_DATABASE_URL", "ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD", "REDIS_URL"):
        monkeypatch.setenv(name, "x")
    assert Settings(PV_ENV="production").auth_enabled is True
    assert Settings(PV_ENV="development").auth_enabled is False
    assert Settings(PV_ENV="development", AUTH_ENABLED=True).auth_enabled is True
    with pytest.raises(ValueError, match="AUTH_ENABLED=false is allowed only"):
        Settings(PV_ENV="pilot", AUTH_ENABLED=False)


# --- sessions ------------------------------------------------------------------------------------

def test_every_route_but_health_and_login_needs_a_session(api, on):
    api.cookies.clear()
    assert api.get("/api/v1/health").status_code == 200
    for method, path in [("get", "/api/v1/projects"), ("post", "/api/v1/projects"), ("get", f"/api/v1/runs/{uuid.uuid4()}"),
                         ("get", "/api/v1/auth/me"), ("get", "/api/v1/users"), ("get", "/api/v1/audit")]:
        assert getattr(api, method)(path).status_code == 401, path


def test_sign_in_sets_an_http_only_strict_cookie_and_only_its_hash_is_stored(api, app_db, on):
    email = _user(app_db, "engineer")
    response = _login(api, email)
    assert response.status_code == 200 and response.json() == {"email": email, "name": "Engineer", "role": "engineer",
                                                               "auth_enabled": True}
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api" in cookie
    token = api.cookies.get(auth.COOKIE)
    session, _ = app_db
    with session() as db:
        stored = db.query(UserSession).one()
        assert stored.token_sha256 != token and len(stored.token_sha256) == 64
    assert api.get("/api/v1/auth/me").json()["email"] == email
    api.cookies.clear()
    assert api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_a_wrong_password_and_an_unknown_email_get_the_same_answer_and_five_lock_the_account(api, app_db, on):
    email = _user(app_db, "viewer")
    unknown = _login(api, "nobody@example.com")
    wrong = _login(api, email, "not the password")
    assert unknown.status_code == wrong.status_code == 401 and unknown.json() == wrong.json()
    for _ in range(auth.MAX_FAILED - 1):
        _login(api, email, "not the password")
    assert _login(api, email).status_code == 401          # locked: even the right password
    session, _ = app_db
    with session() as db:
        user = db.query(User).filter_by(email=email).one()
        assert user.locked_until > datetime.now(timezone.utc)
        user.locked_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert _login(api, email).status_code == 200


def test_logout_revokes_the_session_and_an_expired_one_is_refused(api, app_db, on):
    email = _user(app_db, "viewer")
    _login(api, email)
    token = api.cookies.get(auth.COOKIE)
    assert api.post("/api/v1/auth/logout").status_code == 204
    assert api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    _login(api, email)
    session, _ = app_db
    with session() as db:
        for s in db.query(UserSession).filter_by(revoked=False):
            s.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert api.get("/api/v1/auth/me").status_code == 401


# --- roles ---------------------------------------------------------------------------------------

def test_a_viewer_reads_an_engineer_changes_and_only_an_admin_manages_users(api, app_db, on):
    viewer, engineer, admin = _user(app_db, "viewer"), _user(app_db, "engineer"), _user(app_db, "admin")
    _login(api, viewer)
    assert api.get("/api/v1/projects").status_code == 200
    assert api.post("/api/v1/projects", json={"name": "x"}).status_code == 403
    _login(api, engineer)
    assert api.post("/api/v1/projects", json={"name": "x"}).status_code == 201
    assert api.get("/api/v1/users").status_code == 403
    _login(api, admin)
    created = api.post("/api/v1/users", json={"email": "New@Example.com", "name": "New", "role": "engineer",
                                              "password": PASSWORD})
    assert created.status_code == 201 and created.json()["email"] == "new@example.com"
    assert api.post("/api/v1/users", json={"email": "new@example.com", "name": "N", "password": PASSWORD}).status_code == 409
    assert api.post("/api/v1/users", json={"email": "b@example.com", "name": "B", "password": "short"}).status_code == 422
    assert "password" not in created.text and "hash" not in created.text


def test_a_deactivated_user_is_signed_out_everywhere_and_an_admin_cannot_lock_themself_out(api, app_db, on):
    engineer, admin = _user(app_db, "engineer"), _user(app_db, "admin")
    _login(api, engineer)
    token = api.cookies.get(auth.COOKIE)
    _login(api, admin)
    users = {u["email"]: u["id"] for u in api.get("/api/v1/users").json()}
    assert api.patch(f"/api/v1/users/{users[engineer]}", json={"active": False}).status_code == 200
    assert api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert api.patch(f"/api/v1/users/{users[admin]}", json={"role": "viewer"}).status_code == 409


# --- audit ---------------------------------------------------------------------------------------

def test_every_change_is_recorded_against_the_user_who_made_it(api, app_db, on):
    engineer, admin = _user(app_db, "engineer"), _user(app_db, "admin")
    _login(api, "nobody@example.com", "x" * 12)
    _login(api, engineer)
    project = new_project(api, {"a.sql": "CREATE TABLE t (x NUMBER);"})
    started = api.post(f"/api/v1/projects/{project}/runs")
    assert started.status_code == 202
    _login(api, admin)
    events = api.get("/api/v1/audit").json()
    mine = {e["action"]: e for e in events if e["actor"] == engineer}     # the database is shared by the module
    assert any(e["action"] == "login_failed" and e["actor"] == "nobody@example.com" for e in events)
    assert {"login", "project_created", "files_uploaded", "run_started"} <= set(mine)
    assert mine["run_started"]["target_id"] == started.json()["run_id"] and mine["login"]["ip"]
    text = str(events)
    assert PASSWORD not in text and "x" * 12 not in text and "CREATE TABLE" not in text


def test_with_logins_off_everything_is_the_local_developer(api):
    assert settings.auth_enabled is False
    api.cookies.clear()
    assert api.get("/api/v1/auth/me").json() == {"email": "local-developer", "name": "Local developer", "role": "admin",
                                                 "auth_enabled": False}
    assert api.post("/api/v1/projects", json={"name": "x"}).status_code == 201


def test_the_first_admin_is_created_from_the_command_line(app_db, monkeypatch, capsys):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("create_user", Path(__file__).resolve().parents[2] / "scripts" / "create_user.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    session, _ = app_db
    monkeypatch.setattr(script, "SessionLocal", session)
    answers = iter([PASSWORD, PASSWORD])
    assert script.main(["First@Example.com", "--role", "admin"], ask=lambda _p: next(answers)) == 0
    assert script.main(["first@example.com"], ask=lambda _p: PASSWORD) == 1          # exists, no --reset
    assert script.main(["x@example.com"], ask=lambda _p: "short") == 2
    out = capsys.readouterr().out
    assert PASSWORD not in out and "first@example.com created with role admin" in out
    with session() as db:
        user = db.query(User).filter_by(email="first@example.com").one()
        assert user.role == "admin" and auth.verify_password(PASSWORD, user.password_hash)
        assert db.query(AuditEvent).filter_by(action="user_created_from_cli").count() == 1


def test_the_cookie_is_secure_when_told_even_in_development_mode(api, app_db, on, monkeypatch):
    monkeypatch.setattr(settings, "COOKIE_SECURE", True)
    response = _login(api, _user(app_db, "viewer"))
    assert "Secure" in response.headers["set-cookie"]
