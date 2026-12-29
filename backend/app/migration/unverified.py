"""Which objects an unread statement may have changed (30 Dec): none of them may end plain ``passed``.

oracle_parser lists every statement it did not read (``UnreadStatement``). Such a statement can change an
uploaded object: ALTER TABLE t ADD CONSTRAINT, CREATE UNIQUE INDEX ... ON t, DROP TRIGGER g. What PixelVyne checked
is then only the part of the definition it read, so the object ends ``passed_needs_review`` at best, and so does
what depends on it (pipeline.py). ``changed_by_unread`` sorts every unread statement into one of these:

* it changes no definition: rows, grants, comments, a statement that only creates something new (``_NO_CHANGE``);
* it changes the object it names. An object that is not in the upload changes nothing here, and a DROP that stands
  before the CREATE in the same file is only the usual clean-up;
* it can change anything (PL/SQL, a script, another schema, a word PixelVyne does not know): then every object of
  the upload needs the sign-off. Nothing is guessed: the whole upload is the affected scope;
* it changes one object, but PixelVyne cannot read which: the upload is refused.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping

from app.contracts import IRObject, MigrationInputError, ObjectType
from app.contracts.object_ids import make_object_id, normalize_identifier, parse_object_id
from app.contracts.statuses import SIGN_OFF

#: What the statement is (UnreadStatement.what) when it changes no definition of an uploaded object. Everything
#: that is not listed here, not even known, counts as a change.
_NO_CHANGE = re.compile(
    r"(?:INSERT|UPDATE|DELETE|MERGE|SELECT|WITH|\(|LOCK|EXPLAIN|TRUNCATE .*|COMMENT ON .*|GRANT|REVOKE|SET ROLE|COMMIT|ROLLBACK"
    r"|SAVEPOINT|SET TRANSACTION|SET CONSTRAINTS?|ANALYZE|AUDIT|NOAUDIT|PURGE|FLASHBACK"
    # only something new, or something that is no part of a table, view, sequence, routine or trigger
    r"|CREATE (?:TYPE(?: BODY)?|MATERIALIZED (?:VIEW(?: LOG)?|ZONEMAP)|(?:GLOBAL|PRIVATE) TEMPORARY TABLE"
    r"|(?:SHARDED|DUPLICATED|IMMUTABLE|BLOCKCHAIN|IMMUTABLE BLOCKCHAIN) TABLE|EDITIONING VIEW|(?:PUBLIC )?SYNONYM"
    r"|(?:PUBLIC |SHARED )*DATABASE LINK|DIRECTORY|CONTEXT|LIBRARY|JAVA|USER|ROLE|PROFILE|TABLESPACE|CLUSTER|OPERATOR"
    r"|INDEXTYPE|DIMENSION|SCHEMA|EDITION)"
    r"|(?:ALTER|DROP) (?:USER|ROLE|PROFILE|TABLESPACE|INDEX|DIRECTORY|CONTEXT|LIBRARY|JAVA|CLUSTER|OPERATOR|INDEXTYPE"
    r"|DIMENSION|MATERIALIZED VIEW|SYNONYM|PUBLIC SYNONYM|PUBLIC DATABASE|DATABASE LINK|TYPE(?: BODY)?)"
    # SQL*Plus commands that run nothing and change no text
    r"|VAR(?:IABLE)?|PRINT|SAVE|STORE|ED(?:IT)?|PASSWORD|DISC(?:ONNECT)?)\Z")
#: What changes the one object it names.
_CHANGES_ITS_TARGET = re.compile(
    r"(?:ALTER|DROP) (?:TABLE|VIEW|SEQUENCE|TRIGGER|FUNCTION|PROCEDURE|PACKAGE(?: BODY)?)|RENAME"
    r"|CREATE (?:(?:UNIQUE|BITMAP|MULTIVALUE) )?INDEX")
_NO_NEW_DEFINITION = re.compile(r"ALTER\s+\w+(?:\s+BODY)?\s+\S+\s+COMPILE(?![\w$#])", re.IGNORECASE)

Changes = dict[str, str]              # object_id -> the statements, in words


def changed_by_unread(unread: Iterable, objects: Iterable[IRObject], locations: Mapping) -> Changes:
    """{object_id: the unread statements that can change it}. Raises MigrationInputError when a statement
    changes one object and it cannot be told which."""
    from app.schema.schema_map import upload_schema

    uploaded = list(objects)
    objects = [o for o in uploaded if not o.package]
    named: dict[tuple[bool, str, str], str] = {}          # triggers have a namespace of their own
    for obj in objects:
        place = parse_object_id(obj.object_id)
        named[obj.type is ObjectType.TRIGGER, place.schema, normalize_identifier(obj.name)] = obj.object_id
    unread = list(unread)
    synonyms = any(u.what.endswith("SYNONYM") for u in unread)
    found: dict[str, list[str]] = defaultdict(list)
    everything: list[str] = []
    for u in unread:
        if (u.dash or u.skipped) and u.what in _SHOWS:      # listed for the line behind it, which it only takes in
            continue
        said = f"{u.what} ({u.file} line {u.lines[0]}" + (f" and {len(u.lines) - 1} more)" if len(u.lines) > 1 else ")")
        if not u.partly and (_NO_CHANGE.match(u.what) or _NO_NEW_DEFINITION.match(u.text)):
            continue
        if not u.partly and not _CHANGES_ITS_TARGET.fullmatch(u.what):
            everything.append(said)
            continue
        try:
            path = [normalize_identifier(n) for n in u.names]
        except ValueError:
            path = []
        if not path or len(path) > 2:
            raise MigrationInputError(f"{u.file} line {u.lines[0]}: {u.what} changes an object, but PixelVyne cannot read "
                                      "which one, so no result of this upload could be relied on. Nothing was migrated.")
        target = named.get((u.what.endswith("TRIGGER"), path[0] if len(path) > 1 else upload_schema(), path[-1]))
        if target is None:
            if synonyms:              # the name may stand for an uploaded object
                everything.append(said)
            continue
        start = locations.get(target)
        if u.what.startswith("DROP ") and start and start.file == u.file and u.lines[-1] < start.line:
            continue
        found[target].append(said)
        for member in uploaded:       # what changes a package changes its routines
            if member.package and make_object_id("package", member.package, schema=parse_object_id(member.object_id).schema) == target:
                found[member.object_id].append(said)
    if everything:
        for obj in uploaded:
            found[obj.object_id] += everything
    return {object_id: "; ".join(said[:3]) + (f"; and {len(said) - 3} more" if len(said) > 3 else "")
            for object_id, said in found.items()}


#: SQL*Plus commands that only show or format: listed only for the dash at their end.
_SHOWS = frozenset("REM REMARK PRO PROMPT SHO SHOW SPO SPOOL WHENEVER EXIT QUIT COL COLUMN CL CLEAR TTI TTITLE BTI BTITLE BRE "
                   "BREAK COMP COMPUTE PAU PAUSE TIMI TIMING DESC DESCRIBE SET".split())


def own_reason(changes: str, kind: str) -> str:
    return (f"{SIGN_OFF}PixelVyne did not read, or read only in part, what can change this {kind}: {changes}. Only the "
            "part of its definition that was read was checked, so it is not verified to match the Oracle definition")


def dependant_reason(roots: Iterable[str], changes: Mapping[str, str]) -> str:
    roots = sorted(roots)
    named = "; ".join(f"{r}, changed by {changes[r]}" for r in roots[:3])
    more = f"; and {len(roots) - 3} more" if len(roots) > 3 else ""
    return (f"{SIGN_OFF}it depends on what PixelVyne did not read completely, so its result was not checked "
            f"against the full Oracle definition: {named}{more}")
