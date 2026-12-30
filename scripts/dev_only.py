"""Development-only scripts refuse to run unless PV_ENV=development (review of 25 Nov), and the
scripts that run code on Oracle refuse unless PV_ORACLE_NON_PRODUCTION confirms a copy (P1, 11 Dec).

seed_oracle.py and seed_target.py drop and recreate the sample objects, setup_target_roles.py
creates roles with the sample's passwords, and check_env.py creates and drops a probe procedure,
all with localhost defaults. None belongs anywhere but a development machine, so each one stops
before connecting to anything unless PV_ENV is "development": in the shell, else in the .env at
the repository root (as the app reads it). Unset is not development.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def environment() -> str | None:
    """PV_ENV from the shell, else from the repository's .env; None if neither sets it.

    A PV_ENV present in the shell decides, even when empty: an empty or unknown value is
    returned as it is (and refused), never replaced by a possibly permissive .env."""
    if "PV_ENV" in os.environ:
        return os.environ["PV_ENV"].strip()
    try:
        lines = (ROOT / ".env").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        name, sep, value = line.strip().partition("=")
        if sep and name.strip() == "PV_ENV":
            return value.split("#", 1)[0].strip().strip("'\"") or None
    return None


def require_development(script: str) -> None:
    """Stop with exit code 2, before any connection, unless this is a development machine."""
    env = environment()
    if env != "development":
        shown = "not set" if env is None else ("empty" if env == "" else env)
        print(f"{script} is a development-only tool (it changes the sample databases with built-in "
              f"passwords). PV_ENV is {shown}; set PV_ENV=development (shell or .env) "
              "on a development machine to run it. Nothing was changed.")
        raise SystemExit(2)


NON_PRODUCTION_REFUSED = (
    "{script} runs code on Oracle, so it is allowed only against a non-production copy of Oracle. "
    "If ORACLE_DSN is such a copy, set PV_ORACLE_NON_PRODUCTION=true in the shell. Nothing was run on Oracle.")


def require_non_production(script: str) -> None:
    """Stop with exit code 2, before any Oracle connection, unless the operator confirms ORACLE_DSN
    is a non-production copy (P1): the same rule and reading as the worker's live engine and
    scripts/migrate.py (live_engine.confirmed_non_production), from the shell as migrate.py reads
    its live settings. An operator's confirmation, not a check of the database's identity."""
    if str(ROOT / "backend") not in sys.path:
        sys.path.insert(0, str(ROOT / "backend"))
    from app.orchestration.live_engine import confirmed_non_production

    if not confirmed_non_production(os.getenv("PV_ORACLE_NON_PRODUCTION")):
        print(NON_PRODUCTION_REFUSED.format(script=script))
        raise SystemExit(2)


def require_disposable_copy(conn, script: str) -> None:
    """Stop with exit code 2, before any code runs on ``conn``, unless its schema is marked as a
    throwaway copy (app/orchestration/source_guard.py): the same check as a live run's."""
    from app.orchestration.live_engine import LiveRunRefused
    from app.orchestration.source_guard import require_disposable_copy as check

    try:
        check(conn)
    except LiveRunRefused as exc:
        print(f"{script}: {exc}")
        raise SystemExit(2) from None


def require_oracle_user(script: str) -> None:
    """Stop with exit code 2, before any Oracle connection, unless ORACLE_USER is a name Oracle could
    have: the one the scripts connect with (the shell's, or their default, the sample's user) and the
    one the parser uses (also from .env). The demo engine accepts a placeholder in development; these
    scripts connect, so they never do."""
    from app.config import settings
    from app.upload_schema import require_oracle_user_name

    try:
        for name in (os.getenv("ORACLE_USER", "legacy"), settings.ORACLE_USER):
            require_oracle_user_name(name)
    except ValueError as exc:
        print(f"{script}: {exc}. Nothing was run on Oracle.")
        raise SystemExit(2) from None
