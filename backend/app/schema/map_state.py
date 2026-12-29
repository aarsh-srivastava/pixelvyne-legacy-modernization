"""Whether a project's schema map is established, and the one check every run and fix check passes.

A project's map is in one of three states (projects.schema_map_state, migration 0007):

* ``established``: an engineer set or confirmed it, or it was set from a valid ORACLE_USER when the
  project was created. Runs may use it.
* ``unverified``: a map is stored but nothing shows it is right. Blocked.
* ``missing``: no map (NULL). Blocked until an engineer sets one.

Blocked means blocked everywhere, server side: starting a run, a queued run reaching the worker (also on
a retry or a redelivery), submitting a fix and checking it. Only an engineer's change or confirmation
unblocks a project; reading the map never does. Nothing turns a missing map into the upload schema ->
public, and nothing derives a map from a run's object ids: a run with no snapshot is always blocked,
because it may be one whose snapshot was lost.

Every queued run and every fix check, however old, also needs a snapshot equal to the project's
established map. Maps are compared by canonical content, never by version number.
"""

from __future__ import annotations

from typing import Any

ESTABLISHED, UNVERIFIED, MISSING = "established", "unverified", "missing"

MISSING_REASON = ("This project has no schema map: its Oracle schema could not be established. An engineer must "
                  "set the map before a run or a fix check can start.")
UNVERIFIED_REASON = ("This project's schema map is not confirmed: it is stored, but nothing shows that it is right. "
                     "An engineer must confirm or change it before a run or a fix check can start.")
RUN_WITHOUT_MAP = "This run has no schema map, so it was not run. Start a new run."
RUN_DIFFERS = ("This run was queued with a schema map that is not the project's established one, so it was not run. "
               "Start a new run.")
FIX_WITHOUT_MAP = ("This run's schema map is not known, so a fix cannot be checked against it. Start a new run and "
                   "submit the fix for its ticket.")
FIX_DIFFERS = ("This run was made with a schema map that is not the project's established one, so a fix cannot be "
               "checked against it. Start a new run and submit the fix for its ticket.")


class SchemaMapBlocked(ValueError):
    """A run may not use the project's map (the API answers 409 with the reason)."""


def state_of(project: Any) -> str:
    if project is None or project.schema_map is None:
        return MISSING
    return ESTABLISHED if project.schema_map_state == ESTABLISHED else UNVERIFIED


def blocked_reason(project: Any) -> str | None:
    """Why runs and fix checks of this project are blocked, or None if its map is established."""
    return {ESTABLISHED: None, UNVERIFIED: UNVERIFIED_REASON, MISSING: MISSING_REASON}[state_of(project)]


def require_established(project: Any) -> dict[str, str]:
    """The project's established map. Raises SchemaMapBlocked (missing or unverified) otherwise."""
    reason = blocked_reason(project)
    if reason:
        raise SchemaMapBlocked(reason)
    return dict(project.schema_map)


def map_for_run(run: Any, project: Any, *, for_fix: bool = False) -> tuple[dict[str, str], str | None]:
    """(the snapshot a queued run or a fix check may use, None), or ({}, why not: safe to show).

    ``project`` must be read now, not when the run was made. A run with no snapshot is refused first:
    confirming the project's map would not help it."""
    from app.schema.schema_map import SchemaMapError, validate_schema_map

    if run.schema_map is None:
        return {}, FIX_WITHOUT_MAP if for_fix else RUN_WITHOUT_MAP
    reason = blocked_reason(project)
    if reason:
        return {}, reason
    try:
        snapshot = validate_schema_map(run.schema_map)
    except SchemaMapError as exc:
        return {}, f"The run's schema map cannot be used: {'; '.join(exc.problems)}. Start a new run."
    try:
        current = validate_schema_map(project.schema_map)
    except SchemaMapError as exc:
        return {}, f"The project's schema map cannot be used: {'; '.join(exc.problems)}. Fix it, then start a new run."
    if snapshot != current:                    # both canonical: key order and spelling do not matter
        return {}, FIX_DIFFERS if for_fix else RUN_DIFFERS
    return snapshot, None


def new_project_map() -> tuple[dict[str, str] | None, str | None, str]:
    """The map, stored state and source of a project created now. No usable ORACLE_USER: no map."""
    from app.config import settings
    from app.schema.schema_map import UPLOAD_TARGET, upload_schema

    if not (settings.ORACLE_USER or "").strip():
        return None, None, "ORACLE_USER is empty"
    try:
        schema = _checked_upload_schema(settings)
    except ValueError:
        return None, None, "ORACLE_USER names no Oracle schema"
    if schema != upload_schema():              # the parser read another value when this process started
        return None, None, "ORACLE_USER changed while the API was running"
    return {schema: UPLOAD_TARGET}, ESTABLISHED, "the upload schema (ORACLE_USER) to public"


def _checked_upload_schema(settings: Any) -> str:
    """SEAM WITH #57, the only one: once it is merged, replace this whole function with its
    ``app.upload_schema.upload_schema``. Until then the parser's own rule is used, which accepts any
    Oracle identifier and refuses (ValueError) everything else, the placeholder ``not-used`` included."""
    try:
        from app.upload_schema import upload_schema as checked
    except ModuleNotFoundError:
        from app.contracts.object_ids import normalize_identifier

        return normalize_identifier(settings.ORACLE_USER)
    return checked(settings)
