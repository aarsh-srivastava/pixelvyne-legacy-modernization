"""P1 (11 Dec): every script that runs code on Oracle refuses unless the operator confirms, with
PV_ORACLE_NON_PRODUCTION, that ORACLE_DSN is a non-production copy: the worker's and migrate.py's
rule (live_engine.confirmed_non_production), read from the shell as migrate.py reads it.

Oracle is a tripwire here: the real driver's ``oracledb.connect`` records the call and stops. So a
refusal is proved to come before any Oracle connection (and so before any drop, write or call),
and a confirmation is proved to reach the first one. No database is needed.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


class ReachedOracle(Exception):
    """The script got as far as connecting to Oracle."""


@pytest.fixture
def oracle(monkeypatch):
    calls = []

    def connect(*a, **k):
        calls.append(k)
        raise ReachedOracle

    import oracledb

    monkeypatch.setattr(oracledb, "connect", connect)
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))      # as when a script runs from the shell
    monkeypatch.setenv("PV_ENV", "development")
    return calls


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"p1_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(name: str, monkeypatch):
    """Run a script's main as from the shell; returns its exit code (SystemExit) or raises ReachedOracle."""
    module = _load(name)
    argv = {"seed_oracle": [], "check_env": [], "run_repair": ["all"], "run_validation": ["all"],
            "run_edge_cases": [], "record_generic": []}[name]
    monkeypatch.setattr(sys, "argv", [f"{name}.py", *argv])
    try:
        return module.main(argv) if name in ("run_edge_cases", "record_generic") else module.main()
    except SystemExit as stop:
        return stop.code


SCRIPTS = ["seed_oracle", "check_env", "run_repair", "run_validation", "run_edge_cases", "record_generic"]


@pytest.mark.parametrize("name", SCRIPTS)
@pytest.mark.parametrize("value", [None, "", "false", "0", "no", "maybe"])
def test_without_the_confirmation_nothing_reaches_oracle(name, value, oracle, monkeypatch, capsys):
    if value is None:
        monkeypatch.delenv("PV_ORACLE_NON_PRODUCTION", raising=False)
    else:
        monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", value)
    assert _run(name, monkeypatch) == 2
    assert oracle == []                     # no connection, so no drop, write or procedure call
    out = capsys.readouterr().out
    assert f"{name}.py runs code on Oracle" in out and "PV_ORACLE_NON_PRODUCTION=true" in out


@pytest.mark.parametrize("name", SCRIPTS)
@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes", "on"])
def test_with_the_confirmation_the_script_goes_on_to_oracle(name, value, oracle, monkeypatch, capsys):
    """The worker's spellings are accepted; the script then reaches its first Oracle connection."""
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", value)
    with pytest.raises(ReachedOracle):
        result = _run(name, monkeypatch)
        if name == "check_env" or oracle:     # check_env catches each check's error and goes on
            raise ReachedOracle
        pytest.fail(f"{name} stopped with {result!r} before connecting to Oracle")
    assert oracle, f"{name} never tried to connect"
    assert "runs code on Oracle" not in capsys.readouterr().out


def test_seed_oracle_refuses_before_dropping_or_writing(oracle, monkeypatch, capsys):
    """The one that writes: refused with nothing dropped, loaded or marked."""
    monkeypatch.delenv("PV_ORACLE_NON_PRODUCTION", raising=False)
    module = _load("seed_oracle")
    touched = []
    for step in ("drop_all", "seed", "mark_disposable"):
        monkeypatch.setattr(module, step, lambda *a, _s=step, **k: touched.append(_s))
    monkeypatch.setattr(sys, "argv", ["seed_oracle.py"])
    with pytest.raises(SystemExit) as stop:
        module.main()
    assert stop.value.code == 2 and touched == [] and oracle == []


class SeedConnection:
    """An Oracle schema for seed_oracle: marked or not, with some objects, in its own schema or another."""

    def __init__(self, marked, objects, elsewhere=False):
        self.marked, self.objects, self.elsewhere, self.log = marked, objects, elsewhere, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return self

    def commit(self):
        pass

    def execute(self, sql, **_binds):
        if "user_tables" in sql:
            self.answer = int(self.marked)
        elif "user_objects WHERE object_name" in sql:
            self.answer = self.objects
        elif "FROM dual" in sql:
            self.answer = int(self.elsewhere)
        else:
            self.log.append(sql)

    def fetchone(self):
        return (self.answer,)


@pytest.mark.parametrize("marked, objects, elsewhere, allowed", [
    (True, 20, False, True), (False, 0, False, True), (False, 1, False, False), (False, 0, True, False)])
@pytest.mark.parametrize("argv", [[], ["--drop"]])
def test_seed_oracle_never_drops_in_a_schema_that_is_not_known_to_be_a_copy(marked, objects, elsewhere, allowed, argv,
                                                                          monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    monkeypatch.setenv("PV_ENV", "development")
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")
    module, conn = _load("seed_oracle"), SeedConnection(marked, objects, elsewhere)
    monkeypatch.setattr(module, "connect", lambda: conn)
    monkeypatch.setattr(module, "seed", lambda *_: conn.log.append("seed") or 0)
    monkeypatch.setattr(module, "summary", lambda *_: None)
    monkeypatch.setattr(sys, "argv", ["seed_oracle.py", *argv])
    assert module.main() == (0 if allowed else 2)
    if not allowed:
        assert conn.log == [] and "REFUSED" in capsys.readouterr().out
        return
    assert conn.log[:len(module.DROPS)] == module.DROPS and "pv_disposable_copy" in module.DROPS[-1]
    if not argv:            # marked before anything is loaded, so that a load that stops can be repeated
        assert conn.log[len(module.DROPS)] == module.MARKER_DDL and conn.log[-1] == "seed"


@pytest.mark.parametrize("name", ["run_repair", "run_validation", "run_edge_cases"])
def test_a_script_stops_at_an_oracle_without_the_marker(name, oracle, monkeypatch, capsys):
    """Connected, but nothing ran there: the cursor answers the marker's query only."""
    import contextlib

    import oracledb

    from tests.marked_oracle import MarkerCursor

    class Unmarked(contextlib.nullcontext):
        def __enter__(self):
            return self

        def cursor(self):
            return MarkerCursor(marked=False)

        def close(self):
            pass

    monkeypatch.setattr(oracledb, "connect", lambda *a, **k: Unmarked())
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")
    monkeypatch.setattr("psycopg.connect", lambda *a, **k: contextlib.nullcontext())
    assert _run(name, monkeypatch) == 2
    assert "PV_DISPOSABLE_COPY" in capsys.readouterr().out


def test_dry_runs_need_no_confirmation(oracle, monkeypatch, capsys):
    """Paths that never touch Oracle are not gated: seed_oracle --dry-run parses files only."""
    monkeypatch.delenv("PV_ORACLE_NON_PRODUCTION", raising=False)
    module = _load("seed_oracle")
    monkeypatch.setattr(sys, "argv", ["seed_oracle.py", "--dry-run"])
    assert module.main() == 0 and oracle == []


def test_the_gate_uses_the_workers_rule(monkeypatch):
    """One reading of the confirmation for the worker, migrate.py and these scripts."""
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import dev_only

    from app.orchestration import live_engine

    seen = []
    monkeypatch.setattr(live_engine, "confirmed_non_production", lambda v: seen.append(v) or True)
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "anything")
    dev_only.require_non_production("x.py")
    assert seen == ["anything"]
    assert "operator's confirmation, not a check of the database's identity" in dev_only.require_non_production.__doc__


# ------------------------------------------------------------ run_edge_cases modes (Validator, 11 Dec)

class ReachedPostgres(Exception):
    """The script went past the Oracle gate to its PostgreSQL connection."""


def test_run_edge_cases_replay_needs_no_confirmation_and_never_touches_oracle(oracle, monkeypatch, capsys):
    """--replay compares PostgreSQL with the recorded corpus only: not gated, and no Oracle connection."""
    import psycopg

    monkeypatch.delenv("PV_ORACLE_NON_PRODUCTION", raising=False)
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: (_ for _ in ()).throw(ReachedPostgres()))
    module = _load("run_edge_cases")
    with pytest.raises(ReachedPostgres):
        module.main(["--replay"])
    assert oracle == [] and "runs code on Oracle" not in capsys.readouterr().out


@pytest.mark.parametrize("value", [None, "false"])
def test_run_edge_cases_record_is_refused_before_oracle(value, oracle, monkeypatch, capsys):
    """--record runs every generated case on Oracle and writes the corpus: gated like the default mode."""
    if value is None:
        monkeypatch.delenv("PV_ORACLE_NON_PRODUCTION", raising=False)
    else:
        monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", value)
    module = _load("run_edge_cases")
    with pytest.raises(SystemExit) as stop:
        module.main(["--record"])
    assert stop.value.code == 2 and oracle == []
    assert "run_edge_cases.py runs code on Oracle" in capsys.readouterr().out


def test_run_edge_cases_record_with_the_confirmation_goes_on_to_oracle(oracle, monkeypatch):
    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")
    module = _load("run_edge_cases")
    with pytest.raises(ReachedOracle):
        module.main(["--record"])
    assert oracle
