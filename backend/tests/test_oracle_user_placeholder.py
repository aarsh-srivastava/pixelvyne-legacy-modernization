"""ORACLE_USER=not-used (deploy/env.prod.example) must not stop development mode.

The demo engine never connects to Oracle, but the parser takes the schema of unqualified names from
ORACLE_USER when it is imported, so the documented placeholder stopped every run. Only that exact value
stands for the sample's schema, and only in the demo: any other name that is not an Oracle identifier
is refused everywhere, so a mistyped setting never silently chooses a schema.
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.upload_schema import upload_schema

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
EXAMPLE = ROOT / "deploy" / "env.prod.example"
PLACEHOLDER = "not-used"
MALFORMED = ["not-usedd", "not-use", "NOT-USED", " not-used", "not-used ", "'not-used'", "lega-cy", "two words",
             "legacy.x", "1legacy", "le;gacy"]
BLANK = ["", " ", "\t", "   "]


def example_settings() -> dict[str, str]:
    lines = [line.strip() for line in EXAMPLE.read_text(encoding="utf-8").splitlines()]
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def fresh(code: str | list[str], cwd: Path, **changes: str | None) -> subprocess.CompletedProcess:
    """`code` (or `python -m` with these arguments) in a new process whose settings are the hosted
    example's plus `changes`; None leaves a setting unset. These values are read at import time, so this
    test run's own imports cannot show them. cwd has no .env."""
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "SYSTEMROOT", "TEMP", "TMP")}
    env = {**keep, "PYTHONPATH": str(BACKEND), **example_settings(), **changes}
    env = {k: v for k, v in env.items() if v is not None}
    command = ["-c", code] if isinstance(code, str) else ["-m", *code]
    return subprocess.run([sys.executable, *command], cwd=cwd, env=env, capture_output=True, text=True, timeout=120)


def settings(user: str, pv_env: str | None = "development", engine: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(ORACLE_USER=user, PV_ENV=pv_env, PV_ENGINE=engine, model_fields_set={"ORACLE_USER"})


# --- development mode with the demo engine ---------------------------------------------------------

def test_the_hosted_example_really_uses_a_placeholder():
    assert example_settings()["PV_ENV"] == "development" and example_settings()["ORACLE_USER"] == "not-used"


def test_the_api_and_the_engine_start_with_the_hosted_example(tmp_path):
    done = fresh("import app.main, app.orchestration.demo_engine, app.validation.golden_tests as g\n"
                 "from app.parsers.oracle_parser import DEFAULT_SCHEMA, parse_sources\n"
                 "(f,) = parse_sources({'f.sql': 'CREATE FUNCTION f RETURN NUMBER IS BEGIN RETURN 1; END;'})\n"
                 "print(DEFAULT_SCHEMA, g.SAMPLE_SCHEMA, f.object_id)", tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["legacy", "legacy", "function:legacy.f"]
    assert "Logging error" not in done.stderr and "not-used" not in done.stderr


@pytest.mark.parametrize("engine", [None, "demo"])
def test_the_demo_reads_the_exact_placeholder_as_the_samples_schema(engine):
    assert upload_schema(settings(PLACEHOLDER, engine=engine)) == "legacy"


START_API = "import app.main\n"
START_WORKER = ("from celery.signals import setup_logging\nimport app.worker\n"
                "setup_logging.send(sender=None)\n")                  # what `celery worker` does before it logs
USE_IT = "import app.orchestration.demo_engine, app.validation.golden_tests\n"      # what the first run imports


@pytest.mark.parametrize("start", [START_API, START_WORKER], ids=["api", "worker"])
@pytest.mark.parametrize("log_format", ["json", "text"])
def test_a_process_warns_about_the_placeholder_once_in_a_clean_line(start, log_format, tmp_path):
    """Before: the warning came from the parser's import, which the log formatter's masking had started,
    so stderr held a "Logging error" traceback instead."""
    done = fresh(start + USE_IT, tmp_path, LOG_FORMAT=log_format)
    assert done.returncode == 0, done.stderr
    (line,) = done.stderr.splitlines()
    if log_format == "json":
        assert json.loads(line)["level"] == "WARNING"
        line = json.loads(line)["message"]
    assert "ORACLE_USER is a placeholder" in line and PLACEHOLDER not in line


@pytest.mark.parametrize("start", [START_API, START_WORKER], ids=["api", "worker"])
def test_a_process_with_a_valid_name_starts_without_a_warning(start, tmp_path):
    done = fresh(start + USE_IT, tmp_path, ORACLE_USER="hr")
    assert done.returncode == 0 and done.stderr == "", done.stderr


@pytest.mark.parametrize("module", ["app.main", "app.worker"])
@pytest.mark.parametrize("changes", [{"ORACLE_USER": "not-usedd"}, {"ORACLE_USER": ""},
                                     {"PV_ENGINE": "live"}, {"PV_ENV": "production"}],
                         ids=["mistyped", "empty", "live", "production"])
def test_the_api_and_the_worker_do_not_start_with_a_refused_name(module, changes, tmp_path):
    """Before: the API accepted a run, the worker crashed on it and the run stayed queued."""
    done = fresh(f"import {module}\nprint('started')", tmp_path, **changes)
    assert done.returncode != 0 and "started" not in done.stdout
    assert "ORACLE_USER is not a supported Oracle user name" in done.stderr.splitlines()[-1]


@pytest.mark.parametrize("engine", [None, "demo"])
@pytest.mark.parametrize("user", [*MALFORMED, *BLANK])
def test_the_demo_refuses_every_other_invalid_name(user, engine):
    with pytest.raises(ValueError, match="ORACLE_USER is not a supported Oracle user name") as refused:
        upload_schema(settings(user, engine=engine))
    assert not user.strip() or user not in str(refused.value)


@pytest.mark.parametrize("user", ["not-usedd", ""])
def test_a_demo_process_with_a_mistyped_or_empty_name_does_not_import_the_parser(user, tmp_path):
    done = fresh("import app.parsers.oracle_parser", tmp_path, ORACLE_USER=user)
    assert done.returncode != 0 and "ORACLE_USER is not a supported Oracle user name" in done.stderr


def test_an_unset_name_keeps_the_development_default(tmp_path):
    done = fresh("from app.parsers.oracle_parser import DEFAULT_SCHEMA; print(DEFAULT_SCHEMA)", tmp_path,
                 ORACLE_USER=None)
    assert done.returncode == 0 and done.stdout.split() == ["legacy"], done.stderr


def test_a_misspelling_that_is_a_valid_name_is_never_taken_for_legacy():
    """"legay" is a well-formed Oracle user name, so it cannot be refused: it names its own schema."""
    assert upload_schema(settings("legay")) == "legay"


@pytest.mark.parametrize("engine", [None, "demo", "live"])
def test_a_valid_name_still_names_the_schema(engine):
    assert [upload_schema(settings(u, engine=engine)) for u in ("legacy", "HR", "U$1")] == ["legacy", "hr", "u$1"]


# --- ORACLE_USER not set at all ---------------------------------------------------------------------

@pytest.mark.parametrize("start", [START_API, START_WORKER], ids=["api", "worker"])
@pytest.mark.parametrize("engine", [None, "demo"])
def test_the_demo_starts_on_the_default_without_oracle_user(start, engine, tmp_path):
    done = fresh(start + USE_IT + "print(app.validation.golden_tests.SAMPLE_SCHEMA)", tmp_path,
                 ORACLE_USER=None, PV_ENGINE=engine)
    assert done.returncode == 0 and done.stdout.split() == ["legacy"] and done.stderr == "", done.stderr


@pytest.mark.parametrize("command", [["uvicorn", "app.main:app", "--port", "0"],
                                     ["celery", "-A", "app.worker:celery_app", "worker", "--concurrency=1"]],
                         ids=["api", "worker"])
@pytest.mark.parametrize("pv_env, engine, why", [
    ("development", "live", "ORACLE_USER is not set. PV_ENGINE=live connects to Oracle"),
    ("pilot", "live", "PV_ENV=pilot: set ORACLE_USER explicitly"),
    ("pilot", None, "PV_ENV=pilot: set ORACLE_USER explicitly"),
    ("production", "live", "PV_ENV=production: set ORACLE_USER explicitly"),
    ("production", None, "PV_ENV=production: set ORACLE_USER explicitly"),
    (None, "live", "PV_ENV is not set: set ORACLE_USER explicitly"),
    (None, None, "PV_ENV is not set: set ORACLE_USER explicitly"),
])
def test_everything_but_the_demo_does_not_start_without_oracle_user(command, pv_env, engine, why, tmp_path):
    """The commands the Compose files run. A live engine never takes its schema from the demo's default."""
    done = fresh(command, tmp_path, ORACLE_USER=None, PV_ENV=pv_env, PV_ENGINE=engine)
    assert done.returncode != 0 and why in done.stderr, done.stdout + done.stderr


def test_a_live_development_process_starts_with_the_same_name_given_explicitly(tmp_path):
    done = fresh("import app.main, app.worker", tmp_path, ORACLE_USER="legacy", PV_ENGINE="live")
    assert done.returncode == 0, done.stderr


# --- live configurations stay strict ---------------------------------------------------------------

@pytest.mark.parametrize("pv_env, engine", [("development", "live"), ("pilot", "live"), ("production", "live"),
                                            ("pilot", None), ("production", None), (None, None), ("production", "demo")])
@pytest.mark.parametrize("user", [PLACEHOLDER, *MALFORMED, *BLANK])
def test_everything_but_the_demo_refuses_an_invalid_name(user, pv_env, engine):
    with pytest.raises(ValueError, match="ORACLE_USER is not a supported Oracle user name") as refused:
        upload_schema(settings(user, pv_env, engine))
    assert not user.strip() or user not in str(refused.value)


@pytest.mark.parametrize("pv_env", ["development", "pilot", "production"])
def test_a_live_process_does_not_import_the_parser_with_the_placeholder(pv_env, tmp_path):
    live = {"PV_ENV": pv_env, "PV_ENGINE": "live"}
    done = fresh("import app.parsers.oracle_parser", tmp_path, **live)
    assert done.returncode != 0 and "ORACLE_USER is not a supported Oracle user name" in done.stderr
    assert fresh("import app.parsers.oracle_parser", tmp_path, **live, ORACLE_USER="LEGACY_COPY").returncode == 0


def test_live_mode_still_needs_its_oracle_credentials():
    from pydantic import ValidationError

    from app.config import Settings
    from app.orchestration.live_engine import LiveRunRefused, live_environment

    given = {k: v for k, v in example_settings().items() if k not in ("ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD")}
    given.update(PV_ENV="production", CORS_ORIGINS=["https://x.example"])
    names = ("ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD")
    with pytest.MonkeyPatch.context() as patch:
        for name in names:
            patch.delenv(name, raising=False)
        with pytest.raises(ValidationError, match="set ORACLE_DSN, ORACLE_USER, ORACLE_PASSWORD explicitly"):
            Settings(_env_file=None, **given)
    empty_user = Settings(_env_file=None, **given, ORACLE_DSN="copy:1521/X", ORACLE_USER="", ORACLE_PASSWORD="x",
                          PV_ENGINE="live", PV_ORACLE_NON_PRODUCTION=True,
                          TARGET_DEPLOYER_URL="postgresql://d:d@t/x", TARGET_RUNNER_URL="postgresql://r:r@t/x")
    with pytest.raises(LiveRunRefused, match="ORACLE_USER"):
        live_environment(empty_user)


# --- scripts that connect to Oracle, also on a development machine -----------------------------------

@pytest.mark.parametrize("name, args", [
    ("migrate.py", [str(ROOT / "samples" / "oracle"), "-o", "out"]),
    ("run_repair.py", ["all"]),
    ("run_validation.py", ["all"]),
    ("run_edge_cases.py", ["--record"]),
    ("record_generic.py", ["-o", "generic.json"]),
])
@pytest.mark.parametrize("source", ["shell", ".env"])
def test_the_live_scripts_refuse_the_placeholder_before_connecting(name, args, source, tmp_path):
    """They reach Oracle in development too. 127.0.0.1:1 answers nothing, and the refusal comes first.
    With the placeholder only in .env they would connect as their default user, not the one configured."""
    if source == ".env":
        (tmp_path / ".env").write_text("ORACLE_USER=not-used\n", encoding="utf-8")
    unset = "import os; del os.environ['ORACLE_USER']\n" if source == ".env" else ""
    code = (f"{unset}import runpy, sys\nsys.argv = {[name, *args]!r}\nsys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
            f"runpy.run_path({str(ROOT / 'scripts' / name)!r}, run_name='__main__')")
    done = fresh(code, tmp_path, PV_ORACLE_NON_PRODUCTION="true", ORACLE_DSN="127.0.0.1:1/x",
                 TARGET_DEPLOYER_URL="postgresql://d:d@127.0.0.1:1/x", TARGET_RUNNER_URL="postgresql://r:r@127.0.0.1:1/x")
    out = done.stdout + done.stderr
    assert done.returncode == 2, out
    assert "ORACLE_USER is not a supported Oracle user name" in done.stdout and "Nothing was run" in done.stdout
    assert "Traceback" not in out and "not-used" not in out


@pytest.mark.parametrize("user", [PLACEHOLDER, *MALFORMED, *BLANK])
def test_the_scripts_check_refuses_what_oracle_could_not_be_given(user, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("dev_only_placeholder", ROOT / "scripts" / "dev_only.py")
    dev_only = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dev_only)
    monkeypatch.setenv("ORACLE_USER", user)
    with pytest.raises(SystemExit) as stopped:
        dev_only.require_oracle_user("x.py")
    assert stopped.value.code == 2 and "Nothing was run on Oracle" in capsys.readouterr().out
    for fine in ("legacy", "LEGACY_PROD", "u$1"):
        monkeypatch.setenv("ORACLE_USER", fine)
        dev_only.require_oracle_user("x.py")
    monkeypatch.delenv("ORACLE_USER")
    dev_only.require_oracle_user("x.py")                                      # the sample's default
