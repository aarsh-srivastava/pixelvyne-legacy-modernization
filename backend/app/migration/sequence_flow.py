"""Sequence numbers that the code keeps and passes on (GPT, 30 Dec): such an object stops for a person.

A number that goes straight from ``seq.NEXTVAL`` into a column is new there: the sequence's next number is checked
against that column. A number that is kept first can end up in any table, where a row may already have it: Oracle
and PostgreSQL then differ, and no check of the sequence or of one table shows it. ``passed_on`` finds:

* NEXTVAL anywhere but in a value that an INSERT, an UPDATE, a MERGE or ``:NEW.col :=`` writes: a variable, a
  RETURN, an argument, a cursor;
* CURRVAL, which only exists to use the number again, and INSERT ALL / FIRST, which gives one number to many tables;
* NEXTVAL as an argument of anything but a known built-in function, also inside such a value: the function can store it;
* RETURNING ... INTO in a statement that uses NEXTVAL, or of a column that a trigger or a DEFAULT of the table fills;
* a trigger that reads or changes ``:NEW.col`` of such a column, apart from ``IS NULL`` and the assignment itself.

It also finds one sequence used twice in one statement, DEFAULTs included: Oracle gives a row the same number each
time, PostgreSQL gives another one for every NEXTVAL, and the comparison leaves such columns out.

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
_SEQUENCE = re.compile(r"([\w$#]+)\s*\.\s*NEXTVAL(?![\w$#])", re.I)
_CALLED = re.compile(r"(\.\s*)?([\w$#]+)\s*\Z")
#: What can stand before a bracket without being a function.
_NO_CALL = {"VALUES", "SELECT", "SET", "CASE", "WHEN", "THEN", "ELSE", "AND", "OR", "NOT", "IN", "BETWEEN", "LIKE", "DISTINCT",
            "ALL", "RETURN", "IF", "ELSIF", "WHILE"}
_FORALL = re.compile(r"\s*FORALL\s.*?(?=(?<![\w$#])(?:INSERT|UPDATE|MERGE)\s)", re.I | re.S)
_MANY = re.compile(r"\s*INSERT\s+(?:ALL|FIRST)(?![\w$#])", re.I)
_INTO = re.compile(rf"(?<![\w$#])(?:INSERT|MERGE)\s+INTO(?![\w$#])\s*({_PATH})?"
                   r"(\s*\([^()]*\)(?=\s*(?:\(|(?:VALUES|SELECT|WITH)(?![\w$#]))))?",
                   re.I)
_WRITES = re.compile(r"\s*(?:INSERT\s+INTO\s|INSERT\s*\(|INSERT\s+VALUES|UPDATE\s|MERGE\s+INTO\s)", re.I)
_UPDATE = re.compile(rf"(?<![\w$#])UPDATE(?![\w$#])\s*({_PATH})?(?=.*?(?<![\w$#])SET(?![\w$#]))", re.I | re.S)
_SET_DEFAULT = re.compile(rf"({_NAME})\s*=\s*DEFAULT(?![\w$#])", re.I)
_TRIGGER_UPDATES = re.compile(r"(?<![\w$#])TRIGGER\s(?:(?!\sON\s).)*?(?<![\w$#])UPDATE(?![\w$#])", re.I | re.S)
_RETURNING = re.compile(r"(?<![\w$#])RETURN(?:ING)?(?![\w$#])(.*?)(?<![\w$#])INTO(?![\w$#])", re.I | re.S)
_TRIGGER_ON = re.compile(rf"(?<![\w$#])TRIGGER\s.*?(?<![\w$#])ON\s+({_PATH})", re.I | re.S)
_NEW_AS = re.compile(rf"(?<![\w$#])REFERENCING\s(?:(?!\sFOR\s|;).)*?(?<![\w$#])NEW\s+(?:AS\s+)?({_NAME})", re.I | re.S)
_IS_NULL = re.compile(r"\s*IS\s+(?:NOT\s+)?NULL(?![\w$#])", re.I)
_KEPT_IN = re.compile(rf"(?<![\w$#:.])({_NAME})\s*:=[^;]*?\.\s*(?:NEXTVAL|CURRVAL)(?![\w$#])", re.I)
_SELECTED_INTO = re.compile(r"\.\s*(?:NEXTVAL|CURRVAL)(?![\w$#])[^;]*?(?<![\w$#])INTO\s+([^;]*?)(?=(?<![\w$#])FROM(?![\w$#]))", re.I)


class Generated(dict):
    """{table key: its columns that a sequence fills}; ``defaults``: {table key: [(column, sequence)]} from its DEFAULTs;
    ``on_update``: {table key: the columns that a trigger fills when a row is updated}."""

    defaults: dict[str, list[tuple[str, str]]]
    on_update: dict[str, set[str]]


def _unquoted(masked: str) -> str:
    """The same text at the same positions, with quoted identifiers bare."""
    return masked.replace('"', " ")


def _with_new(obj):
    """``obj``; a trigger that calls its new row something else (REFERENCING NEW AS x) with :NEW again."""
    from app.contracts import ObjectType
    from app.migration.features import mask_oracle

    renamed = _NEW_AS.search(_unquoted(mask_oracle(obj.source_code))) if obj.type == ObjectType.TRIGGER else None
    if renamed is None or renamed.group(1).upper() == "NEW":
        return obj
    source = re.sub(rf':\s*"?{re.escape(renamed.group(1))}"?\s*\.', ":NEW.", obj.source_code, flags=re.I)
    return obj.model_copy(update={"source_code": source})


def generated_columns(objects: Iterable) -> Generated:
    """{table key: its columns that a sequence fills}, for every uploaded table: from the code, through a variable
    too, from a DEFAULT and from IDENTITY."""
    from app.contracts import ObjectType
    from app.migration.prepared_target import oracle_tables
    from app.validation.generic import _code, filled_columns, identity_columns
    from app.validation.table_names import key_of_object

    objects = list(objects)
    tables = [o for o in objects if o.type == ObjectType.TABLE]
    found = Generated({key_of_object(o.object_id): set() for o in tables})
    found.defaults, found.on_update = {}, {}
    if not tables:
        return found

    def readable(obj) -> str | None:
        try:
            return _code(obj)
        except ValueError:          # an unterminated string: the object stops for that already
            return None

    usable = [_with_new(o) for o in objects if readable(o) is not None]
    tables = [o for o in usable if o.type == ObjectType.TABLE]
    filled = [*filled_columns(usable, _NEXTVAL), *identity_columns(usable)]
    for obj in usable:
        if obj.type == ObjectType.TABLE:
            continue
        code = readable(obj)
        own = filled_columns([obj, *tables], _NEXTVAL) if obj.type == ObjectType.TRIGGER else []
        kept = {m.group(1) for m in _KEPT_IN.finditer(code)}
        kept |= {name for m in _SELECTED_INTO.finditer(code) for name in re.findall(rf"(?<![\w$#:.]){_NAME}", m.group(1))}
        if kept:
            names = "|".join(map(re.escape, sorted(kept)))
            pattern = re.compile(rf"(?<![\w$#:.])(?:{names})(?![\w$#])", re.I)
            own += filled_columns([obj, *tables], pattern)
            filled += own
        if obj.type == ObjectType.TRIGGER and obj.trigger is not None and _TRIGGER_UPDATES.search(_unquoted(code)):
            table = key_of_object(obj.trigger.table)
            found.on_update.setdefault(table, set()).update(column for name, column in own if name == table)
    for name, table in oracle_tables([o.source_code for o in tables]).items():
        found.defaults[name] = [(c.name.lower(), s.lower()) for c in table.columns.values()
                                for s in _SEQUENCE.findall(_unquoted(c.default or ""))]
    for table, column in filled:
        found.setdefault(table, set()).add(column)
    return found


def _key(table: str | None) -> str | None:
    from app.validation.table_names import key_of_reference

    return key_of_reference(re.sub(r"\s", "", table)) if table else None


def _columns_of(table: str | None, generated: Mapping[str, set[str]]) -> set[str]:
    """The generated columns of ``table``; those of every table when it is not an uploaded table (a view, say)."""
    key = _key(table)
    return generated[key] if key in generated else set().union(*generated.values())


def _changed_columns(text: str, table: str | None, generated: Mapping[str, set[str]]) -> set[str]:
    """The columns that a sequence fills when the UPDATE in ``text`` runs, by a trigger or with SET column = DEFAULT.
    Any other column still holds what it held before: a number that is read back."""
    key, on_update = _key(table), getattr(generated, "on_update", {})
    by_trigger = on_update.get(key, set()) if key in generated else set().union(*on_update.values())
    return by_trigger | ({c.lower() for c in _SET_DEFAULT.findall(text)} & _columns_of(table, generated))


def _argument_of(masked: str, start: int, position: int) -> str | None:
    """The function, not a known built-in, whose brackets hold ``position``; the text is read from ``start``."""
    from app.migration.allow_list import ALLOWED_FUNCTIONS

    opened = []
    for at in range(start, position):
        if masked[at] == "(":
            opened.append(at)
        elif masked[at] == ")" and opened:
            opened.pop()
    for at in opened:
        before = masked[start:at]
        called = _CALLED.search(_unquoted(before))
        if called and (called.group(1) or before.rstrip().endswith('"')
                       or called.group(2).upper() not in _NO_CALL | set(ALLOWED_FUNCTIONS)):
            return called.group(2)
    return None


def _used_twice(text: str, generated: Mapping[str, set[str]]) -> str | None:
    """The sequence that the statement in ``text`` uses more than once, counting the DEFAULTs of the table it fills."""
    used = [name.lower() for name in _SEQUENCE.findall(text)]
    defaults = getattr(generated, "defaults", {})
    into, update = _INTO.search(text), list(_UPDATE.finditer(text))
    filled: list[list[str]] = [[]]
    if update and not into and any(defaults.values()):
        key, changed = _key(update[-1].group(1)), {c.lower() for c in _SET_DEFAULT.findall(text)}
        filled = [[s for column, s in rows if column in changed]
                  for name, rows in defaults.items() if name == key or key not in generated] or [[]]
    elif into and any(defaults.values()):
        key = _key(into.group(1))
        listed = {c.split(".")[-1].strip().lower() for c in (into.group(2) or "").strip(" \t\r\n()").split(",")}
        word = re.search(r"(?<![\w$#])DEFAULT(?![\w$#])", text, re.I)
        # without a column list every column gets a value, unless it is the word DEFAULT; a view or a MERGE: not known
        plain = key in generated and into.group().upper().startswith("INSERT")
        filled = [[s for column, s in rows if not plain or word or (into.group(2) and column not in listed)]
                  for name, rows in defaults.items() if name == key or key not in generated] or [[]]
    for more in filled:
        names = used + more
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            return twice[0]
    return None


def passed_on(masked: str, generated: Mapping[str, set[str]]) -> tuple[str, int] | None:
    """(what keeps or passes on a sequence's number, where in ``masked``), or None. ``masked``: mask_oracle's."""
    code = _unquoted(masked)
    uses = list(_USE.finditer(code))
    if not uses and not any(generated.values()):
        return None
    trigger = _TRIGGER_ON.search(code)
    new = _NEW_AS.search(code) if trigger else None
    # WHEN (NEW.id > 5) in a trigger's head has no colon
    new_column = re.compile(rf"(?::\s*|(?<![\w$#.:])){re.escape(new.group(1)) if new else 'NEW'}\s*\.\s*({_NAME})", re.I)
    assigned: list[tuple[str, int, int]] = []          # (column, start, end) of each statement that fills :NEW.column
    for piece in _STATEMENT.finditer(code):
        text, at = piece.group(), piece.start()
        if twice := _used_twice(text, generated):
            return f"{twice}.NEXTVAL is used more than once in one statement", at + len(text) - len(text.lstrip())
        for use in (u for u in uses if at <= u.start() < piece.end()):
            if use.group(1).upper() == "CURRVAL":
                return "CURRVAL", use.start()
            if called := _argument_of(masked, at, use.start()):
                return f"NEXTVAL is an argument of {called}", use.start()
            if back := _RETURNING.search(text, use.end() - at):
                return "NEXTVAL and RETURNING in one statement", at + back.start()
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
            into, update = (list(p.finditer(text, 0, returning.start())) for p in (_INTO, _UPDATE))
            fresh = _columns_of(into[-1].group(1), generated) if into else set()       # neither: RETURN of a function
            if update:
                fresh = fresh | _changed_columns(text, update[-1].group(1), generated)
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
    if what.endswith("more than once in one statement"):
        return f"{what}: Oracle gives the same number each time, PostgreSQL gives another one, and no test compares these columns"
    return (f"a sequence number is kept or passed on ({what}): it can reach another table, where a row may already have "
            "it, and nothing checks that")
