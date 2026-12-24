"""The ``--schema-map FILE`` option of the command-line scripts (decision D1, 17 Dec).

A script runs outside the API, so it has no project and no stored map. Without the option it uses
the default map (the upload schema to ``public``), exactly as before, so single-schema use does not
change. With it, the JSON file's map is validated by the same rules as ``PUT /schema-map`` and is in
force for the whole run (app.schema.active), so analysis, translation, the watched tables and the
target checks follow it as a run of the API would.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.schema.schema_map import SchemaMapError, default_schema_map, validate_schema_map


class SchemaMapFileError(ValueError):
    """The file cannot be used: unreadable, not JSON, or a map the API would refuse. Safe to print."""


def add_schema_map_argument(parser) -> None:
    parser.add_argument(
        "--schema-map", type=Path, metavar="FILE",
        help="JSON object of Oracle schema -> PostgreSQL schema, e.g. {\"legacy\": \"public\", \"hr\": "
             "\"hr_target\"}; default: the upload schema to public only")


def load_schema_map(path: Path | None) -> dict[str, str]:
    """The map in the file, validated; the default map without a file."""
    if path is None:
        return default_schema_map()
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise SchemaMapFileError(f"The schema map file {path} cannot be read ({type(exc).__name__}).") from None
    except ValueError:
        raise SchemaMapFileError(f"The schema map file {path} is not valid JSON.") from None
    try:
        return validate_schema_map(raw)
    except SchemaMapError as exc:
        raise SchemaMapFileError(f"The schema map in {path} was refused: " + " ".join(exc.problems)) from None
