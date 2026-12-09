"""Security test of every serialised output (plan, Phase 2: "a planted credential never
appears in any output").

Credentials are planted in two places:

* the environment the worker runs with: the target admin URL (a real superuser made for this
  test, with a sentinel password), the Oracle password, the Gemini key and the Redis URL;
* the uploaded source: a password assigned in PL/SQL, a password in a comment, a
  connection URL with a password, and an IDENTIFIED BY clause.

Then the real demo engine runs the upload through the API and the worker's body
(execute_run), and every output is collected and searched for every planted value:

* every API response a user can get for a run: start, follow, the run list, the HTML and
  JSON reports, the project;
* the stored rows: migration_runs (result, error, contract version) and jobs (stage,
  error, result);
* everything logged at DEBUG by any logger, and everything printed to stdout or stderr.

The project's file endpoints are left out on purpose: they return the user's own upload.
Failure paths are checked the same way: an engine crash whose message carries a credential,
and unusable input that quotes the source.
"""

from __future__ import annotations

import json
import logging
import uuid

import pytest

from tests.test_migration_runs import ADMIN_URL, api, app_db, new_project  # noqa: F401 - fixtures
from tests.test_pipeline_engine import SAMPLE

#: Planted in the worker's environment.
ENV_SECRETS = {
    "admin": "pvsec-Admin-7Qx2",
    "oracle": "pvsec-Oracle-9Lm4",
    "gemini": "pvsec-Gemini-3Rt8",
    "redis": "pvsec-Redis-5Kp1",
}
#: Planted in the uploaded source.
SOURCE_SECRETS = ["PlantedPw-Var-41", "PlantedPw-Comment-42", "PlantedPw-Url-43", "PlantedPw-Ident-44"]

PLANTED_SQL = f"""
-- service account: password = {SOURCE_SECRETS[1]}
CREATE OR REPLACE FUNCTION get_cfg (p_key IN VARCHAR2) RETURN VARCHAR2 IS
  v_password VARCHAR2(40) := '{SOURCE_SECRETS[0]}';
  v_url      VARCHAR2(80) := 'postgresql://svc:{SOURCE_SECRETS[2]}@db.internal:5432/app';
BEGIN
  -- ALTER USER app IDENTIFIED BY {SOURCE_SECRETS[3]};
  RETURN p_key;
END get_cfg;
/
"""


def _everything_planted() -> list[str]:
    return [*ENV_SECRETS.values(), *SOURCE_SECRETS]


def _leaks(text: str) -> list[str]:
    return [s for s in _everything_planted() if s in text]


@pytest.fixture
def sec_admin():
    """A throwaway superuser whose password is a sentinel: the URL the worker is given."""
    import psycopg

    from app.orchestration.demo_engine import with_database

    try:
        server = psycopg.connect(with_database(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL not reachable ({type(exc).__name__})")
    role = f"pv_sec_{uuid.uuid4().hex[:8]}"
    server.execute(f"CREATE ROLE {role} LOGIN SUPERUSER PASSWORD '{ENV_SECRETS['admin']}'")
    try:
        yield with_database(ADMIN_URL, "postgres", user=role, password=ENV_SECRETS["admin"])
    finally:
        server.execute(f"DROP ROLE IF EXISTS {role}")
        server.close()


@pytest.fixture
def planted_env(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "ORACLE_PASSWORD", ENV_SECRETS["oracle"])
    monkeypatch.setattr(settings, "GEMINI_API_KEY", ENV_SECRETS["gemini"])
    monkeypatch.setattr(settings, "REDIS_URL", f"redis://:{ENV_SECRETS['redis']}@cache:6379/0")


def _collect(api, app_db, project: str, run_id: str) -> dict[str, str]:
    """Every output for the run, by where it came from."""
    from sqlalchemy import text

    session, _ = app_db
    out = {
        "GET run": api.get(f"/api/v1/runs/{run_id}").text,
        "GET project runs": api.get(f"/api/v1/projects/{project}/runs").text,
        "GET project": api.get(f"/api/v1/projects/{project}").text,
        "GET report html": api.get(f"/api/v1/runs/{run_id}/report", params={"format": "html"}).text,
        "GET report json": api.get(f"/api/v1/runs/{run_id}/report", params={"format": "json"}).text,
    }
    with session() as db:
        row = db.execute(text("SELECT result, error, contract_version, status FROM migration_runs WHERE id = :i"),
                         {"i": run_id}).one()
        out["migration_runs row"] = json.dumps([row.result, row.error, row.contract_version, row.status], default=str)
        jobs = db.execute(text("SELECT stage, error, result, status FROM jobs")).all()
        out["jobs rows"] = json.dumps([list(j) for j in jobs], default=str)
    return out


def _run(api, files, engine=None, admin_url=None):
    from app.orchestration import migration_runs

    project = new_project(api, files)
    started = api.post(f"/api/v1/projects/{project}/runs")
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    start_text = started.text
    status = migration_runs.execute_run(run_id, engine, admin_url=admin_url, pv_env="development")
    return project, run_id, status, start_text


def _assert_clean(outputs: dict[str, str]) -> None:
    found = {where: _leaks(text) for where, text in outputs.items() if _leaks(text)}
    assert found == {}, f"planted credentials found in outputs: {found}"


def test_no_planted_credential_reaches_any_output_of_a_real_run(api, app_db, sec_admin, planted_env, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    files = {**SAMPLE, "08_config.sql": PLANTED_SQL}
    project, run_id, status, start_text = _run(api, files, admin_url=sec_admin)
    assert status == "completed"
    outputs = _collect(api, app_db, project, run_id)
    outputs["POST start"] = start_text
    run = json.loads(outputs["GET run"])
    assert any(o["object_id"] == "function:legacy.get_cfg" for o in run["result"]["objects"]), \
        "the planted object must be in the run, or this test proves nothing"
    printed = capfd.readouterr()
    outputs["logs"] = "\n".join(r.getMessage() + (f" {r.exc_text}" if r.exc_text else "") for r in caplog.records)
    outputs["stdout"], outputs["stderr"] = printed.out, printed.err
    _assert_clean(outputs)


def test_an_engine_crash_carrying_a_credential_shows_none_of_it(api, app_db, planted_env, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    secret_url = f"postgresql://admin:{ENV_SECRETS['admin']}@db:5432/target"

    def engine(sources, *, admin_url, pv_env, run_id, progress=None):
        raise ConnectionError(f"could not connect to {secret_url} (password {ENV_SECRETS['oracle']})")

    project, run_id, status, _ = _run(api, {"a.sql": "CREATE TABLE t (x NUMBER);"}, engine=engine)
    assert status == "failed"
    outputs = _collect(api, app_db, project, run_id)
    printed = capfd.readouterr()
    outputs["logs"] = "\n".join(r.getMessage() + (f" {r.exc_text}" if r.exc_text else "") for r in caplog.records)
    outputs["stdout"], outputs["stderr"] = printed.out, printed.err
    _assert_clean(outputs)
    assert "ConnectionError" in json.loads(outputs["GET run"])["error"]


def test_unusable_input_that_quotes_the_source_shows_no_credential(api, app_db, sec_admin, planted_env):
    twice = {"a.sql": PLANTED_SQL, "b.sql": PLANTED_SQL}   # the same function defined twice
    project, run_id, status, _ = _run(api, twice, admin_url=sec_admin)
    assert status == "failed"
    outputs = _collect(api, app_db, project, run_id)
    _assert_clean(outputs)
    assert "cannot be migrated" in json.loads(outputs["GET run"])["error"]


def _altered(secret: str) -> dict[str, str]:
    """The forms a secret can leak in besides itself (Aarsh, 30 Nov: partial or altered values)."""
    import base64
    from urllib.parse import quote

    return {"upper": secret.upper(), "lower": secret.lower(), "url-encoded": quote(secret + "@#", safe="")[:-6],
            "base64": base64.b64encode(secret.encode()).decode(), "first 10": secret[:10], "last 9": secret[-9:]}


@pytest.mark.parametrize("error", ["input", "demo_refused"])
def test_an_error_shown_to_users_carrying_altered_or_partial_credentials_shows_none_of_them(
        api, app_db, planted_env, caplog, capfd, error):
    """An error whose message IS shown (unusable input, the demo refusing) carries each configured
    secret upper-cased, lower-cased, URL-encoded, base64-encoded and cut short, and a connection
    URL cut before its @: none of it may be shown, stored or logged."""
    caplog.set_level(logging.DEBUG)
    forms = {f"{name} {kind}": text for name in ("oracle", "gemini", "redis")
             for kind, text in _altered(ENV_SECRETS[name]).items()}
    cut_url = f"postgresql://svc:{ENV_SECRETS['oracle']}"[:-3]

    message = " | ".join(forms.values()) + " | " + cut_url

    class DemoModeRefused(RuntimeError):
        pass

    def engine(sources, *, admin_url, pv_env, run_id, progress=None):
        from app.contracts import MigrationInputError

        raise MigrationInputError(message) if error == "input" else DemoModeRefused(message)

    project, run_id, status, _ = _run(api, {"a.sql": "CREATE TABLE t (x NUMBER);"}, engine=engine)
    assert status == "failed"
    outputs = _collect(api, app_db, project, run_id)
    printed = capfd.readouterr()
    outputs["logs"] = "\n".join(r.getMessage() + (f" {r.exc_text}" if r.exc_text else "") for r in caplog.records)
    outputs["stdout"], outputs["stderr"] = printed.out, printed.err
    from app.observability import SafeFormatter

    formatted = SafeFormatter(as_json=False)
    outputs["formatted logs"] = "\n".join(formatted.format(r) for r in caplog.records)
    for where, text in outputs.items():
        leaked = [kind for kind, form in forms.items() if form.lower() in text.lower()]
        assert not leaked, f"{where}: {leaked}"
        assert ENV_SECRETS["oracle"][:8] not in text, where
    shown = json.loads(outputs["GET run"])["error"]
    assert shown.count("<redacted>") >= len(forms), shown     # the message is shown, with every form masked


# --- the rules behind it (C2: declarations; every outcome string) -------------------------

def test_the_run_record_never_carries_a_password_from_the_customers_code():
    """Unit level, no database: build_migration_run blanks credential-shaped text in every
    outcome string (here, the converted code and a compiler message)."""
    from app.orchestration.run_result import redacted_outcome
    from tests.test_migration_runs import sample_run

    run = sample_run()
    outcome = next(o for o in run.objects if o.repair and o.repair.final_conversion)
    planted = outcome.model_copy(update={"repair": outcome.repair.model_copy(update={
        "final_conversion": outcome.repair.final_conversion.model_copy(update={
            "target_code": "DECLARE v_password varchar(40) := 'PlantedPw-Var-41'; BEGIN NULL; END;",
            "compile_error": "near 'postgresql://svc:PlantedPw-Url-43@db/app'"})})})
    cleaned = redacted_outcome(planted)
    text = cleaned.model_dump_json()
    assert "PlantedPw" not in text and "v_password varchar(40) := <redacted>" in text
    assert redacted_outcome(outcome) is outcome   # nothing to blank: the same object back
