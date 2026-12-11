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
