"""Sequence numbers that the code keeps and passes on (GPT, 30 Dec): such an object stops for a person.

A number that goes straight from ``seq.NEXTVAL`` into a column is new there: the sequence's next number is checked
against that column. A number that is kept first can end up in any table, where a row may already have it: Oracle
and PostgreSQL then differ, and no check of the sequence or of one table shows it. ``passed_on`` finds:

* NEXTVAL anywhere but in a value that an INSERT, an UPDATE, a MERGE or ``:NEW.col :=`` writes: a variable, a
  RETURN, an argument, a cursor;
* CURRVAL, which only exists to use the number again, and INSERT ALL / FIRST, which gives one number to many tables;
* RETURNING ... INTO of a column that a sequence fills, also when a trigger or a DEFAULT of the table does it;
* a trigger that reads or changes ``:NEW.col`` of such a column, apart from ``IS NULL`` and the assignment itself.

Not found: a number that is read back from a table (SELECT id INTO v FROM t), because it is a value like any other
there, and one that dynamic SQL draws, which stops the object anyway. It is pattern matching, so what it cannot
place counts as passed on.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

PASSED_ON = "SEQUENCE_PASSED_ON"

_USE = re.compile(r"\.\s*(NEXTVAL|CURRVAL)(?![\w$#])", re.I)
_NEXTVAL = re.compile(r"\.\s*NEXTVAL(?![\w$#])", re.I)
_NAME = r"[\w$#]+"
_PATH = rf"{_NAME}(?:\s*\.\s*{_NAME})?"
_STATEMENT = re.compile(r"[^;]+")
#: What can stand before a statement in the same piece of text between two semicolons.
_LEADS = re.compile(r"(?<![\w$#])(?:BEGIN|THEN|ELSE|LOOP|DECLARE)(?![\w$#])", re.I)
_FORALL = re.compile(r"\s*FORALL\s.*?(?=(?<![\w$#])(?:INSERT|UPDATE|MERGE)\s)", re.I | re.S)
_MANY = re.compile(r"\s*INSERT\s+(?:ALL|FIRST)(?![\w$#])", re.I)
_INSERT = re.compile(rf"\s*INSERT\s+INTO\s+({_PATH})", re.I)
_UPDATE = re.compile(rf"\s*UPDATE\s+({_PATH})", re.I)
_WRITES = re.compile(r"\s*(?:INSERT\s+INTO\s|INSERT\s*\(|INSERT\s+VALUES|UPDATE\s|MERGE\s+INTO\s)", re.I)
_RETURNING = re.compile(r"(?<![\w$#])RETURN(?:ING)?\s(.*?)(?<![\w$#])INTO(?![\w$#])", re.I | re.S)
_TRIGGER_ON = re.compile(rf"(?<![\w$#])TRIGGER\s.*?(?<![\w$#])ON\s+({_PATH})", re.I | re.S)
_NEW_AS = re.compile(rf"(?<![\w$#])REFERENCING\s(?:(?!\sFOR\s|;).)*?(?<![\w$#])NEW\s+(?:AS\s+)?({_NAME})", re.I | re.S)
_IS_NULL = re.compile(r"\s*IS\s+(?:NOT\s+)?NULL(?![\w$#])", re.I)
_KEPT_IN = re.compile(rf"(?<![\w$#:.])({_NAME})\s*:=[^;]*?\.\s*(?:NEXTVAL|CURRVAL)(?![\w$#])", re.I)
_SELECTED_INTO = re.compile(r"\.\s*(?:NEXTVAL|CURRVAL)(?![\w$#])[^;]*?(?<![\w$#])INTO\s+([^;]*?)(?=(?<![\w$#])FROM(?![\w$#]))", re.I)


def _unquoted(masked: str) -> str:
    """The same text at the same positions, with quoted identifiers bare."""
    return masked.replace('"', " ")


def generated_columns(objects: Iterable) -> dict[str, set[str]]:
    """{table key: its columns that a sequence fills}, for every uploaded table: from the code, through a variable
    too, from a DEFAULT and from IDENTITY."""
    from app.contracts import ObjectType
    from app.validation.generic import _code, filled_columns, identity_columns
    from app.validation.table_names import key_of_object

    objects = list(objects)
    tables = [o for o in objects if o.type == ObjectType.TABLE]
    found: dict[str, set[str]] = {key_of_object(o.object_id): set() for o in tables}
    if not tables:
        return found

    def readable(obj) -> str | None:
        try:
            return _code(obj)
        except ValueError:          # an unterminated string: the object stops for that already
            return None

    usable = [o for o in objects if readable(o) is not None]
    filled = [*filled_columns(usable, _NEXTVAL), *identity_columns(usable)]
    for obj in usable:
        if obj.type == ObjectType.TABLE:
            continue
        code = readable(obj)
        kept = {m.group(1) for m in _KEPT_IN.finditer(code)}
        kept |= {name for m in _SELECTED_INTO.finditer(code) for name in re.findall(rf"(?<![\w$#:.]){_NAME}", m.group(1))}
        if kept:
            names = "|".join(map(re.escape, sorted(kept)))
            pattern = re.compile(rf"(?<![\w$#:.])(?:{names})(?![\w$#])", re.I)
            filled += [f for f in filled_columns([obj, *(t for t in tables if t in usable)], pattern)]
    for table, column in filled:
        found.setdefault(table, set()).add(column)
    return found


def _columns_of(table: str | None, generated: Mapping[str, set[str]]) -> set[str]:
    """The generated columns of ``table``; those of every table when it is not an uploaded table (a view, say)."""
    from app.validation.table_names import key_of_reference

    key = key_of_reference(re.sub(r"\s", "", table)) if table else None
    return generated[key] if key in generated else set().union(*generated.values())


def passed_on(masked: str, generated: Mapping[str, set[str]]) -> tuple[str, int] | None:
    """(what keeps or passes on a sequence's number, where in ``masked``), or None. ``masked``: mask_oracle's."""
    code = _unquoted(masked)
    uses = list(_USE.finditer(code))
    if not uses and not any(generated.values()):
        return None
    trigger = _TRIGGER_ON.search(code)
    new = _NEW_AS.search(code) if trigger else None
    new_column = re.compile(rf":\s*{re.escape(new.group(1)) if new else 'NEW'}\s*\.\s*({_NAME})", re.I)
    assigned: list[tuple[str, int, int]] = []          # (column, start, end) of each statement that fills :NEW.column
    for piece in _STATEMENT.finditer(code):
        text, at = piece.group(), piece.start()
        for use in (u for u in uses if at <= u.start() < piece.end()):
            if use.group(1).upper() == "CURRVAL":
                return "CURRVAL", use.start()
            start = max((m.end() for m in _LEADS.finditer(text, 0, use.start() - at)), default=0)
            forall = _FORALL.match(text, start)
            start = forall.end() if forall else start
            if _MANY.match(text, start) or _MANY.match(text):
                return "INSERT ALL with NEXTVAL", use.start()
            if _WRITES.match(text, start):
                continue
            target = re.compile(rf"\s*{new_column.pattern}\s*:=", re.I).match(text, start)
            into = re.compile(r"\s*SELECT\s.*?(?<![\w$#])INTO\s(.*?)(?<![\w$#])FROM(?![\w$#])", re.I | re.S).match(text, start)
            names = [target.group(1)] if target else []
            if into and all(new_column.fullmatch(t.strip()) for t in into.group(1).split(",")):
                names = new_column.findall(into.group(1))
            if not names:
                return "NEXTVAL is kept in a variable or passed on", use.start()
            assigned += [(name.lower(), at + start, piece.end()) for name in names]
        for returning in _RETURNING.finditer(text):
            start = max((m.end() for m in _LEADS.finditer(text, 0, returning.start())), default=0)
            forall = _FORALL.match(text, start)
            start = forall.end() if forall else start
            insert, update = _INSERT.match(text, start), _UPDATE.match(text, start)
            if update:
                fresh = {m.group(1).lower() for m in re.finditer(rf"({_NAME})\s*=[^=,]*?\.\s*NEXTVAL(?![\w$#])", text[start:], re.I)}
            elif insert or _WRITES.match(text, start) or _MANY.match(text, start):
                fresh = _columns_of(insert.group(1) if insert else None, generated)
            else:
                continue                                   # RETURN of a function, not of a statement that writes
            hit = sorted(fresh & {w.lower() for w in re.findall(_NAME, returning.group(1))})
            if hit:
                return f"RETURNING {hit[0]} INTO, a number from a sequence", at + returning.start()
    if trigger:
        fresh = _columns_of(trigger.group(1), generated) | {name for name, _, _ in assigned}
        for read in new_column.finditer(code):
            name = read.group(1).lower()
            if name in fresh and not _IS_NULL.match(code, read.end()) and not any(
                    name == column and start <= read.start() < end for column, start, end in assigned):
                return f":NEW.{name}, a number from a sequence, is read or changed", read.start()
    return None


def passed_on_detail(what: str) -> str:
    return (f"a sequence number is kept or passed on ({what}): it can reach another table, where a row may already have "
            "it, and nothing checks that")
