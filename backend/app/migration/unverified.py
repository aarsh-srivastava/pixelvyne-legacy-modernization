"""Which objects an unread statement may have changed (30 Dec): none of them may end plain ``passed``.

oracle_parser lists every statement it did not read (``UnreadStatement``). Such a statement can change an
uploaded object: ALTER TABLE t ADD CONSTRAINT, CREATE UNIQUE INDEX ... ON t, DROP TRIGGER g. What PixelVyne checked
is then only the part of the definition it read, so the object ends ``passed_needs_review`` at best, and so does
what depends on it (pipeline.py). ``changed_by_unread`` sorts every unread statement into one of these:

* it changes no definition: rows, grants, comments, a statement that only creates something new (``_NO_CHANGE``), or
  a form of ALTER or CREATE INDEX that changes nothing PixelVyne migrates (``_HARMLESS_FORM``);
* it changes the object it names. An object that is not in the upload changes nothing here; but when only the schema
  is not in the upload, the object of that name may be meant. A DROP that certainly runs before the CREATE is only the
  usual clean-up (``_Order``);
* it can change anything (PL/SQL, a script, another schema, a word PixelVyne does not know): then every object of
  the upload needs the sign-off. Nothing is guessed: the whole upload is the affected scope;
* it changes one object, but PixelVyne cannot read which: the upload is refused.

A foreign key in such a statement also concerns the table it references: Oracle can refuse, or carry on, a delete there.
``later_keys`` gives those keys to table_reach, which links the code that deletes to the table that holds the key.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping

from app.contracts import IRObject, MigrationInputError, ObjectType
from app.contracts.object_ids import make_object_id, normalize_identifier, parse_object_id
from app.contracts.statuses import SIGN_OFF
from app.migration.table_reach import LaterKey, written_keys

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
    r"|(?:ALTER|DROP) (?:USER|ROLE|PROFILE|TABLESPACE|DIRECTORY|CONTEXT|LIBRARY|JAVA|CLUSTER|OPERATOR|INDEXTYPE"
    r"|DIMENSION|MATERIALIZED VIEW|SYNONYM|PUBLIC SYNONYM|PUBLIC DATABASE|DATABASE LINK|TYPE(?: BODY)?)"
    # SQL*Plus commands that run nothing and change no text
    r"|VAR(?:IABLE)?|PRINT|SAVE|STORE|ED(?:IT)?|PASSWORD|DISC(?:ONNECT)?)\Z")
#: What changes the one object it names.
_CHANGES_ITS_TARGET = re.compile(
    r"(?:ALTER|DROP) (?:TABLE|VIEW|SEQUENCE|TRIGGER|FUNCTION|PROCEDURE|PACKAGE(?: BODY)?)|RENAME"
    r"|CREATE (?:(?:UNIQUE|BITMAP|MULTIVALUE) )?INDEX")
_NAME = r'(?:"[^"]+"|[\w$#]+)'
_PATH = rf"{_NAME}(?:\s*\.\s*{_NAME})*"
_END = r"\s*;?\s*\Z"
_SETTING = (r"(?:NLS_(?:DATE_FORMAT|DATE_LANGUAGE|TIMESTAMP_FORMAT|TIMESTAMP_TZ_FORMAT|NUMERIC_CHARACTERS|LANGUAGE|TERRITORY"
            r"|CURRENCY|ISO_CURRENCY|DUAL_CURRENCY|CALENDAR)|EVENTS?|TIME_ZONE|DDL_LOCK_TIMEOUT|SQL_TRACE|TRACEFILE_IDENTIFIER"
            r"|TIMED_STATISTICS|STATISTICS_LEVEL|RECYCLEBIN)")
#: Whole statements that change nothing PixelVyne migrates. A setting that is not here (CURRENT_SCHEMA, PLSQL_CCFLAGS,
#: NLS_LENGTH_SEMANTICS) can change what later statements define, and an index on an expression can refuse a row.
_HARMLESS_FORM = re.compile(
    rf"\s*(?:ALTER\s+\w+(?:\s+BODY)?\s*{_PATH}\s*COMPILE(?:\s+(?:DEBUG|PACKAGE|BODY|SPECIFICATION|REUSE\s+SETTINGS))*"
    rf"|ALTER\s+TABLE\s*{_PATH}\s*RENAME\s+CONSTRAINT\s*{_NAME}\s*TO\s*{_NAME}"
    rf"|ALTER\s+SESSION\s+SET(?:\s+{_SETTING}\s*=?\s*(?:'[^']*'|[\w$#.]+))+"
    r"|ALTER\s+SESSION\s+(?:ENABLE|DISABLE|FORCE)\s+PARALLEL\s+(?:DML|DDL|QUERY)(?:\s+PARALLEL\s+\d+)?"
    rf"|CREATE\s+INDEX\s*(?:IF\s+NOT\s+EXISTS\s*)?{_PATH}\s*ON\s*{_PATH}\s*{_NAME}?\s*"
    rf"\(\s*{_NAME}(?:\s+(?:ASC|DESC))?(?:\s*,\s*{_NAME}(?:\s+(?:ASC|DESC))?)*\s*\)(?!.*(?<![\w$#])INDEXTYPE(?![\w$#])).*?"
    rf"|(?:ALTER\s+INDEX\s*{_PATH}(?!.*(?<![\w$#])(?:UNUSABLE|DISABLE|RENAME)(?![\w$#])).*?)){_END}",
    re.IGNORECASE | re.DOTALL)
_ENABLES_TRIGGER = re.compile(rf"\s*ALTER\s+TRIGGER\s*{_PATH}\s*ENABLE{_END}", re.IGNORECASE)
_DISABLED = re.compile(r"(?<![\w$#])DISABLE(?![\w$#])", re.IGNORECASE)
_INDEX = re.compile(rf"(?:ALTER|DROP)\s+INDEX\s*(?:IF\s+EXISTS\s*)?({_PATH})", re.IGNORECASE)
_INDEX_ON = re.compile(rf"(?<![\w$#])INDEX\s*(?:IF\s+NOT\s+EXISTS\s*)?({_PATH})\s*ON\s*({_PATH})", re.IGNORECASE)
_RUNS = re.compile(r"(?P<how>@@?|STA(?:RT)?\s)\s*(?P<path>[\w$#./\\-]+)[ \t]*;?\s*\Z", re.IGNORECASE)

Changes = dict[str, str]              # object_id -> the statements, in words


def _parts(names: Iterable[str]) -> list[str] | None:
    """The name's parts as ids hold them; None for one no id can hold: the upload has no such object (the parser
    refuses it)."""
    try:
        return [normalize_identifier(n) for n in names]
    except ValueError:
        return None


def _split(path: str) -> list[str]:
    return re.findall(_NAME, path)


class _Names:
    """The uploaded objects by name. Triggers have a namespace of their own."""

    def __init__(self, objects: Iterable[IRObject]):
        self.ids: dict[tuple[bool, str], dict[str, str]] = defaultdict(dict)      # (trigger, name) -> {schema: id}
        self.schemas: set[str] = set()
        for obj in objects:
            schema = parse_object_id(obj.object_id).schema
            self.ids[obj.type is ObjectType.TRIGGER, normalize_identifier(obj.name)][schema] = obj.object_id
            self.schemas.add(schema)

    def meant(self, path: list[str], own: str, trigger: bool = False) -> list[str]:
        """What a name with one or two parts can mean. A schema that the upload does not have may stand for one it
        has, and a name without a schema may too when ``own`` has no such object."""
        places = self.ids.get((trigger, path[-1]), {})
        schema = path[0] if len(path) > 1 else own
        if schema in places:
            return [places[schema]]
        return [] if len(path) > 1 and schema in self.schemas else sorted(places.values())


class _Order:
    """What certainly runs before what: earlier in one file; when every script of the upload that runs the first file
    runs the other one after it; or, when no script runs either, by the numbers that both files of one folder start
    with (00_drop, 01_tables), if tools that sort by name keep that order (not 9_drop, 10_tables)."""

    def __init__(self, unread: list, files: set[str]):
        self.files, self.runs = files, defaultdict(list)                  # script -> the files it runs, in order
        for u in unread:
            if name := self.runs_file(u):
                self.runs[u.file].append(name)

    def runs_file(self, u) -> str | None:
        """The file of the upload that an @, @@ or START runs, without parameters; else None."""
        found = _RUNS.match(u.code.strip()) if not (u.dash or u.skipped) else None
        if not found:
            return None
        path = found["path"].replace("\\", "/")
        path = path if "." in posixpath.basename(path) else path + ".sql"
        places = [posixpath.normpath(posixpath.join(posixpath.dirname(u.file), path))]
        if found["how"] != "@@":                                  # from the folder the tool was started in
            places.append(posixpath.normpath(path))
        found_here = {p for p in places if p in self.files}
        return found_here.pop() if len(found_here) == 1 else None

    def before(self, u, start) -> bool:
        if u.file == start.file:
            return u.lines[-1] < start.line
        callers = [run for run in self.runs.values() if u.file in run]
        if callers:
            return all(start.file in run and max(i for i, f in enumerate(run) if f == u.file) < run.index(start.file)
                       for run in callers)
        if posixpath.dirname(u.file) != posixpath.dirname(start.file) or any(start.file in run for run in self.runs.values()):
            return False
        numbers = [re.match(r"\d+", posixpath.basename(f)) for f in (u.file, start.file)]
        if not all(numbers):
            return False
        first, then = (n.group() for n in numbers)
        return int(first) < int(then) and first < then and not then.startswith(first)


def _indexed(u, unread: list, objects: list[IRObject]) -> list[str]:
    """The table, as written, of the index that a DROP INDEX or ALTER INDEX names, if the upload creates it and it
    can refuse a row."""
    match = _INDEX.match(u.code.strip())
    name = _parts(_split(match.group(1))) if match else None
    if not name:
        return []
    codes = [other.code for other in unread if not _HARMLESS_FORM.match(other.code)]
    codes += [o.source_code for o in objects if o.type is ObjectType.TABLE]
    return [table for code in codes for index, table in _INDEX_ON.findall(code) if (_parts(_split(index)) or [""])[-1] == name[-1]]


def changed_by_unread(unread: Iterable, objects: Iterable[IRObject], locations: Mapping,
                      reenabled: frozenset[str] = frozenset()) -> Changes:
    """{object_id: the unread statements that can change it}. Raises MigrationInputError when a statement
    changes one object and it cannot be told which. ``reenabled``: the triggers enabled only because a later
    ENABLE undoes a DISABLE, whose source no longer says DISABLE (trigger_state.with_state)."""
    from app.schema.schema_map import upload_schema

    uploaded, unread = list(objects), list(unread)
    names = _Names(o for o in uploaded if not o.package)
    source = {o.object_id: o.source_code for o in uploaded}
    order = _Order(unread, {u.file for u in unread} | {place.file for place in locations.values()})
    synonyms = any(u.what.endswith("SYNONYM") for u in unread)
    found: dict[str, list[str]] = defaultdict(list)
    everything: list[str] = []
    for u in unread:
        if (u.dash or u.skipped) and u.what in _SHOWS:      # listed for the line behind it, which it only takes in
            continue
        if not u.partly and (_NO_CHANGE.match(u.what) or _HARMLESS_FORM.match(u.code) or order.runs_file(u)):
            continue
        said = _said(u)
        if u.what in ("DROP INDEX", "ALTER INDEX"):
            paths = [_split(table) for table in _indexed(u, unread, uploaded)]
        elif u.partly or _CHANGES_ITS_TARGET.fullmatch(u.what):
            paths = [list(u.names)]
            if not 0 < len(u.names) < 3:
                raise MigrationInputError(f"{u.file} line {u.lines[0]}: {u.what} changes an object, but PixelVyne cannot read "
                                          "which one, so no result of this upload could be relied on. Nothing was migrated.")
        else:
            everything.append(said)
            continue
        targets = {target for path in paths if (parts := _parts(path))
                   for target in names.meant(parts[-2:], upload_schema(), u.what.endswith("TRIGGER"))}
        if not targets and synonyms and u.what not in ("DROP INDEX", "ALTER INDEX"):      # it may stand for an uploaded object
            everything.append(said)
        for target in sorted(targets):
            start = locations.get(target)
            if u.what.startswith("DROP ") and u.what != "DROP INDEX" and start and order.before(u, start):
                continue
            if _ENABLES_TRIGGER.match(u.code) and target not in reenabled and not _DISABLED.search(source[target]):
                continue
            found[target].append(said)
            for member in uploaded:       # what changes a package changes its routines
                if member.package and make_object_id(
                        "package", member.package, schema=parse_object_id(member.object_id).schema) == target:
                    found[member.object_id].append(said)
    if everything:
        for obj in uploaded:
            found[obj.object_id] += everything
    return {object_id: _joined(said) for object_id, said in found.items()}


def later_keys(unread: Iterable, objects: Iterable[IRObject]) -> tuple[tuple[LaterKey, str], ...]:
    """The foreign keys to uploaded tables in statements that nobody read, each with its statement in words."""
    from app.schema.schema_map import upload_schema

    names, found = _Names(o for o in objects if o.type is ObjectType.TABLE), []
    for u in unread:
        if not u.partly and not re.match(r"(?:ALTER|CREATE)(?![\w$#])", u.what):
            continue
        own = _parts(u.names) or []
        holders = names.meant(own[-2:], upload_schema()) if own else []
        schema = own[-2] if len(own) > 1 else upload_schema()
        for key in written_keys(u.code):
            path = _parts(_split(key.target))
            for parent in names.meant(path[-2:], schema) if path else ():
                for holder in holders or ["table:" + ".".join([schema, *own[-1:]])]:
                    found.append((LaterKey(holder, parent, key), _said(u)))
    return tuple(found)


def _said(u) -> str:
    return f"{u.what} ({u.file} line {u.lines[0]}" + (f" and {len(u.lines) - 1} more)" if len(u.lines) > 1 else ")")


def _joined(said: list[str]) -> str:
    return "; ".join(said[:3]) + (f"; and {len(said) - 3} more" if len(said) > 3 else "")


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
