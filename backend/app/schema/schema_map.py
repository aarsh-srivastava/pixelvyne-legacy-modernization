"""The schema map: which PostgreSQL schema each Oracle schema of a project becomes (decided 11 Dec).

A project keeps one map, ``{oracle_schema: postgresql_schema}``, persisted with it (projects.schema_map)
and starting as ``{"legacy": "public"}`` (the upload schema, see below). Every migration run takes a
snapshot of it when it is created (migration_runs.schema_map) and uses only that snapshot, so a map
changed later never changes a run already queued, running or finished.

Rules, checked by validate_schema_map (every way in: the API, run creation, stored rows):

* Oracle names (keys) are normalised exactly as object ids are (contracts.object_ids.normalize_identifier):
  quotes removed, lower case. So ``LEGACY``, ``legacy`` and ``"Legacy"`` are one key, as they are one
  schema in every object id; two spellings of the same key in one map are refused as a conflict.
* PostgreSQL names (values) must pass check_target_schema (M3a): a plain lower-case identifier, not
  reserved, not a system schema. Nothing is ever quoted or escaped: an unsafe name is refused.
* Two Oracle schemas may not share a PostgreSQL schema: their objects could collide by name.
* The upload schema (the schema of every unqualified uploaded name, DEFAULT_SCHEMA, "legacy" unless
  ORACLE_USER says otherwise) must be in the map and must map to ``public``: the deployer and the test
  runner create and run every object in ``public`` (M3a part 2 is where another target becomes possible).
* At most MAX_ENTRIES entries.

An Oracle schema that is not in the map is never given a default: its objects go to REVIEW (schema-aware
translation and routing, the next part of this milestone).
"""

from __future__ import annotations

from typing import Any, Mapping

from app.contracts.object_ids import normalize_identifier
from app.parsers.oracle_parser import DEFAULT_SCHEMA
from app.schema.ddl import UnsafeTargetSchema, check_target_schema

#: Entries in one map.
MAX_ENTRIES = 50
#: Where the upload schema must go for now (see the module docstring).
UPLOAD_TARGET = "public"


class SchemaMapError(ValueError):
    """The map cannot be used; ``problems`` lists every reason (each one sentence)."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


def upload_schema() -> str:
    """The Oracle schema of every unqualified uploaded name (object ids use it)."""
    return DEFAULT_SCHEMA


def default_schema_map() -> dict[str, str]:
    """A new project's map: the upload schema to ``public`` ({"legacy": "public"} by default)."""
    return {upload_schema(): UPLOAD_TARGET}


def validate_schema_map(raw: Any) -> dict[str, str]:
    """The map in canonical form (normalised keys, sorted), or SchemaMapError with every problem."""
    if not isinstance(raw, Mapping):
        raise SchemaMapError(["The schema map must be an object of Oracle schema names to PostgreSQL schema names."])
    problems: list[str] = []
    if not raw:
        problems.append("The schema map is empty: it needs at least the upload schema "
                        f"({upload_schema()} -> {UPLOAD_TARGET}).")
    if len(raw) > MAX_ENTRIES:
        problems.append(f"The schema map has {len(raw)} entries; at most {MAX_ENTRIES} are allowed.")
    canonical: dict[str, str] = {}
    spelled: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            problems.append(f"{key!r} is not an Oracle schema name.")
            continue
        if quoted_lookalike(key):
            problems.append(f"{key} is a quoted, case-sensitive Oracle schema name: Oracle keeps it apart from "
                            f"{key.strip().strip(chr(34)).upper()}, and PixelVyne cannot tell the two apart, so it "
                            "cannot be mapped. Use the unquoted name for the schema Oracle calls "
                            f"{key.strip().strip(chr(34)).upper()}.")
            continue
        try:
            name = normalize_identifier(key)
        except ValueError:
            problems.append(f"{key!r} is not an Oracle schema name PixelVyne can map (letters, digits, _, $ and #, "
                            "starting with a letter; quoted names with spaces or symbols are not supported).")
            continue
        if name in spelled:
            problems.append(f"{spelled[name]!r} and {key!r} are the same Oracle schema ({name}): keep one.")
            continue
        spelled[name] = key
        if not isinstance(value, str):
            problems.append(f"{key}: the PostgreSQL schema must be a name, not {type(value).__name__}.")
            continue
        try:
            canonical[name] = check_target_schema(value)
        except UnsafeTargetSchema as exc:
            problems.append(f"{key}: {exc}")
    targets: dict[str, str] = {}
    for name, target in sorted(canonical.items()):
        if target in targets:
            problems.append(f"{targets[target]} and {name} both map to {target}: two Oracle schemas cannot share "
                            "a PostgreSQL schema, their objects could collide.")
        else:
            targets[target] = name
    upload = upload_schema()
    if raw and upload not in spelled:
        problems.append(f"The upload schema {upload} must be in the map (every unqualified uploaded name is in it).")
    elif upload in canonical and canonical[upload] != UPLOAD_TARGET:
        problems.append(f"The upload schema {upload} must map to {UPLOAD_TARGET} for now: the deployer and the test "
                        f"runner work in {UPLOAD_TARGET} (another target comes with restricted deployment).")
    if problems:
        raise SchemaMapError(problems)
    return dict(sorted(canonical.items()))


def effective_schema_map(snapshot: Mapping[str, str] | None) -> dict[str, str]:
    """The map a run uses: its snapshot; a run created before schema maps existed (NULL) used the
    upload schema to public, which is what the default map says."""
    return dict(snapshot) if snapshot is not None else default_schema_map()


def quoted_lookalike(written: str) -> bool:
    """Whether a schema name as written is quoted and not all upper case ("Legacy", "legacy", "a b").

    Oracle folds an unquoted name to upper case and keeps a quoted one exactly, so "Legacy" is a
    different schema from LEGACY (and from "LEGACY", which is LEGACY). Object ids and map keys fold
    case, so such a name would pass for its upper-case look-alike: it is never mapped (F1, 17 Dec).
    """
    text = written.strip()
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        return False
    inner = text[1:-1].replace('""', '"')
    return inner != inner.upper()


def target_for(schema_map: Mapping[str, str], oracle_schema: str) -> str | None:
    """The PostgreSQL schema an Oracle schema (as written) maps to; None if it is not in the map, never a
    default. A quoted, case-sensitive name ("Legacy") is never its upper-case look-alike (LEGACY)."""
    if quoted_lookalike(oracle_schema):
        return None
    try:
        return schema_map.get(normalize_identifier(oracle_schema))
    except ValueError:
        return None
