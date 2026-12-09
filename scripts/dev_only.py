"""Development-only scripts refuse to run unless PV_ENV=development (review of 25 Nov).

seed_oracle.py and seed_target.py drop and recreate the sample objects, setup_target_roles.py
creates roles with the sample's passwords, and check_env.py creates and drops a probe procedure,
all with localhost defaults. None belongs anywhere but a development machine, so each one stops
before connecting to anything unless PV_ENV is "development": in the shell, else in the .env at
the repository root (as the app reads it). Unset is not development.
"""

from __future__ import annotations

import os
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
