"""The schema of unqualified names in an upload, from ORACLE_USER.

Live runs connect to Oracle as ORACLE_USER, so there it must be a real Oracle user name. The demo
engine never connects (it replays the sample's recorded answers), and deploy/env.prod.example gives
it a placeholder, ORACLE_USER=not-used. Only there, and only for exactly that value, does it mean the
sample's schema, "legacy". Anything else that is no Oracle identifier is refused everywhere, an empty
value included: a mistyped setting must not silently choose a schema. The API and the worker check it
when they start, so neither accepts a run that the parser would refuse.

Unset, the development default ("legacy", the sample's user) is the demo's too, but the live engine must
be told its user, also with PV_ENV=development. Elsewhere config.py already refuses an unset ORACLE_USER.
"""

from __future__ import annotations

import logging
from typing import Any

from app.contracts.object_ids import FALLBACK_SCHEMA, normalize_identifier

log = logging.getLogger(__name__)

#: The one value that says "no Oracle here", as deploy/env.prod.example writes it.
PLACEHOLDER = "not-used"

NOT_AN_ORACLE_USER = ("ORACLE_USER is not a supported Oracle user name (letters, digits, _, $ and #, starting with "
                      "a letter or _). Only the demo engine (PV_ENV=development without PV_ENGINE=live) accepts the "
                      "placeholder of deploy/env.prod.example, written exactly as there")
NOT_SET_FOR_LIVE = ("ORACLE_USER is not set. PV_ENGINE=live connects to Oracle, so it must be set explicitly, also with "
                    "PV_ENV=development: the built-in default is for the demo engine only")


def require_oracle_user_name(value: str) -> str:
    """The name in canonical form. ValueError, naming the setting and never its value, if a live
    connection could not use it."""
    try:
        return normalize_identifier(value)
    except ValueError:
        raise ValueError(NOT_AN_ORACLE_USER) from None


def uses_placeholder(settings: Any) -> bool:
    """Whether ORACLE_USER is the placeholder where it counts: the settings select the demo engine."""
    demo = settings.PV_ENV == "development" and settings.PV_ENGINE != "live"     # as live_engine.engine_name
    return demo and settings.ORACLE_USER == PLACEHOLDER


def upload_schema(settings: Any) -> str:
    """The schema ORACLE_USER names, or ValueError. Never logs: the parser calls this while it is
    imported, and the log formatter's masking may be what is importing it."""
    if settings.PV_ENGINE == "live" and "ORACLE_USER" not in settings.model_fields_set:
        raise ValueError(NOT_SET_FOR_LIVE)
    return FALLBACK_SCHEMA if uses_placeholder(settings) else require_oracle_user_name(settings.ORACLE_USER)


def warn_about_placeholder(settings: Any) -> None:
    """One log line when the API or the worker starts, once logging is set up."""
    if uses_placeholder(settings):
        log.warning("ORACLE_USER is a placeholder, not an Oracle user name. The demo engine does not use Oracle: "
                    "unqualified names belong to the sample's schema, %s.", FALLBACK_SCHEMA)
