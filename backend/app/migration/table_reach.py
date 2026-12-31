"""What reaches a table without the dependency graph showing it (independent review of PR 58, 28 Dec).

The parser links an object to the tables it names in FROM, JOIN, INSERT INTO, UPDATE, DELETE FROM and MERGE
INTO. That is not all it relies on. ``with_unseen_uses`` adds, for deciding what a table set aside blocks:

* a parameter, variable or type declared ``emp.sal%TYPE`` or ``emp%ROWTYPE``;
* a routine or trigger that deletes from a table, or changes a key, that another table's foreign key
  references: Oracle then deletes, clears or refuses because of the referencing rows, through any number of
  ON DELETE CASCADE tables, and may fire their triggers;
* the same through a view, and ``DELETE emp`` without FROM;
* a table named anywhere in a FROM clause (after a comma, in brackets, in ONLY or TABLE, in any join), in
  MERGE and in INSERT ALL, also where a name touches the word before it: ``FROM"EMP"``, ``FROM/*c*/emp``;
* a package's own declarations and initialisation, with the routines they call: every member relies on them.

A FROM clause is not parsed form by form: every name in it that is an uploaded table counts, except where
Oracle allows an alias or a column only: after a table's name, in a join's ON or USING, and in a subquery
outside its own FROM. So a form nobody listed blocks a routine too much, never too little.

The parser removes comments without leaving a space, so ``d/*c*/ual`` reaches this module as ``dual``. Code that
holds such a word (``joined_words``) is read wider: a keyword or a table's name inside a word counts, and so
does a column named like a table. All other code is read as it is written: ``dual`` is not a table d.

The graph it returns serves blocking, and the conversion order, since a failed object can stop only what comes
after it. Impact analysis and tickets keep the parser's graph, and DEPENDS_ON is unchanged. When a statement
cannot be told for sure the use is assumed: at worst a routine waits for a person. SQL run from text is not
read here (features.py sends it to review).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace

from app.contracts import IRObject, ObjectType
from app.contracts.object_ids import IDENTIFIER_PATTERN, make_unresolved_id, parse_object_id
from app.migration.table_constraints import Constraint, statements
from app.parsers.dependency_analyzer import DependencyGraph, Link

_ID = r'(?:"[^"]+"|[\w$#]+)'
_QUALIFIED = rf"{_ID}(?:\s*\.\s*{_ID})?"
_FOREIGN_KEY = re.compile(rf"REFERENCES\s*({_QUALIFIED})\s*(?:\(([^()]*)\))?", re.I)
_KEY_COLUMNS = re.compile(r"\bFOREIGN\s+KEY\s*\(([^()]*)\)", re.I)
_PRIMARY_KEY = re.compile(r"\bPRIMARY\s+KEY\b\s*(?:\(([^()]*)\))?", re.I)
_ANCHOR = re.compile(rf"((?:(?<![\w$#.])[\w$#]+|(?<!\.)\"[^\"]+\")(?:\s*\.\s*{_ID}){{0,2}})\s*%\s*(ROW)?TYPE\b", re.I)
_DML = re.compile(rf"(?<![\w$#.\"])(?:(DELETE)(?:\s*FROM\b)?|(UPDATE)|(INSERT)\s+INTO|(MERGE)\s+INTO)\s*"
                  rf"(?:(?:ONLY|TABLE|THE|LATERAL)\s*(?=\())?(\(|(?:(?<=[\s(])|(?=\")){_QUALIFIED})", re.I)
_INSERT_ALL = re.compile(r"\bINSERT\s+(?:ALL|FIRST)\b([^;]*)", re.I)
_FROM = re.compile(r"\bFROM\b", re.I)
_FROM_ENDS = re.compile(r"\s*(?:(?:WHERE|HAVING|UNION|MINUS|INTERSECT|EXCEPT)\b|(?:GROUP|ORDER|CONNECT)\s+(?:SIBLINGS\s+)?BY\b"
                        r"|START\s+WITH\b)", re.I)
#: A dotted name, or one of the characters that decide where a table name can stand.
_TOKEN = re.compile(rf"({_ID}(?:\s*\.\s*{_ID})*)|([(),;])|([^\s\w$#\"(),;]+)")
_CTE = re.compile(rf"({_ID})\s*(?:\([^()]*\)\s*)?AS\s*\(", re.I)
_WORD = re.compile(r'"[^"]*"|[\w$#]+')
#: Words that can end up joined to a name when the parser removes the comment between them (FROM/*c*/emp).
_KEYWORDS = frozenset(
    "FROM JOIN INTO UPDATE USING ONLY DELETE INSERT MERGE TABLE LATERAL APPLY ON WHERE SET VALUES SELECT INNER LEFT "
    "RIGHT FULL OUTER CROSS NATURAL PARTITION SUBPARTITION SAMPLE UNION MINUS INTERSECT GROUP ORDER CONNECT START WHEN "
    "THEN BEGIN LOOP ELSE RETURN IS AS IN OUT NOCOPY OF ALL FIRST BY".split())
#: After one of these a table name can stand; after any other word only an alias can.
_BEFORE_A_TABLE = frozenset("FROM JOIN APPLY ONLY TABLE LATERAL THE USING INTO".split())
_NEW_VALUE = re.compile(rf":\s*{_ID}\s*\.\s*({_ID})\s*:=", re.I)     # :NEW, or its REFERENCING alias
_NEW_INTO = re.compile(r"\bINTO\b([^;]*?)\bFROM\b", re.I)
_MEMBER_HEADING = re.compile(r"\b(?:FUNCTION|PROCEDURE)\b[^;]*;", re.I)


@dataclass(frozen=True, slots=True)
class ForeignKey:
    """One foreign key as a CREATE TABLE writes it. Empty ``ref_columns``: the referenced primary key."""

    columns: tuple[str, ...]
    target: str                     # as written, spaces around its parts removed
    ref_columns: tuple[str, ...]
    on_delete: str                  # "cascade" | "set_null" | "no_action"


@dataclass(frozen=True, slots=True)
class LaterKey:
    """A foreign key that an unread statement gives ``table`` (an id, uploaded or not), to the uploaded ``parent``."""

    table: str
    parent: str
    key: ForeignKey


def _masked(source: str, names: frozenset[str] = frozenset(), joined: bool = True,
            written: dict[str, str] | None = None) -> str:
    """``source`` without strings and comments, made safe to read: quoted names hold only name characters,
    and, given ``names``, a keyword joined to another or to one of them is set apart again. Unless words were
    ``joined`` by a removed comment, only a number can touch the keyword after it (1FROM). Given ``written``,
    a quoted name that no id can hold ("MY DEPT") becomes "$0", "$1", ... and is kept there as written."""
    from app.parsers.oracle_parser import _blank_strings

    def safe(match: re.Match) -> str:
        name = match.group(1)
        if written is None or IDENTIFIER_PATTERN.match(name.lower()):
            return f'"{_name_characters(name)}"'
        written[f"${len(written)}"] = name
        return f'"${len(written) - 1}"'

    code = re.sub(r'"([^"]+)"', safe, re.sub(r"'[^']*'", "''", _blank_strings(source)))
    if not names:
        return code
    seen: dict[str, str] = {}

    def apart(match: re.Match) -> str:
        word = match.group(0)
        if word[0] == '"' or not (joined or word[0].isdigit()):
            return word
        if word not in seen:
            seen[word] = " ".join(_set_apart(word, names) or [word])
        return seen[word]

    return _WORD.sub(apart, code)


def _name_characters(name: str) -> str:
    return re.sub(r"[^\w$#]", "_", name)


def _set_apart(word: str, names: frozenset[str]) -> list[str] | None:
    """FROMemp -> FROM emp, DELETEFROM -> DELETE FROM, 1FROM -> 1 FROM, eJOINemp -> e JOIN emp; None when
    ``word`` is no such pair. One of ``names`` is never split (a column asset is not AS SET)."""
    def split(text: str) -> list[str] | None:
        if not text:
            return []
        if text.lower() in names or text.upper() in _KEYWORDS:
            return [text]
        for size in range(2, min(len(text), 13)):
            if text[:size].upper() in _KEYWORDS and (rest := split(text[size:])) is not None:
                return [text[:size], *rest]
            if text[-size:].upper() in _KEYWORDS and text[:-size].lower() in names:
                return [text[:-size], text[-size:]]
        return None

    if (parts := split(word)) is not None:
        return parts
    found = re.fullmatch(r"(.*[^\W_])(FROM|JOIN)(.*)", word, re.I)
    if found and (not found.group(3) or found.group(3).lower() in names):
        return [part for part in found.groups() if part]
    return None


def _fold(name: str) -> str:
    """A column name as ids fold it; unlike an object's, any quoted text is allowed."""
    return name.strip().strip('"').lower()


def _columns(text: str | None) -> tuple[str, ...]:
    return tuple(_fold(c) for c in (text or "").split(",") if c.strip())


def _items(source: str) -> list[str]:
    """A CREATE TABLE's columns and constraints, one text each."""
    from app.parsers.oracle_parser import _column_block

    return _column_block(source.replace("\n", " ")).split("\n")


def _first_name(item: str) -> tuple[str, ...]:
    found = re.match(rf"\s*({_ID})", item)
    return _columns(found.group(1)) if found else ()


def _part_of_a_name(item: str, match: re.Match) -> bool:
    """Whether REFERENCES is only how a name starts (a column references_id), not the keyword with the comment
    after it removed (REFERENCES/*c*/dept reads REFERENCESdept)."""
    if match.start(1) != match.start() + len("REFERENCES") or match.group(1)[0] == '"':
        return False
    before = item[:match.start()].rstrip('"').upper()
    return not before.strip() or before.count("(") > before.count(")") or before.split()[-1] == "CONSTRAINT"


def foreign_keys(table: IRObject) -> list[ForeignKey]:
    """Every foreign key of the CREATE TABLE, named or not, and of the ALTER TABLE statements the parser added to it."""
    return keys_of(table.source_code)


def keys_of(source: str) -> list[ForeignKey]:
    """``foreign_keys``, of a table's source."""
    found, written = [], {}
    code = _masked(source, written=written)

    def columns(text: str | None) -> tuple[str, ...]:
        return tuple(_name_characters(written.get(c, c)).lower() for c in _columns(text))

    for item in _items(code):
        matches = [m for m in _FOREIGN_KEY.finditer(item) if not _part_of_a_name(item, m)]
        for match, following in zip(matches, [*matches[1:], None]):
            listed = _KEY_COLUMNS.search(item)
            options = re.sub(r"\s+", "", item[match.end():following.start() if following else None]).upper()
            on_delete = ("cascade" if "ONDELETECASCADE" in options
                         else "set_null" if "ONDELETESETNULL" in options else "no_action")
            target = re.sub(r'"(\$\d+)"', lambda m: f'"{written[m.group(1)]}"', re.sub(r"\s+", "", match.group(1)))
            found.append(ForeignKey(columns(listed.group(1) if listed else ",".join(_first_name(item))),
                                    target, columns(match.group(2)), on_delete))
    for key in _added(source, "foreign"):
        found.append(ForeignKey(tuple(_name_characters(_fold(c)) for c in key.columns), ".".join(key.target),
                                tuple(_name_characters(_fold(c)) for c in key.ref_columns), key.on_delete))
    return found


def written_keys(code: str) -> list[ForeignKey]:
    """Every REFERENCES in the code of an unread statement. Its own columns are not told: any may be meant."""
    matches = list(_FOREIGN_KEY.finditer(code))
    found = []
    for match, following in zip(matches, [*matches[1:], None]):
        options = re.sub(r"\s+", "", code[match.end():following.start() if following else None]).upper()
        on_delete = ("cascade" if "ONDELETECASCADE" in options else "set_null" if "ONDELETESETNULL" in options else "no_action")
        found.append(ForeignKey((), match.group(1), _columns(match.group(2)), on_delete))
    return found


def _added(source: str, kind: str) -> list[Constraint]:
    """The constraints of one kind that ALTER TABLE statements give the table."""
    if not re.search(r"\bALTER\b", source, re.I):
        return []
    return [c for s in statements(source) if s.kind == "alter" for c in s.constraints if c.kind == kind]


def key_target(table: IRObject, key: ForeignKey) -> str | None:
    """The id in ``table.depends_on`` (or the table itself) that the parser resolved the key's target to. When
    another key folds to the same name ("Hr".dept beside hr.dept), the quoted one is the unresolved one."""
    from app.parsers.oracle_parser import _normalized, split_reference

    try:
        unresolved = make_unresolved_id(_normalized(split_reference(key.target)),
                                        default_schema=parse_object_id(table.object_id).schema)
    except ValueError:                                 # a name no id can hold: the parser linked nothing
        return None
    name = unresolved.split(":", 1)[1]
    candidates = [f"table:{name}", f"view:{name}", unresolved]
    if quoted_target(key):
        candidates = [unresolved, *candidates]
    return next((i for i in candidates if i in (*table.depends_on, table.object_id)), None)


def quoted_target(key: ForeignKey) -> bool:
    """Whether the key names its table, or the table's schema, with a quoted name that is not the plain,
    upper-case one: case-sensitive ("Dept"), or one no id can hold ("MY DEPT")."""
    from app.parsers.oracle_parser import split_reference
    from app.schema.schema_map import quoted_lookalike

    return any(quoted_lookalike(part) or not nameable(part) for part in split_reference(key.target))


def nameable(part: str) -> bool:
    """Whether an object id can hold this part of a name."""
    return IDENTIFIER_PATTERN.match((part[1:-1] if part[:1] == '"' else part).lower()) is not None


def possible_targets(table: IRObject, key: ForeignKey) -> tuple[str, ...]:
    """The two tables that REFERENCES dept, without a schema, may mean in a table of another schema than the
    upload's: that schema's dept and the upload schema's, as ``schema.name``; () for a key that can be told.
    Oracle's own answer is not verified here, so none is assumed (approved rule, 28 Dec)."""
    from app.parsers.oracle_parser import split_reference
    from app.schema.schema_map import upload_schema

    own = parse_object_id(table.object_id).schema
    name = split_reference(key.target)
    if len(name) != 1 or own == upload_schema():
        return ()
    shown = name[0] if quoted_target(key) else _fold(name[0])
    return (f"{own}.{shown}", f"{upload_schema()}.{shown}")


def key_targets(tables: Iterable[IRObject]) -> dict[str, frozenset[str]]:
    """{table id: the ids its foreign keys reference}."""
    return {t.object_id: frozenset(i for key in foreign_keys(t) if (i := key_target(t, key))) for t in tables}


def _primary_key(table: IRObject) -> tuple[str, ...]:
    for item in _items(_masked(table.source_code)):
        if match := _PRIMARY_KEY.search(item):
            return _columns(match.group(1)) or _first_name(item)
    return next((tuple(map(_fold, key.columns)) for key in _added(table.source_code, "primary")), ())


@dataclass(frozen=True, slots=True)
class _Change:
    """A row change: ``columns`` for an update, None when they cannot be told (any column)."""

    target: str
    event: str                      # "delete" | "update" | "insert"
    columns: frozenset[str] | None = None


def _set_columns(clause: str) -> frozenset[str] | None:
    """The columns a SET clause assigns; None when it cannot be told (SET ROW = record)."""
    flat = clause
    while (shorter := re.sub(r"\([^()]*\)(?!\s*=)", " ", flat)) != flat:       # values and subqueries
        flat = shorter
    flat = re.split(r"\b(?:WHERE|RETURNING|DELETE|LOG\s+ERRORS|WHEN\s+(?:NOT\s+)?MATCHED)\b", flat, maxsplit=1, flags=re.I)[0]
    names = [n for m in re.finditer(r"\(([^()]*)\)\s*=", flat) for n in m.group(1).split(",")]
    names += re.findall(rf"({_ID})\s*=", flat)
    columns = frozenset(_fold(n.split(".")[-1]) for n in names if n.strip())
    return None if not columns or "row" in columns else columns


def _changes(code: str, find, joined: bool = True) -> list[_Change]:
    """What the statements of ``code`` (masked) change. ``find`` turns a name as written into the ids it may
    be. DELETE (SELECT ...) and UPDATE (SELECT ...) change one of the tables they name: any may be it. With
    words ``joined`` by a removed comment, any name in the statement may be."""
    found = []
    for match in _DML.finditer(code):
        delete, update, insert, merge, name = match.groups()
        # as long as the statement: DML ends at its semicolon, and a SELECT never holds another one
        end = code.find(";", match.end())
        rest = code[match.end():end if end >= 0 else len(code)]
        if name == "(":
            if joined or not re.match(r"[\s(]*(?:SELECT|WITH)\b", rest, re.I):
                named = [token.group(1) for token in _TOKEN.finditer(rest) if token.group(1)]
            else:
                named = [written for written, _ in _named_in_from(rest, joined)]
            targets = {i for written in named for i in find(written)}
        else:
            targets = find(name)
        assigns = re.search(r"\bSET\b(.*)", rest, re.I | re.S)
        for target in sorted(targets):
            if delete or (merge and re.search(r"\bDELETE\b", rest, re.I)):
                found.append(_Change(target, "delete"))
            if update or (merge and re.search(r"\bUPDATE\b", rest, re.I)):
                found.append(_Change(target, "update", _set_columns(assigns.group(1)) if assigns else None))
            if insert or merge:
                found.append(_Change(target, "insert"))
    return found


def _named_in_from(code: str, joined: bool = True) -> list[tuple[str, bool]]:
    """(name, first) for each name in a FROM clause of ``code`` (masked), or between MERGE INTO and ON, that
    is not plainly an alias or a column. The clause runs to its WHERE, GROUP BY, ... or closing bracket;
    what is inside brackets belongs to it. ``first``: a table must stand there. With words ``joined`` by a
    removed comment a column counts too: the FROM or JOIN that says which is which may be hidden in a word."""
    names = []
    starts = [(m.end(), "FROM") for m in _FROM.finditer(code)]
    merges = {m.end() for m in re.finditer(r"\bMERGE\s+INTO\b", code, re.I)}
    starts += [(end, "INTO") for end in merges]
    for start, before in starts:
        depth, listed = 0, [True]                      # listed: is this bracket part of the list of tables?
        columns = [""]                                 # why this bracket now holds columns only, if it does
        for token in _TOKEN.finditer(code, start):
            name, mark, _ = token.groups()
            if before == "ON" and depth == 0 and start in merges:
                break
            if mark == ";" or (mark == ")" and depth == 0) or (depth == 0 and _FROM_ENDS.match(code, token.start())):
                break
            if mark == "(":
                depth += 1
                columns.append("outer" if columns[-1] or (before == "USING" and start not in merges) else "")
                listed.append(listed[-1] and before != "USING" and before in _BEFORE_A_TABLE | {",", "("})
            elif mark == ")":
                depth -= 1
                listed.pop()
                columns.pop()
            elif name:
                word = name.upper()
                if word in ("SELECT", "WITH"):
                    listed[-1] = False                 # a subquery: its own FROM lists its tables
                    columns[-1] = "subquery"
                elif word == "ON" and listed[-1] and not columns[-1]:
                    columns[-1] = "on"                 # to the next comma or join
                elif word in ("JOIN", "APPLY") and columns[-1] == "on":
                    columns[-1] = ""
                elif columns[-1] and not joined:
                    pass
                elif before in _KEYWORDS | {",", "(", "="}:       # anything else before it: an alias
                    names.append((name, listed[-1] and before in _BEFORE_A_TABLE | {",", "("}))
                before = word if word in _KEYWORDS else "a name"
                continue
            elif mark == "," and columns[-1] == "on":
                columns[-1] = ""
            before = mark or "="
    return names


def _new_values(code: str) -> frozenset[str]:
    """The columns a trigger sets itself: :NEW.id := ... or SELECT ... INTO :NEW.id."""
    names = _NEW_VALUE.findall(code)
    for into in _NEW_INTO.findall(code):
        names += re.findall(rf":\s*NEW\s*\.\s*({_ID})", into, re.I)
    return frozenset(_fold(n) for n in names)


def _package_code(package: IRObject, members: list[IRObject], names: frozenset[str], joined: bool) -> str:
    """A package's masked code outside its members: declarations, types, cursors and initialisation."""
    code = package.source_code
    for member in members:
        code = code.replace(member.source_code.strip(), " ")
    return _MEMBER_HEADING.sub(" ", _masked(code, names, joined))


def with_unseen_uses(objects: Iterable[IRObject], graph: DependencyGraph,
                     joined_words: frozenset[str] | None = None, later_keys: Iterable[LaterKey] = ()) -> DependencyGraph:
    """``graph`` with a link for each use described in the module docstring. ``joined_words``: the parser's
    list of words that removing a comment made; None (not known) reads all code as if it held one. ``later_keys``:
    foreign keys of statements that nobody read (unverified.py); the table that holds one may be in no file."""
    from app.parsers.dependency_analyzer import _place
    from app.parsers.oracle_parser import _raw_table_references

    objects = list(objects)
    by_id = {o.object_id: o for o in objects}
    relations = {(ref.schema, ref.name): i for i, o in by_id.items() if o.type in (ObjectType.TABLE, ObjectType.VIEW)
                 for ref in [parse_object_id(i)]}
    def placer(obj: IRObject):
        own = parse_object_id(obj.object_id).schema

        def place(name: str) -> str | None:
            try:
                return relations.get(_place(re.sub(r'("[^"]*")|\s+', lambda m: m.group(1) or "", name), own))
            except ValueError:                         # a name no id can hold is no uploaded object
                return None
        return place

    tables = [o for o in objects if o.type is ObjectType.TABLE]
    primary = {t.object_id: _primary_key(t) for t in tables}
    children: dict[str, list[tuple[str, ForeignKey, frozenset[str]]]] = defaultdict(list)
    for table in tables:
        for key in foreign_keys(table):
            # a key the parser did not read (REFERENCES"LONE") still ties the two tables together here, and one
            # that may mean either of two tables ties its table to both; "Dept" is never dept
            parents = {key_target(table, key) or (None if quoted_target(key) else placer(table)(key.target))}
            parents |= {f"table:{name}" for name in possible_targets(table, key)}
            for parent in parents & primary.keys():
                children[parent].append((table.object_id, key, frozenset(key.ref_columns or primary[parent])))
    for later in later_keys:
        if later.parent in primary:
            children[later.parent].append((later.table, later.key, frozenset(later.key.ref_columns or primary[later.parent])))
    triggers: dict[str, list[IRObject]] = defaultdict(list)
    for obj in objects:
        if obj.trigger is not None:
            triggers[obj.trigger.table].append(obj)

    def fired(change: _Change) -> list[str]:
        return [t.object_id for t in triggers[change.target] if change.event in t.trigger.events
                and (change.event != "update" or not t.trigger.update_columns or change.columns is None
                     or change.columns & {_fold(c) for c in t.trigger.update_columns})]

    shown: dict[str, set[str]] = {}

    def under(view: IRObject) -> set[str]:
        """What a view shows rows of: also a table after a comma, which the parser does not link (FROM a, b)."""
        if view.object_id not in shown:
            shown[view.object_id] = set()              # a view is no part of itself
            joined = has_joined(view)
            found, _ = uses(view, _masked(view.source_code, names, joined), joined)
            shown[view.object_id] = {i for i in found.union(view.depends_on) if i in by_id and i != view.object_id
                                     and i.startswith(("table:", "view:"))}
        return shown[view.object_id]

    def reached(change: _Change) -> set[str]:
        """The tables whose rows the change can touch or be refused by, and the triggers it fires there."""
        result, queue, seen = set(), [change], set()
        while queue:
            now = queue.pop()
            if now in seen:
                continue
            seen.add(now)
            obj = by_id[now.target]
            if now is not change:
                result.update([now.target, *fired(now)])
            if obj.type is ObjectType.VIEW:            # the rows are its tables'; which columns is not told
                queue += [_Change(d, now.event) for d in sorted(under(obj))]
            if now.event == "insert":
                continue
            for child, key, columns in children[now.target]:
                if now.event == "update":
                    if now.columns is None or not columns or now.columns & columns:
                        result.add(child)              # Oracle has no ON UPDATE action: it refuses
                    continue
                result.add(child)
                if child not in by_id:                 # it is in no file: what it does in turn is not known
                    continue
                if key.on_delete == "cascade":
                    queue.append(_Change(child, "delete"))
                elif key.on_delete == "set_null":
                    queue.append(_Change(child, "update", frozenset(key.columns) or None))
        return result

    def has_joined(obj: IRObject) -> bool:
        return joined_words is None or any(w.lower() in joined_words for w in re.findall(r"[\w$#]+", obj.source_code))

    def uses(obj: IRObject, code: str, joined: bool) -> tuple[set[str], set[str]]:
        """(ids relied on, relations written) by ``code``, which ``obj`` runs."""
        place, found = placer(obj), set()
        queries = {_fold(name) for name in _CTE.findall(code)}

        def find(name: str) -> set[str]:
            """What a name standing for a table may be. With words joined, one the upload does not have counts
            as each table it starts with: ``empe`` is what FROM lone, emp/*c*/e leaves."""
            if exact := place(name):
                return {exact}
            if not joined:
                return set()
            *schema, last = re.findall(_ID, name)
            if last.upper() in _KEYWORDS or last.startswith('"') or (not schema and _fold(last) in queries):
                return set()
            return {i for size in range(1, len(last)) if (i := place(".".join([*schema, last[:size]])))}

        for name, row in _ANCHOR.findall(code):
            parts = re.findall(_ID, name)
            if not row:
                parts = parts[:-1]                     # the column; nothing left: a variable's type
            if 1 <= len(parts) <= 2 and (target := place(".".join(parts))):
                found.add(target)
        for name, first in _named_in_from(code, joined):
            found |= find(name) if first else {i for i in [place(name)] if i}
        changes = _changes(code, find, joined)
        changes += [_Change(i, "insert") for statement in _INSERT_ALL.findall(code)
                    for name in re.findall(rf"\bINTO\s*({_QUALIFIED})", statement, re.I) for i in find(name)]
        if obj.trigger is not None and "update" in obj.trigger.events and (columns := _new_values(code)):
            changes.append(_Change(obj.trigger.table, "update", columns))
        for change in changes:
            found |= reached(change)
        return found, {c.target for c in changes}

    names = frozenset(part for place in relations for part in place) | {
        _fold(word) for table in tables for word in _WORD.findall(_masked(table.source_code))}
    links = set(graph.links)
    members: dict[str, list[IRObject]] = defaultdict(list)
    for obj in objects:
        if obj.package:
            members[f"package:{parse_object_id(obj.object_id).schema}.{obj.package.lower()}"].append(obj)
    for obj in objects:
        if obj.type in (ObjectType.TABLE, ObjectType.SEQUENCE):
            continue
        joined = has_joined(obj)
        found, written = uses(obj, _masked(obj.source_code, names, joined), joined)
        links |= {Link(obj.object_id, i, "references") for i in found if i != obj.object_id}
        links |= {Link(obj.object_id, i, "writes") for i in written}
        if obj.type is ObjectType.PACKAGE and members[obj.object_id]:
            code = _package_code(obj, members[obj.object_id], names, joined)
            found, written = uses(obj, code, joined)
            found |= {i for name in _raw_table_references(code) if (i := placer(obj)(name))}
            words = {_fold(word) for word in _WORD.findall(code)}
            found |= {link.target for link in graph.links if link.source == obj.object_id and link.kind == "calls"
                      and parse_object_id(link.target).name.split(".")[-1] in words}
            for member in members[obj.object_id]:
                links |= {Link(member.object_id, i, "references") for i in found if i != member.object_id}
                links |= {Link(member.object_id, i, "writes") for i in written}
    return replace(graph, links=tuple(sorted(links, key=lambda x: (x.source, x.target, x.kind))))
