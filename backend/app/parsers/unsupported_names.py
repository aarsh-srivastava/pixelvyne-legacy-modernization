"""Quoted names no object id can hold ("My Table"), and which objects of an upload they stop.

Object ids take letters, digits, _, $ and # only, so a table called "My Table" has no id. Such an upload was
refused as a whole. Now only the objects that name the table, or reach it, are stopped; the rest converts.

* Inside the parser the name gets a stand-in (``object_name``: ``unsupported_name_`` and a hash of the exact
  name). It is never shown as the name: reasons quote the name as written.
* ``find_blocked`` decides who is stopped. It does not use the dependency graph, which is built for ordering and
  misses some uses (``DELETE t``, ``t%ROWTYPE``, foreign key cascades). It works on the words of the code: an
  object that uses the word ``emp`` counts as one that uses ``emp``. That can stop an object too many, for
  example one with a column called like a stopped function. It must never miss one.
* Where the uploaded text cannot be tied to objects for certain, UnclearNameUse refuses the whole upload.

A use is direct, or goes through: a view, a routine, a package, %TYPE and %ROWTYPE (they name the object); a
synonym; a trigger, for whoever changes its table, also through a view; a foreign key, for whoever changes the
parent of a table that is stopped, or whose ON DELETE action starts such a trigger. A routine that can run SQL
given as text may reach any name, so it is stopped too.
"""

from __future__ import annotations

import hashlib
import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from app.contracts import MigrationInputError, normalize_identifier
from app.parsers.quoted_uses import is_supported, outside_names, quoted_unsupported, table_columns

_PREFIX = "unsupported_name_"
_STAND_IN = re.compile(r"\bunsupported_name_[0-9a-f]{12}\b", re.I)


class UnclearNameUse(MigrationInputError):
    """The upload uses a name no object id can hold in a way that does not tell which objects it reaches."""


def object_name(written: str) -> str:
    """normalize_identifier, and a stand-in for a quoted name it refuses. Unquoted text it refuses (a number,
    a letter outside ASCII, whose folding is not certain) still raises ValueError."""
    text = written.strip()
    if len(text) > 2 and text[0] == text[-1] == '"' and not is_supported(text):
        return stand_in(text[1:-1])
    return normalize_identifier(text)


def stand_in(canonical: str) -> str:
    return _PREFIX + hashlib.sha256(canonical.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def has_stand_in(text: str) -> bool:
    return bool(_STAND_IN.search(text))


def marker(canonical: str, schema: str) -> str:
    """The unresolved id that a stopped object gets among its dependencies, one for each name."""
    return f"unresolved:{schema}.{stand_in(canonical)}"


# --- the words of the code ---------------------------------------------------------------------------

_WORD = re.compile(r"\"[^\"]*\"|'[^']*'|[^\W\d][\w$#]*|[^\s\w]")
_NAME = r"(?:\"[^\"]+\"|[^\W\d][\w$#]*)"
_CHANGES = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE"})
_FOR_UPDATE = re.compile(r"\bFOR\s+UPDATE\b(?!\s+ON\b)", re.I)
#: Lines of SQL*Plus in front of a statement. They have no semicolon of their own.
_SQLPLUS = re.compile(
    r"\s*(?:(?:SET|PROMPT|REM(?:ARK)?|WHENEVER|SPOOL|SHOW|DEF(?:INE)?|UNDEF(?:INE)?|VAR(?:IABLE)?|EXIT|QUIT|CONN(?:ECT)?"
    r"|CLEAR|COL(?:UMN)?|TTITLE|BTITLE|ACCEPT|PAUSE)\b|@)[^\n]*(?:\n|$)", re.I)
#: Statements of a script that say nothing about what an object uses: rights, comments, and changes to the rows.
_HARMLESS = re.compile(r"\s*(?:GRANT|REVOKE|COMMENT|COMMIT|ROLLBACK|DROP|TRUNCATE|SELECT|INSERT|UPDATE|DELETE|MERGE)\b",
                       re.I)
#: How the text of a routine, trigger or package ends when none of it was lost.
_COMPLETE = re.compile(rf"\bEND\b\s*(?:{_NAME})?\s*;?\s*$", re.I)
_QUALIFIED = rf"((?:{_NAME}\s*\.\s*)*{_NAME})"
_SYNONYM = re.compile(rf"\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?(?:PUBLIC\s+)?SYNONYM\s+{_QUALIFIED}"
                      rf"\s+FOR\s+{_QUALIFIED}\s*(?:@\s*[\w$#.]+)?\s*;?\s*$", re.I)
_ALTER_TABLE = re.compile(rf"\s*ALTER\s+TABLE\s*{_QUALIFIED}", re.I)
_INDEX = re.compile(rf"\s*CREATE\s+(?:UNIQUE\s+|BITMAP\s+)?INDEX\s*{_QUALIFIED}\s*ON\s*{_QUALIFIED}(?=\s*\()", re.I)
_RENAME = re.compile(r"\bRENAME\b", re.I)               # the new name would have to be followed
_REFERENCES = re.compile(rf"\bREFERENCES\s*{_QUALIFIED}", re.I)
_ON_DELETE = re.compile(r"\bON\s+DELETE\b", re.I)
_TRIGGER_TABLE_END = frozenset({"DECLARE", "BEGIN", "COMPOUND", "CALL", "WHEN", "REFERENCING", "FOR", "FOLLOWS",
                                "PRECEDES", "ENABLE", "DISABLE", "FORWARD", "REVERSE", "CROSSEDITION"})
#: A second definition or change of an object inside one statement: a "/" or a line break is missing.
_SECOND_STATEMENT = re.compile(r"\bCREATE\b|\bALTER\s+(?:TABLE|VIEW|TRIGGER|SEQUENCE|PACKAGE|FUNCTION|PROCEDURE)\b", re.I)


def _canonical(word: str) -> str:
    return word[1:-1] if word[0] == '"' else word.upper()


def _parts(qualified: str) -> list[str]:
    return [_canonical(w) for w in re.findall(_NAME, qualified)]


def _uses(code: str) -> set[str]:
    """The names the code uses, as Oracle stores them. Left out: the name a CREATE gives, and the names right
    after PROCEDURE, FUNCTION and END, which declare or close."""
    found, before = set(), ""
    for match in _WORD.finditer(code):
        word = match.group()
        if word[0] == "'" or not (word[0] == '"' or word[0].isalpha() or word[0] == "_"):
            before = ""
            continue
        if before not in ("PROCEDURE", "FUNCTION", "END"):
            found.add(_canonical(word))
        before = word.upper()
    return found


def _without_column_names(code: str) -> str:
    """A CREATE TABLE without the first word of each item in its outer brackets: a column's name uses nothing."""
    depth, first, spans = 0, False, []
    for match in _WORD.finditer(code):
        word = match.group()
        depth += (word == "(") - (word == ")")
        if (word == "(" and depth == 1) or (word == "," and depth == 1):
            first = True
        elif first:
            spans.append(match.span())
            first = False
    for start, end in spans:
        code = _blank(code, start, end)
    return code


def _changes_rows(code: str) -> bool:
    code = _FOR_UPDATE.sub(" ", code)
    return any(m.group().upper() in _CHANGES for m in _WORD.finditer(code))


def _routine_end(code: str, start: int) -> int | None:
    """Where the routine whose FUNCTION or PROCEDURE is at ``start`` ends (after its last semicolon), by
    counting blocks, or None when that cannot be told."""
    routines, closed, depth, before = 0, 0, 0, ""
    header, brackets = False, 0
    words = list(_WORD.finditer(code, start))
    i = 0
    while i < len(words):
        word = words[i].group().upper()
        if header:
            brackets += (word == "(") - (word == ")")
            if word == ";" and brackets == 0:
                if routines == 0:
                    return None                                # only declared
                header = False
            elif word in ("IS", "AS") and brackets == 0:
                header, routines = False, routines + 1
        elif word in ("FUNCTION", "PROCEDURE") and depth == 0:
            header, brackets = True, 0
        elif word in ("LANGUAGE", "EXTERNAL") and depth == 0:
            return None
        elif word in ("BEGIN", "CASE") or (word in ("IF", "LOOP") and before != "END"):
            if not (word == "CASE" and before == "END"):
                depth += 1
        elif word == "END":
            depth -= 1
            if depth < 0:
                return None
            after = words[i + 1].group().upper() if i + 1 < len(words) else ""
            if depth == 0 and after not in ("IF", "LOOP", "CASE"):
                closed += 1
                if closed == routines:
                    j = i + 1 if after == ";" else i + 2
                    return words[j].end() if j < len(words) and words[j].group() == ";" else None
        before = word
        i += 1
    return None


# --- the upload as nodes -----------------------------------------------------------------------------

@dataclass(frozen=True)
class Unit:
    """One object as the parser read it. ``source`` as in the IRObject; ``parts``: the statements it came from."""

    object_id: str
    kind: str                                  # an ObjectType value
    declared: str                              # as Oracle stores it
    source: str
    parts: tuple[str, ...]
    #: (object_id, declared name, start in source, source) of each package member
    members: tuple[tuple[str, str, int, str], ...] = ()


@dataclass
class _Node:
    object_ids: list[str]
    kind: str                                  # an ObjectType value, "member", "package" or "synonym"
    name: str
    raw: str
    code: str
    package: str | None = None
    uses: set[str] = field(default_factory=set)
    changes: bool = False
    cause: set[str] = field(default_factory=set)      # the names that stop it


def _masked(text: str, what: str) -> str:
    from app.migration.features import mask_oracle

    try:
        return mask_oracle(text, keep_positions=True)
    except ValueError:
        raise UnclearNameUse(f"{what} cannot be read, and the upload uses a name PixelVyne cannot handle (letters, "
                             "digits, _, $ and # only), so nothing says what reaches it") from None


def _blank(text: str, start: int, end: int) -> str:
    return text[:start] + re.sub(r"[^\n]", " ", text[start:end]) + text[end:]


def _without_sqlplus(text: str) -> str:
    while match := _SQLPLUS.match(text):
        if not match.end():
            break
        text = text[match.end():]
    return text


_NEW_COLUMNS = re.compile(rf"\bALTER\s+TABLE\s*{_QUALIFIED}[^;]*?\b(?:DROP|RENAME|UNUSED)\b|\bRENAME\s*{_QUALIFIED}\s*TO\b", re.I)


def _uploaded_columns(units: list[Unit], texts: Iterable[str], create: re.Pattern) -> dict[str, dict[str, set[str]]]:
    """{schema: {table: its columns}}, names as Oracle stores them. Left out: a table that an ALTER TABLE or a RENAME
    of the upload can take a column or its name from."""
    changed = {_parts(name)[-1] for text in texts for match in _NEW_COLUMNS.finditer(text)
               for name in match.groups() if name}
    found: dict[str, dict[str, set[str]]] = {}
    for unit in units:
        if unit.kind == "table" and unit.declared not in changed and quoted_unsupported(unit.source):
            code = _masked(unit.source, unit.object_id)
            columns = table_columns(code[create.search(unit.source).end():])
            found.setdefault(_schema(unit), {})[unit.declared] = columns
    return found


def _schema(unit: Unit) -> str:
    return unit.object_id.split(":", 1)[1].split(".", 1)[0]


def used_names(units: Iterable[Unit], loose: Iterable[tuple[str, str]], *, create: re.Pattern, schema: str) -> set[str]:
    """Every name no object id can hold that an object takes from outside its own code (quoted_uses.py). Raises
    UnclearNameUse when a statement that is no object has one: nothing says for certain whom that concerns.
    ``schema``: the one such a statement runs in."""
    found: set[str] = set()
    units, loose = list(units), list(loose)
    texts = [text for unit in units for text in unit.parts] + [text for _, text in loose]
    if not any(quoted_unsupported(text) for text in texts):
        return found
    columns = _uploaded_columns(units, texts, create)
    for unit in units:
        if not quoted_unsupported("\n".join(unit.parts)):
            continue
        code = _masked(unit.source, unit.object_id)
        heads = list(create.finditer(unit.source)) if unit.kind == "package" else [create.search(unit.source)]
        for head in heads:
            code = _blank(code, head.start(), head.end())
        loose += [(f"the text before {unit.object_id}", part[:head.start()]) for part in unit.parts
                  if (head := create.search(part))]
        found |= outside_names(code[heads[0].start():] if unit.kind != "package" else code, unit.kind,
                               columns.get(_schema(unit)))
    for where, text in loose:
        text = _without_sqlplus(text)
        if quoted_unsupported(text) and outside_names(_masked(text, where), "", columns.get(schema)):
            raise UnclearNameUse(f"{where}: a statement that defines no object PixelVyne reads uses a name it cannot "
                                 "handle (letters, digits, _, $ and # only), so nothing says for certain which objects "
                                 "that name concerns")
    return found


def find_blocked(units: Iterable[Unit], loose: Iterable[tuple[str, str]], unsupported: set[str], *,
                 create: re.Pattern) -> dict[str, set[str]]:
    """{object id: the unsupported names it uses or reaches}. ``loose``: (where, text) of every statement that is
    no object. ``unsupported``: the names, as Oracle stores them. ``create``: the parser's CREATE pattern.
    Raises UnclearNameUse when the upload does not say for certain."""
    from app.migration.features import quoted_names_in_strings, runs_sql_text

    nodes: list[_Node] = []
    others: list[tuple[str, str]] = []                 # (where, code) of statements nothing is known about
    altered: dict[str, str] = {}
    synonyms: list[_Node] = []

    def other_statement(where: str, text: str) -> None:
        code = _masked(_without_sqlplus(text), where)
        if not code.strip(" \t\r\n;") or _HARMLESS.match(code) and not _SECOND_STATEMENT.search(
                re.sub(r"(?i)\bGRANT\b.*?\bTO\b", " ", code, flags=re.S)):
            return
        if synonym := _SYNONYM.match(code):
            names = _parts(synonym.group(1))
            synonyms.append(_Node([], "synonym", names[-1], "", "", uses=set(_parts(synonym.group(2)))))
        elif (table := _ALTER_TABLE.match(code)) and not _RENAME.search(code) and len(_SECOND_STATEMENT.findall(code)) == 1:
            name = _parts(table.group(1))[-1]
            altered[name] = altered.get(name, "") + "\n" + code[table.end():]
        elif (index := _INDEX.match(code)) and len(_SECOND_STATEMENT.findall(code)) == 1:
            others.append((where, code[index.end():]))  # it changes no row; its expressions can call a function
        else:
            others.append((where, code))

    for where, text in loose:
        other_statement(where, text)

    for unit in units:
        for part in unit.parts:
            code = _masked(part, unit.object_id)
            head = create.search(part)
            if head is None or _SECOND_STATEMENT.search(code, head.end()):
                raise UnclearNameUse(f"{unit.object_id}: its text holds another CREATE or ALTER statement (a \"/\" on a "
                                     "line of its own may be missing), and the upload uses a name PixelVyne cannot "
                                     "handle, so nothing says which object uses it")
            if unit.kind not in ("table", "view", "sequence") and not _COMPLETE.search(code):
                raise UnclearNameUse(f"{unit.object_id}: its text has no END, so part of it may be missing, and the upload "
                                     "uses a name PixelVyne cannot handle, so nothing says whether this object uses it")
            if part[:head.start()].strip():
                other_statement(f"the text before {unit.object_id}", part[:head.start()])
        code = _masked(unit.source, unit.object_id)
        if unit.kind != "package":
            head = create.search(unit.source)
            code = _blank(code, head.start(), head.end())
            nodes.append(_Node([unit.object_id], unit.kind, unit.declared, unit.source, code))
            continue
        for head in create.finditer(unit.source):
            code = _blank(code, head.start(), head.end())
        raw, rest = unit.source, code
        for object_id, name, start, source in unit.members:
            end = start + len(source)
            nodes.append(_Node([object_id], "member", name, source, code[start:end], unit.declared))
            if _routine_end(code, start) == end:       # else its end is not certain: it counts as package code too
                raw, rest = _blank(raw, start, end), _blank(rest, start, end)
        nodes.append(_Node([unit.object_id, *(m[0] for m in unit.members)], "package", unit.declared, raw, rest,
                           unit.declared))

    tables = {n.name for n in nodes if n.kind == "table"}
    for name, text in altered.items():
        if name not in tables:
            named = '"' + name + '"' if name in unsupported else ""       # its keys can lead anywhere: refuse
            others.append(("an ALTER TABLE of a table that is not in the upload", f"{named} {text}"))
    for node in nodes:
        if node.kind == "table":
            node.code = _without_column_names(node.code) + altered.get(node.name, "")
        node.uses, node.changes = _uses(node.code), node.kind != "table" and _changes_rows(node.code)

    # A synonym stands for its target wherever it is used.
    stands_for: dict[str, set[str]] = {}
    for synonym in synonyms:
        stands_for.setdefault(synonym.name, set()).update(synonym.uses)
    for uses in [n.uses for n in nodes]:
        queue = [u for u in uses if u in stands_for]
        while queue:
            for target in stands_for[queue.pop()] - uses:
                uses.add(target)
                if target in stands_for:
                    queue.append(target)

    quoted = {name: '"' + name + '"' for name in unsupported}
    for node in nodes:
        node.cause |= node.uses & unsupported
        if node.name in unsupported:
            node.cause.add(node.name)
        if node.kind in ("table", "sequence"):
            continue
        try:
            node.cause |= set(quoted_names_in_strings(node.raw, quoted, bare=True))
            if runs_sql_text(node.raw):
                node.cause |= unsupported
        except ValueError:
            node.cause |= unsupported

    # Grow until nothing changes. ``stops``: names that stop who uses them; ``changed``: tables that stop who
    # changes them; ``members``: the same as ``stops`` for name -> package of a package member.
    stops: dict[str, set[str]] = {name: {name} for name in unsupported}
    changed: dict[str, set[str]] = {}
    members: dict[str, dict[str, set[str]]] = {}
    users: dict[str, list[int]] = {}
    for i, node in enumerate(nodes):
        for name in node.uses | {node.name}:
            users.setdefault(name, []).append(i)
    queue, waiting = deque(range(len(nodes))), set(range(len(nodes)))

    def add(where: dict, name: str, cause: set[str], key: str | None = None) -> None:
        known = where.setdefault(name if key is None else key, set())
        if not cause <= known:
            known |= cause
            for user in users.get(name, ()):
                if user not in waiting:
                    waiting.add(user)
                    queue.append(user)

    while queue:
        i = queue.popleft()
        waiting.discard(i)
        node = nodes[i]
        for name in node.uses:
            node.cause |= stops.get(name, set())
            if node.changes:
                node.cause |= changed.get(name, set())
            for package, why in members.get(name, {}).items():
                if package == node.package or package in node.uses:
                    node.cause |= why
        if node.cause:
            if node.kind == "member":
                add(members.setdefault(node.name, {}), node.name, node.cause, node.package)
            elif node.kind == "trigger":
                for table in _trigger_tables(node):
                    for real in {table, *_targets(table, stands_for)}:
                        add(changed, real, node.cause)
            else:
                add(stops, node.name, node.cause)
        if node.kind == "view":                        # a change to the view changes the tables behind it
            for name in node.uses & changed.keys():
                add(changed, node.name, changed[name])
        if node.kind == "table":
            why = node.cause | (changed.get(node.name, set()) if _ON_DELETE.search(node.code) else set())
            for parent in _REFERENCES.finditer(node.code) if why else ():
                name = _parts(parent.group(1))[-1]
                for real in {name, *_targets(name, stands_for)}:
                    add(changed, real, why)

    for where, code in others:
        uses = _uses(code)
        for name in list(uses):
            uses |= _targets(name, stands_for)
        if uses & (stops.keys() | changed.keys() | members.keys()):
            raise UnclearNameUse(f"{where}: a statement PixelVyne does not read uses a name PixelVyne cannot handle "
                                 "(letters, digits, _, $ and # only), or an object that uses one, so nothing says for "
                                 "certain which objects that name reaches")

    found: dict[str, set[str]] = {}
    for node in nodes:
        if node.cause:
            for object_id in node.object_ids:
                found.setdefault(object_id, set()).update(node.cause)
        if node.kind == "package":                     # its text also holds its members
            for other in nodes:
                if other.kind == "member" and other.object_ids[0] in node.object_ids and other.cause:
                    found.setdefault(node.object_ids[0], set()).update(other.cause)
    return found


def _targets(name: str, stands_for: Mapping[str, set[str]]) -> set[str]:
    found, queue = set(), [name]
    while queue:
        for target in stands_for.get(queue.pop(), set()) - found:
            found.add(target)
            queue.append(target)
    return found


def _trigger_tables(node: _Node) -> set[str]:
    """Every name the header of a trigger has after ON: its table, or a view and its nested table."""
    names, on = set(), False
    for match in _WORD.finditer(node.code):
        word = match.group()
        if word.upper() == "ON":
            on = True
        elif on and word.upper() in _TRIGGER_TABLE_END:
            break
        elif on and (word[0] == '"' or word[0].isalpha() or word[0] == "_"):
            names.add(_canonical(word))
    if not names or names & {"SCHEMA", "DATABASE"}:
        raise UnclearNameUse(f"{node.object_ids[0]} uses a name PixelVyne cannot handle (letters, digits, _, $ and # "
                             "only), or an object that uses one, and PixelVyne cannot tell which table fires it")
    return names


# --- who names it, for reasons -----------------------------------------------------------------------

class QuotedNames(dict):
    """{object id: the name as declared} (features.quoted_case_names). For a name no object id can hold, the
    key is its marker and ``named_by`` says where the upload uses it."""

    def __init__(self, *args):
        super().__init__(*args)
        self.named_by: dict[str, str] = {}


def shown(name: str) -> str:
    """The name on one line, not longer than Oracle allows."""
    name = " ".join(name.split())
    return name if len(name) <= 132 else name[:129] + '..."'


def named_places(objects: Iterable, wanted: Iterable[str]) -> tuple[dict[str, str], dict[str, str]]:
    """For each marker of ``wanted``: the name as written, and the first objects that have it, with file and line."""
    from app.migration.features import line_of, mask_oracle

    wanted = {i.rsplit(".", 1)[-1]: i for i in wanted}
    written: dict[str, str] = {}
    places: dict[str, list[tuple[bool, str]]] = {}
    for obj in objects:
        try:
            code = mask_oracle(obj.source_code, keep_positions=True)
        except ValueError:
            continue
        seen = set()
        for match in re.finditer(r"\"[^\"]+\"|'[^']*'", code):
            text = match.group()
            if text[0] == "'" or is_supported(text):
                continue
            found = wanted.get(stand_in(text[1:-1]))
            if found is not None and found not in seen:
                seen.add(found)
                written[found] = text
                kind = getattr(obj.type, "value", obj.type)
                places.setdefault(found, []).append(
                    (kind == "package", f"{obj.object_id} ({obj.source_file}, line {line_of(code, match.start())} of its text)"))
    said = {}
    for found, where in places.items():
        names = [text for package, text in where if not package] or [text for _, text in where]
        said[found] = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    return written, said
