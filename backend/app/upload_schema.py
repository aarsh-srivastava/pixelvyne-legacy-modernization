"""The schema of unqualified names in an upload, from ORACLE_USER.

Live runs connect to Oracle as ORACLE_USER, so there it must be a real Oracle user name. The demo
engine never connects (it replays the sample's recorded answers), and deploy/env.prod.example gives
it a placeholder, ORACLE_USER=not-used. Only there does a value that is no Oracle identifier mean
the sample's schema, "legacy", instead of stopping the process.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from app.contracts.object_ids import FALLBACK_SCHEMA, default_schema, normalize_identifier

log = logging.getLogger(__name__)

NOT_AN_ORACLE_USER = ("ORACLE_USER is not a supported Oracle user name (letters, digits, _, $ and #, starting with "
                      "a letter or _). Only the demo engine (PV_ENV=development without PV_ENGINE=live) accepts a "
                      "placeholder")


def require_oracle_user_name(value: str) -> None:
    """ValueError, naming the setting and never its value, unless a live connection could use it."""
    try:
        normalize_identifier(value)
    except ValueError:
        raise ValueError(NOT_AN_ORACLE_USER) from None


def upload_schema(settings: Any) -> str:
    """default_schema(ORACLE_USER), strict unless the settings select the demo engine."""
    demo = settings.PV_ENV == "development" and settings.PV_ENGINE != "live"     # as live_engine.engine_name
    return _upload_schema(settings.ORACLE_USER, demo)


@lru_cache      # the parser and the golden tests both ask: one log line
def _upload_schema(oracle_user: str, demo: bool) -> str:
    try:
        return default_schema(oracle_user)
    except ValueError:
        if not demo:
            raise ValueError(NOT_AN_ORACLE_USER) from None
    log.warning("ORACLE_USER is a placeholder, not an Oracle user name. The demo engine does not use Oracle: "
                "unqualified names belong to the sample's schema, %s.", FALLBACK_SCHEMA)
    return FALLBACK_SCHEMA
