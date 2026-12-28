"""The schema of unqualified names in an upload, from ORACLE_USER.

Live runs connect to Oracle as ORACLE_USER, so there it must be a real Oracle user name. The demo
engine never connects (it replays the sample's recorded answers), and deploy/env.prod.example gives
it a placeholder, ORACLE_USER=not-used. Only there, and only for exactly that value, does it mean the
sample's schema, "legacy". Anything else that is no Oracle identifier is refused everywhere, an empty
value included: a mistyped setting must not silently choose a schema.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from app.contracts.object_ids import FALLBACK_SCHEMA, normalize_identifier

log = logging.getLogger(__name__)

#: The one value that says "no Oracle here", as deploy/env.prod.example writes it.
PLACEHOLDER = "not-used"

NOT_AN_ORACLE_USER = ("ORACLE_USER is not a supported Oracle user name (letters, digits, _, $ and #, starting with "
                      "a letter or _). Only the demo engine (PV_ENV=development without PV_ENGINE=live) accepts the "
                      "placeholder of deploy/env.prod.example, written exactly as there")


def require_oracle_user_name(value: str) -> str:
    """The name in canonical form. ValueError, naming the setting and never its value, if a live
    connection could not use it."""
    try:
        return normalize_identifier(value)
    except ValueError:
        raise ValueError(NOT_AN_ORACLE_USER) from None


def upload_schema(settings: Any) -> str:
    """The schema ORACLE_USER names. The placeholder counts only when the settings select the demo engine."""
    demo = settings.PV_ENV == "development" and settings.PV_ENGINE != "live"     # as live_engine.engine_name
    return _upload_schema(settings.ORACLE_USER, demo)


@lru_cache      # the parser and the golden tests both ask: one log line
def _upload_schema(oracle_user: str, demo: bool) -> str:
    if not (demo and oracle_user == PLACEHOLDER):
        return require_oracle_user_name(oracle_user)
    log.warning("ORACLE_USER is a placeholder, not an Oracle user name. The demo engine does not use Oracle: "
                "unqualified names belong to the sample's schema, %s.", FALLBACK_SCHEMA)
    return FALLBACK_SCHEMA
