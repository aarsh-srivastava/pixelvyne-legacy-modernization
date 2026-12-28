"""What reaches a table without the dependency graph showing it (independent review of PR 58, 28 Dec).

The parser links an object to the tables it names in FROM, JOIN, INSERT INTO, UPDATE, DELETE FROM and MERGE
INTO. That is not all it relies on. ``with_unseen_uses`` adds, for deciding what a table set aside blocks:

* a parameter, variable or type declared ``emp.sal%TYPE`` or ``emp%ROWTYPE``;
* a routine or trigger that deletes from a table, or changes a key, that another table's foreign key
  references: Oracle then deletes, clears or refuses because of the referencing rows, through any number of
  ON DELETE CASCADE tables, and may fire their triggers;
* the same through a view, and ``DELETE emp`` without FROM;
* the second and later tables of ``FROM a, emp`` and of ``INSERT ALL INTO a ... INTO emp``;
* a package's own declarations and initialisation, on which every member relies.

The graph it returns serves blocking only: conversion order, impact analysis and tickets keep the parser's
graph, and DEPENDS_ON is unchanged. When a statement cannot be told for sure the use is assumed: at worst a
routine waits for a person. SQL run from text is not read here (features.py sends it to review).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace

from app.contracts import IRObject, ObjectType
from app.contracts.object_ids import make_unresolved_id, parse_object_id
from app.parsers.dependency_analyzer import DependencyGraph, Link

_ID = r'(?:"[^"]+"|[\w$#]+)'
_QUALIFIED = rf"{_ID}(?:\s*\.\s*{_ID})?"
_FOREIGN_KEY = re.compile(rf"\bREFERENCES\s+({_QUALIFIED})\s*(?:\(([^()]*)\))?", re.I)
_KEY_COLUMNS = re.compile(r"\bFOREIGN\s+KEY\s*\(([^()]*)\)", re.I)
_PRIMARY_KEY = re.compile(r"\bPRIMARY\s+KEY\b\s*(?:\(([^()]*)\))?", re.I)
_ANCHOR = re.compile(rf"(?<![\w$#\".])({_ID}(?:\s*\.\s*{_ID}){{0,2}})\s*%\s*(ROW)?TYPE\b", re.I)
_DML = re.compile(rf"(?<![\w$#.\"])(?:(DELETE)(?:\s*FROM\b)?|(UPDATE)|(INSERT)\s+INTO|(MERGE)\s+INTO)\s*"
                  rf"(?:ONLY\s*)?(\(|(?<=[\s(]){_QUALIFIED})", re.I)
_INSERT_ALL = re.compile(r"\bINSERT\s+(?:ALL|FIRST)\b([^;]*)", re.I)
_FROM = re.compile(r"\bFROM\b", re.I)
_FROM_ENDS = re.compile(r"\b(?:WHERE|GROUP|ORDER|HAVING|CONNECT|START|UNION|MINUS|INTERSECT|FOR|RETURNING|SET)\b", re.I)
_NEW_VALUE = re.compile(rf":\s*NEW\s*\.\s*({_ID})\s*:=", re.I)
_NEW_INTO = re.compile(r"\bINTO\b([^;]*?)\bFROM\b", re.I)
_MEMBER_HEADING = re.compile(r"\b(?:FUNCTION|PROCEDURE)\b[^;]*;", re.I)


@dataclass(frozen=True, slots=True)
class ForeignKey:
    """One foreign key as a CREATE TABLE writes it. Empty ``ref_columns``: the referenced primary key."""

    columns: tuple[str, ...]
    target: str                     # as written, spaces removed
    ref_columns: tuple[str, ...]
    on_delete: str                  # "cascade" | "set_null" | "no_action"


def _masked(source: str) -> str:
    from app.parsers.oracle_parser import _blank_strings

    return _blank_strings(source)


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


def foreign_keys(table: IRObject) -> list[ForeignKey]:
    """Every foreign key inside the CREATE TABLE, named or not (ALTER TABLE keys are not read yet)."""
    found = []
    for item in _items(_masked(table.source_code)):
        matches = list(_FOREIGN_KEY.finditer(item))
        for match, following in zip(matches, [*matches[1:], None]):
            listed = _KEY_COLUMNS.search(item)
            options = re.sub(r"\s+", " ", item[match.end():following.start() if following else None]).upper()
            on_delete = ("cascade" if "ON DELETE CASCADE" in options
                         else "set_null" if "ON DELETE SET NULL" in options else "no_action")
            found.append(ForeignKey(_columns(listed.group(1)) if listed else _first_name(item),
                                    re.sub(r"\s+", "", match.group(1)), _columns(match.group(2)), on_delete))
    return found


def key_target(table: IRObject, key: ForeignKey) -> str | None:
    """The id in ``table.depends_on`` (or the table itself) that the parser resolved the key's target to."""
    from app.parsers.oracle_parser import _normalized, split_reference

    try:
        unresolved = make_unresolved_id(_normalized(split_reference(key.target)),
                                        default_schema=parse_object_id(table.object_id).schema)
    except ValueError:                                 # a name no id can hold: the parser linked nothing
        return None
    if unresolved in table.depends_on:
        return unresolved
    name = unresolved.split(":", 1)[1]
    return next((i for i in (f"table:{name}", f"view:{name}") if i in (*table.depends_on, table.object_id)), None)


def key_targets(tables: Iterable[IRObject]) -> dict[str, frozenset[str]]:
    """{table id: the ids its foreign keys reference}."""
    return {t.object_id: frozenset(i for key in foreign_keys(t) if (i := key_target(t, key))) for t in tables}


def _primary_key(table: IRObject) -> tuple[str, ...]:
    for item in _items(_masked(table.source_code)):
        if match := _PRIMARY_KEY.search(item):
            return _columns(match.group(1)) or _first_name(item)
    return ()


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


def _changes(code: str, place, everything: Iterable[str]) -> list[_Change]:
    """What the statements of ``code`` (masked) change. ``place`` turns a name as written into an id or
    None. DELETE (SELECT ...) and UPDATE (SELECT ...) change one of the tables the code uses: any may be it."""
    found = []
    for match in _DML.finditer(code):
        delete, update, insert, merge, name = match.groups()
        # as long as the statement: DML ends at its semicolon, and a SELECT never holds another one
        rest = code[match.end():].split(";", 1)[0]
        targets = list(everything) if name == "(" else [t] if (t := place(name)) else []
        assigns = re.search(r"\bSET\b(.*)", rest, re.I | re.S)
        for target in targets:
            if delete or (merge and re.search(r"\bDELETE\b", rest, re.I)):
                found.append(_Change(target, "delete"))
            if (update or merge) and assigns:
                found.append(_Change(target, "update", _set_columns(assigns.group(1))))
            if insert or merge:
                found.append(_Change(target, "insert"))
    return found


def _from_list(code: str) -> list[str]:
    """The names after a comma in each FROM clause of ``code`` (masked): FROM a, emp e gives emp."""
    names = []
    for match in _FROM.finditer(code):
        depth, clause = 0, []
        for ch in code[match.end():].split(";", 1)[0]:
            depth += (ch == "(") - (ch == ")")
            if depth < 0:
                break                                  # the subquery this FROM belongs to ends here
            clause.append(ch if depth == 0 else " ")
        text = _FROM_ENDS.split("".join(clause), maxsplit=1)[0]
        names += [m.group(1) for m in re.finditer(rf",\s*({_QUALIFIED})", text)]
    return names


def _new_values(code: str) -> frozenset[str]:
    """The columns a trigger sets itself: :NEW.id := ... or SELECT ... INTO :NEW.id."""
    names = _NEW_VALUE.findall(code)
    for into in _NEW_INTO.findall(code):
        names += re.findall(rf":\s*NEW\s*\.\s*({_ID})", into, re.I)
    return frozenset(_fold(n) for n in names)


def _package_code(package: IRObject, members: list[IRObject]) -> str:
    """A package's masked code outside its members: declarations, types, cursors and initialisation."""
    code = package.source_code
    for member in members:
        code = code.replace(member.source_code.strip(), " ")
    return _MEMBER_HEADING.sub(" ", _masked(code))


def with_unseen_uses(objects: Iterable[IRObject], graph: DependencyGraph) -> DependencyGraph:
    """``graph`` with a link for each use described in the module docstring."""
    from app.parsers.dependency_analyzer import _place
    from app.parsers.oracle_parser import _raw_table_references

    objects = list(objects)
    by_id = {o.object_id: o for o in objects}
    relations = {(ref.schema, ref.name): i for i, o in by_id.items() if o.type in (ObjectType.TABLE, ObjectType.VIEW)
                 for ref in [parse_object_id(i)]}
    tables = [o for o in objects if o.type is ObjectType.TABLE]
    primary = {t.object_id: _primary_key(t) for t in tables}
    children: dict[str, list[tuple[str, ForeignKey, frozenset[str]]]] = defaultdict(list)
    for table in tables:
        for key in foreign_keys(table):
            if (parent := key_target(table, key)) in primary:
                children[parent].append((table.object_id, key, frozenset(key.ref_columns or primary[parent])))
    triggers: dict[str, list[IRObject]] = defaultdict(list)
    for obj in objects:
        if obj.trigger is not None:
            triggers[obj.trigger.table].append(obj)

    def fired(change: _Change) -> list[str]:
        return [t.object_id for t in triggers[change.target] if change.event in t.trigger.events
                and (change.event != "update" or not t.trigger.update_columns or change.columns is None
                     or change.columns & {_fold(c) for c in t.trigger.update_columns})]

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
                queue += [_Change(d, now.event) for d in obj.depends_on if d.startswith(("table:", "view:"))
                          and d in by_id]
            if now.event == "insert":
                continue
            for child, key, columns in children[now.target]:
                if now.event == "update":
                    if now.columns is None or not columns or now.columns & columns:
                        result.add(child)              # Oracle has no ON UPDATE action: it refuses
                    continue
                result.add(child)
                if key.on_delete == "cascade":
                    queue.append(_Change(child, "delete"))
                elif key.on_delete == "set_null":
                    queue.append(_Change(child, "update", frozenset(key.columns) or None))
        return result

    def placer(obj: IRObject):
        own = parse_object_id(obj.object_id).schema

        def place(name: str) -> str | None:
            try:
                return relations.get(_place(re.sub(r"\s+", "", name), own))
            except ValueError:                         # a name no id can hold is no uploaded object
                return None
        return place

    def uses(obj: IRObject, code: str) -> tuple[set[str], set[str]]:
        """(ids relied on, relations written) by ``code``, which ``obj`` runs."""
        place, found = placer(obj), set()
        for name, row in _ANCHOR.findall(code):
            parts = re.findall(_ID, name)
            if not row:
                parts = parts[:-1]                     # the column; nothing left: a variable's type
            if 1 <= len(parts) <= 2 and (target := place(".".join(parts))):
                found.add(target)
        found |= {i for name in _from_list(code) if (i := place(name))}
        changes = _changes(code, place, [d for d in obj.depends_on if d in by_id and
                                         by_id[d].type in (ObjectType.TABLE, ObjectType.VIEW)])
        changes += [_Change(i, "insert") for statement in _INSERT_ALL.findall(code)
                    for name in re.findall(rf"\bINTO\s+({_QUALIFIED})", statement, re.I) if (i := place(name))]
        if obj.trigger is not None and "update" in obj.trigger.events and (columns := _new_values(code)):
            changes.append(_Change(obj.trigger.table, "update", columns))
        for change in changes:
            found |= reached(change)
        return found, {c.target for c in changes}

    links = set(graph.links)
    members: dict[str, list[IRObject]] = defaultdict(list)
    for obj in objects:
        if obj.package:
            members[f"package:{parse_object_id(obj.object_id).schema}.{obj.package.lower()}"].append(obj)
    for obj in objects:
        if obj.type in (ObjectType.TABLE, ObjectType.SEQUENCE):
            continue
        found, written = uses(obj, _masked(obj.source_code))
        links |= {Link(obj.object_id, i, "references") for i in found if i != obj.object_id}
        links |= {Link(obj.object_id, i, "writes") for i in written}
        if obj.type is ObjectType.PACKAGE and members[obj.object_id]:
            code = _package_code(obj, members[obj.object_id])
            found, written = uses(obj, code)
            found |= {i for name in _raw_table_references(code) if (i := placer(obj)(name))}
            for member in members[obj.object_id]:
                links |= {Link(member.object_id, i, "references") for i in found}
                links |= {Link(member.object_id, i, "writes") for i in written}
    return replace(graph, links=tuple(sorted(links, key=lambda x: (x.source, x.target, x.kind))))
