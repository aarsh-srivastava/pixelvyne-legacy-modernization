"""OC-35: whether the upload leaves a trigger switched off.

Oracle keeps a disabled trigger but never fires it. Three statements decide:

    CREATE TRIGGER x ... DISABLE ...
    ALTER TRIGGER x ENABLE | DISABLE
    ALTER TABLE t ENABLE | DISABLE ALL TRIGGERS

Within a file the last one wins, as when SQL*Plus runs the script. Between files nothing says which runs
first (the analysis never depends on the upload's file order), so a trigger that any file leaves disabled
counts as disabled: it goes to a person rather than being created switched on.

A script can also run them as text (EXECUTE IMMEDIATE in an anonymous block, or in a stored routine the script
calls). Text that is put together from literals is read. Text that cannot be read and may disable a trigger
counts as DISABLE for every trigger. ENABLE counts only when it certainly runs. What a stored routine does
when an application calls it later is not a state of the upload: dynamic SQL is review anyway.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace

_ID = r'(?:"[^"]+"|[\w$#]+)'
_NAME = rf"(?:IF\s+EXISTS\s+)?(?P<name>{_ID}(?:\s*\.\s*{_ID})?)"
_GAP = r'(?:\s+|(?<="))'
_ALTER_TRIGGER = re.compile(
    rf"\bALTER\s+TRIGGER\s*{_NAME}{_GAP}(?:(?P<state>ENABLE|DISABLE)\b|RENAME\s+TO\s*(?P<new>{_ID}))", re.I)
_ALTER_TABLE = re.compile(
    rf"\bALTER\s+TABLE\s*{_NAME}{_GAP}(?:(?!\bALTER\b)[^;])*?\b"
    rf"(?:(?P<state>ENABLE|DISABLE)\s+ALL\s+TRIGGERS\b|RENAME\s+TO\s*(?P<new>{_ID}))", re.I)
_RENAME = re.compile(rf"(?:^|;)\s*RENAME\s+(?P<name>{_ID})\s+TO\s+(?P<new>{_ID})", re.I)
_UNNAMED = re.compile(r"\bALTER\s+TRIGGER\b.*\bDISABLE\b|\bDISABLE\s+ALL\s+TRIGGERS\b", re.I | re.S)
#: DISABLE in a trigger's header stands right before WHEN (...) or the body; elsewhere it is a name.
_CREATED_DISABLED = re.compile(
    r"(?<![\w$#\".])(?<!\bON\s)(?<!\bOF\s)DISABLE(?=\s+(?:WHEN|DECLARE|BEGIN|CALL|COMPOUND)\b|\s*<<)", re.I)
_HEADER_END = re.compile(r"\b(?:DECLARE|BEGIN|COMPOUND)\b", re.I)
_CREATE_TRIGGER = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?TRIGGER\b", re.I)

_HOLE = "\0"         # a part of a text that is not known: any words

# --- reading a script ------------------------------------------------------------------------------

_Q = r"n?q'(?:\[.*?\]|\{.*?\}|\(.*?\)|<.*?>|(?P<q>[^\s\[{(<]).*?(?P=q))'"
_PIECE = re.compile(
    rf"(?P<literal>(?<![\w$#])(?:{_Q})|(?<![\w$#])n?'(?:[^']|'')*'|'(?:[^']|'')*')|(?P<quoted>\"[^\"]*\")"
    r"|(?P<comment>--[^\n]*|/\*.*?\*/)|(?P<line>\n)|(?P<text>[^\n'\"/\-nNqQ]+|.)", re.S | re.I)
#: Lines SQL*Plus reads itself, when no statement is open. They need no semicolon.
_COMMAND = re.compile(
    r"[ \t]*(?:(?P<text>REM(?:ARK)?|PRO(?:M(?:P(?:T)?)?)?)(?=\s|;|$)|(?P<leave>EXIT|QUIT)(?=\s|;|$)"
    r"|(?P<connect>CONN(?:ECT)?)(?=\s)|(?P<run>EXEC(?:U(?:TE?)?)?)(?=\s)"
    r"|(?:SET(?!\s+(?:TRANSACTION|ROLE|CONSTRAINTS?)\b)|SPO(?:OL)?|WHENEVER|SHO(?:W)?|DEF(?:INE)?|UNDEF(?:INE)?|"
    r"COL(?:UMN)?|STA(?:RT)?|PAU(?:SE)?|HO(?:ST)?|CL(?:EAR)?|TTI(?:TLE)?|BTI(?:TLE)?|VAR(?:IABLE)?|PRINT|ACC(?:EPT)?|"
    r"TIMI(?:NG)?)(?=\s|;|$)|@|!)(?P<rest>[^\n]*)", re.I)
_BLOCK = re.compile(r"\s*(?:DECLARE|BEGIN)\b|\s*<<", re.I)
_STORED = re.compile(
    r"\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?(?:PACKAGE(?:\s+BODY)?|FUNCTION|PROCEDURE|TRIGGER|"
    rf"TYPE\s+BODY)\s*(?:{_ID}\s*\.\s*)?(?P<name>{_ID})", re.I)

_VIEW = re.compile(
    r"\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NO)?FORCE\s+)?(?:(?:NON)?EDITIONABLE\s+)?(?:MATERIALIZED\s+)?VIEW\s+"
    rf"(?:IF\s+NOT\s+EXISTS\s+)?(?:{_ID}\s*\.\s*)?(?P<name>{_ID})", re.I)


@dataclass(frozen=True)
class _Unit:
    """One statement, PL/SQL unit or SQL*Plus command, without comments."""

    kind: str       # "sql", "block" (anonymous), "stored", "leave" (EXIT) or "connect"
    text: str


def _units(content: str) -> Iterator[_Unit]:
    parts: list[str] = []
    define: str | None = "&"         # what starts a substitution variable; None after SET DEFINE OFF
    line_start, at = 0, 0           # where the current line starts in ``parts``
    started = plsql = False         # anything but blanks in ``parts``; a unit that only "/" ends

    def unit() -> _Unit | None:
        text = _substituted("".join(parts), define)
        parts.clear()
        if not text.strip():
            return None
        call = re.match(r"\s*CALL\b(.*)", text, re.S | re.I)
        if call:
            return _Unit("block", f"BEGIN {call.group(1)}; END;")
        return _Unit("block" if _BLOCK.match(text) else "stored" if _STORED.match(text) else "sql", text)

    fresh = True                     # at the start of a line
    while at < len(content):
        if fresh and not started:
            command = _COMMAND.match(content, at)
            if command:
                at = command.end()
                parts.clear()
                line_start = 0
                setting = re.match(r"\s*SET\b.*?\b(?:DEF(?:INE)?|SCAN)\s+['\"]?(\w+|\S)", command.group(0), re.I)
                if setting:
                    define = {"OFF": None, "ON": "&"}.get(setting.group(1).upper(), setting.group(1))
                if command.group("leave"):
                    yield _Unit("leave", "")
                elif command.group("connect"):
                    yield _Unit("connect", "")
                elif command.group("run"):
                    yield _Unit("block", f"BEGIN {_substituted(_without_comments(command.group('rest')), define)}; END;")
                elif command.group("rest").rstrip().endswith("-"):      # the command goes on: so does its text
                    following = re.compile(r"\n[^\n]*").match(content, at)
                    if following and not re.search(r"\bDISABLE\b", following.group(0), re.I):
                        at = following.end()
                continue
        fresh = False
        piece = _PIECE.match(content, at)
        at = piece.end()
        if piece.lastgroup == "comment" or piece.group("comment"):
            parts.append(" " + "\n" * piece.group(0).count("\n"))
            continue
        parts.append(piece.group(0))
        if piece.group("line") or at == len(content):
            line = "".join(parts[line_start:]).strip()
            started = started or bool(line)
            fresh, whole = True, None
            if line == "/":
                del parts[line_start:]
                whole = unit()
                line_start = 0
            elif line.endswith(";") and not plsql:
                text = "".join(parts)
                plsql = bool(_BLOCK.match(text) or _STORED.match(text))
                whole = None if plsql else unit()
            line_start = len(parts)
            if not parts:
                started = plsql = False
            if whole:
                yield whole
    last = unit()
    if last:
        yield last


def _substituted(text: str, define: str | None) -> str:
    """``text`` with a hole for each substitution variable (&name, &&name.), also inside strings, where SQL*Plus
    replaces them too."""
    return re.sub(rf"(?:{re.escape(define)}){{1,2}}[\w$#]+\.?", _HOLE, text) if define else text


def _without_comments(text: str) -> str:
    return "".join(" " if m.group("comment") else m.group(0) for m in _PIECE.finditer(text))


def _blank(text: str) -> str:
    """``text`` with the contents of its string literals replaced by x, every offset kept."""
    return "".join("'" + "x" * (len(m.group(0)) - 2) + "'" if m.group("literal") else m.group(0)
                   for m in _PIECE.finditer(text))


# --- what a script does to triggers ------------------------------------------------------------------

@dataclass(frozen=True)
class _Event:
    """``trigger`` / ``table``: the name as written, dotted parts; both None: every trigger."""

    on: bool
    created: str | None = None           # CREATE TRIGGER: its object id
    trigger: tuple[str, ...] | None = None
    table: tuple[str, ...] | None = None
    block: int | None = None             # the unit that runs it as text
    risky: bool = False                  # something before it in that block can fail, and then it never runs
    loop: tuple | None = None            # a loop over the dictionary: its query and text, the same for on and off


@dataclass(frozen=True)
class _Renamed:
    what: str                            # "trigger" or "table"
    old: tuple[str, ...]
    new: str


@dataclass
class _Trigger:
    schema: str                          # canonical, as the parser folds and keeps them
    name: str
    qualified: bool                      # CREATE TRIGGER schema.name
    table: tuple[str, ...] | None
    names: set[str] = field(default_factory=set)        # its other names (ALTER TRIGGER ... RENAME TO)
    tables: set[str] = field(default_factory=set)       # its table's other names


def created_disabled(source: str) -> re.Match | None:
    """DISABLE in the header of a CREATE TRIGGER statement (``source`` masked, offsets kept)."""
    create = _CREATE_TRIGGER.search(source)
    start = create.end() if create else 0
    end = _HEADER_END.search(source, start)
    found = _CREATED_DISABLED.search(source, start)
    return found if found and (end is None or found.start() < end.start()) else None


def switched_off(source: str) -> bool:
    """Whether a trigger's own source (masked, offsets kept) says that it is disabled: in its header, or in
    an ALTER statement after it (with_state adds one, and a missing "/" leaves one there)."""
    create = _CREATE_TRIGGER.search(source)
    if create is None:
        return False
    if created_disabled(source):
        return True
    return any((m.group("state") or "").upper() == "DISABLE"
               for pattern in (_ALTER_TRIGGER, _ALTER_TABLE) for m in pattern.finditer(source, create.end()))


def trigger_states(sources: Mapping[str, str], object_ids: Iterable[str]) -> dict[str, bool]:
    """{trigger object id: whether the upload leaves it enabled}, for the triggers the parser found."""
    return trigger_history(sources, object_ids)[0]


def trigger_history(sources: Mapping[str, str], object_ids: Iterable[str]) -> tuple[dict[str, bool], frozenset[str]]:
    """trigger_states, and the triggers left enabled only because the script disables and then enables them:
    that assumes that the script ran to its ENABLE without errors, so the report says it."""
    object_ids = list(object_ids)
    if not object_ids:
        return {}, frozenset()
    units = [list(_units(content)) for content in sources.values()]
    tainted = _routines_that_disable(unit for file in units for unit in file)
    triggers: dict[str, _Trigger] = {}
    files = [list(_events(file, triggers, tainted)) for file in units]
    for renamed in [e for events in files for e in events if isinstance(e, _Renamed)]:
        for trigger in triggers.values():
            if renamed.what == "trigger" and _named(renamed.old, trigger, exact=False):
                trigger.names.add(_canonical(renamed.new))
            if renamed.what == "table" and _on(renamed.old, trigger, exact=False):
                trigger.tables.add(_canonical(renamed.new))
    left: dict[str, list[bool]] = {object_id: [] for object_id in triggers}
    again: set[str] = set()                                   # disabled since its CREATE, then enabled
    for events in files:
        states: dict[str, bool] = {}
        off_by: dict[str, _Event] = {}                        # trigger -> what disabled it last
        before: dict[tuple, dict[str, bool]] = {}             # loop -> the states it found
        failed: set[int] = set()                              # blocks with an ALTER of something unknown
        was_off: set[str] = set()                             # disabled since its CREATE
        for event in events:
            if not isinstance(event, _Event):
                continue
            affected = _affected(event, triggers)
            if not event.on:
                if event.loop:
                    before[event.loop] = dict(states)
                states |= dict.fromkeys(affected, False)
                off_by |= dict.fromkeys(affected, event)
                was_off.update(affected)
                continue
            if event.created is not None:
                was_off.difference_update(affected)
            if event.block is not None and not affected:
                failed.add(event.block)
            if event.risky or event.block in failed:          # only good for what the same block disabled
                affected = [i for i in affected if i in off_by and off_by[i].block == event.block]
            for object_id in affected:
                if event.loop is None:
                    states[object_id] = True
                elif object_id in off_by and off_by[object_id].loop == event.loop:
                    states[object_id] = before[event.loop].get(object_id, True)
        for object_id, state in states.items():
            left[object_id].append(state)
            if state and object_id in was_off:
                again.add(object_id)
    # One the units above do not show (its CREATE is inside something else): enabled only if nothing disables.
    quiet = not any(re.search(r"\bDISABLE\b", content, re.I) for content in sources.values())
    states = {i: all(left[i]) if i in left else quiet for i in object_ids}
    return states, frozenset(i for i in again if states.get(i))


def _affected(event: _Event, triggers: Mapping[str, _Trigger]) -> list[str]:
    if event.created is not None:
        return [event.created]
    matches, written = (_named, event.trigger) if event.trigger else (_on, event.table)
    if written is None:
        return list(triggers)
    found = [i for i, t in triggers.items() if matches(written, t, exact=True)]
    if event.on:
        return found
    # DISABLE: also a name in another case, and one whose schema was left out on one side and written on the
    # other. Which object Oracle means depends on who runs the script: stopping is the safe side.
    return found or [i for i, t in triggers.items() if matches(written, t, exact=False)]


def _canonical(identifier: str) -> str:
    from app.parsers.oracle_parser import oracle_canonical

    return oracle_canonical(identifier)


def _parts(written: str) -> tuple[str, ...]:
    return tuple(re.findall(_ID, written))


def _same(written: str, name: str, exact: bool) -> bool:
    a = _canonical(written)
    return a == name or (not exact and a.upper() == name.upper())


def _named(written: tuple[str, ...], trigger: _Trigger, *, exact: bool) -> bool:
    if exact:
        # After a rename the old name can belong to something else.
        return not trigger.names and _same(written[-1], trigger.name, True) and _in_schema(written, trigger.schema)
    if not any(_same(written[-1], name, False) for name in {trigger.name, *trigger.names}):
        return False
    return len(written) == 1 or not trigger.qualified or _same(written[0], trigger.schema, False)


def _on(written: tuple[str, ...], trigger: _Trigger, *, exact: bool) -> bool:
    if trigger.table is None:                                 # its table could not be read
        return not exact
    if exact:
        table = trigger.table
        schema = _canonical(table[0]) if len(table) == 2 else trigger.schema
        return not trigger.tables and _same(written[-1], _canonical(table[-1]), True) and _in_schema(written, schema)
    if not any(_same(written[-1], name, False) for name in {_canonical(trigger.table[-1]), *trigger.tables}):
        return False
    return len(written) == 1 or len(trigger.table) == 1 or _same(written[0], _canonical(trigger.table[0]), False)


def _in_schema(written: tuple[str, ...], schema: str) -> bool:
    from app.parsers.oracle_parser import UPLOAD_SCHEMA

    return (_canonical(written[0]) if len(written) == 2 else UPLOAD_SCHEMA) == schema


def _events(units: list[_Unit], triggers: dict[str, _Trigger], tainted: frozenset[str]) -> Iterator[_Event | _Renamed]:
    """What a file does to triggers, in order. Adds each CREATE TRIGGER to ``triggers``."""
    runs = own_schema = True            # until EXIT; until CONNECT or another CURRENT_SCHEMA
    for number, unit in enumerate(units):
        if unit.kind in ("leave", "connect"):
            runs, own_schema = runs and unit.kind != "leave", False
            continue
        if unit.kind != "stored" and re.search(r"\bCURRENT_SCHEMA\s*=", unit.text, re.I):
            own_schema = False
        found = list(_static(unit, triggers))
        if unit.kind == "block":
            found += [(at, replace(e, block=number) if isinstance(e, _Event) else e)
                      for at, e in _run_by_block(unit.text, tainted)]
        elif unit.kind == "sql" and _HOLE in (text := _blank(unit.text)):               # ALTER TRIGGER &t DISABLE
            found += [(0, _Event(False))] * _may_disable(text.replace(_HOLE, _NAME_HOLE))
        if unit.kind == "sql":
            found += _kept_as_text([t for t in _tokens(unit.text) if t.kind == "literal"], tainted)
            if not _RUNS_NOTHING.match(unit.text):            # SELECT f(1) FROM dual
                found += [(0, _Event(False))] * _calls(unit.text, tainted)
        for _, event in sorted(found, key=lambda pair: pair[0]):
            if isinstance(event, _Event) and event.on and event.created is None and not (
                    runs and (own_schema or len(event.trigger or event.table or ()) == 2)):
                continue
            yield event


#: Statements that name a function without calling it.
_RUNS_NOTHING = re.compile(r"\s*(?:GRANT|REVOKE|DROP|COMMENT|ALTER|CREATE(?!\s+(?:GLOBAL\s+TEMPORARY\s+)?TABLE\b|"
                           r"\s+MATERIALIZED\b))\b", re.I)


def _static(unit: _Unit, triggers: dict[str, _Trigger]) -> Iterator[tuple[int, _Event | _Renamed]]:
    from app.contracts.object_ids import make_object_id
    from app.parsers.oracle_parser import (
        CREATE_PATTERN,
        DEFAULT_SCHEMA,
        UPLOAD_SCHEMA,
        extract_trigger_metadata,
        normalize_name,
    )

    text = _blank(unit.text)
    if not re.search(r"TRIGGER|\bRENAME\b", text, re.I):
        return
    creates = [m for m in CREATE_PATTERN.finditer(text) if m.group("kind").upper() == "TRIGGER"]
    for i, create in enumerate(creates):
        source = text[create.start():creates[i + 1].start() if i + 1 < len(creates) else None]
        written = create.group("schema")
        try:
            object_id = make_object_id("trigger", normalize_name(create.group("name")),
                                       schema=normalize_name(written) if written else DEFAULT_SCHEMA)
        except ValueError:
            continue                                          # the parser refuses it, or never saw it
        meta = extract_trigger_metadata(source)
        triggers[object_id] = _Trigger(_canonical(written) if written else UPLOAD_SCHEMA,
                                       _canonical(create.group("name")), bool(written),
                                       _parts(meta["table_reference"]) if meta else None)
        yield create.start(), _Event(created_disabled(source) is None, created=object_id)
    yield from _alters(text)


def _alters(text: str) -> Iterator[tuple[int, _Event | _Renamed]]:
    """The ALTER TRIGGER, ALTER TABLE and RENAME statements in ``text`` (literals blanked)."""
    for kind, pattern in (("trigger", _ALTER_TRIGGER), ("table", _ALTER_TABLE), ("table", _RENAME)):
        for match in pattern.finditer(text):
            name = _parts(match.group("name"))
            if match.group("new"):
                yield match.start(), _Renamed(kind, name, match.group("new"))
                continue
            on = match.group("state").upper() == "ENABLE"
            # ENABLE counts only as a statement of its own, not after some other text (a REM or PROMPT line).
            if not on or not text[:match.start()].rpartition(";")[2].strip():
                yield match.start(), _Event(on, **{kind: name})


# --- SQL given as text ----------------------------------------------------------------------------------

_NAME_HOLE = "\1"    # a variable that cannot hold a space, as far as the block shows: a name
_TOKEN = re.compile(rf"\s*(?:(?P<literal>(?:{_Q})|n?'(?:[^']|'')*')|(?P<word>\"[^\"]*\"|[^\W\d][\w$#]*)"
                    r"|(?P<op>:=|\|\||\S))", re.S | re.I)


@dataclass(frozen=True)
class _Token:
    kind: str
    text: str        # a word in upper case; a literal as its value
    at: int


def _tokens(text: str) -> list[_Token]:
    found, at = [], 0
    while match := _TOKEN.match(text, at):
        at = match.end()
        kind = "literal" if match.group("literal") else "word" if match.group("word") else "op"
        value = match.group(kind)
        if kind == "word":
            value = value.strip('"').upper()
        elif kind == "literal":
            value = value.lstrip("nN")
            value = value[3:-2] if value[0] in "qQ" else value[1:-1].replace("''", "'")
        found.append(_Token(kind, value, match.start(kind)))
    return found


def _run_by_block(text: str, tainted: frozenset[str]) -> list[tuple[int, _Event | _Renamed]]:
    """What the SQL a block runs as text does to triggers."""
    tokens = _tokens(text)
    constants, names = _Constants(tokens), _names_only(tokens)
    found: list[tuple[int, _Event | _Renamed]] = []
    read: set[int] = set()                                    # literals whose use is understood
    # ENABLE certainly runs when it stands in the block itself and nothing can leave the block before it.
    words = {t.text for t in tokens if t.kind == "word"}
    straight = not words & {"EXCEPTION", "RETURN", "GOTO", "RAISE", "RAISE_APPLICATION_ERROR", "PROCEDURE", "FUNCTION"}
    depth, loops = 0, {}
    for i, token in enumerate(tokens):
        if token.kind != "word":
            if token.text == _HOLE and i and tokens[i - 1].text in (";", "BEGIN", "THEN", "ELSE", "LOOP"):
                found.append((token.at, _Event(False)))
            continue
        if token.text in ("BEGIN", "IF", "CASE", "LOOP", "END") and not (i and tokens[i - 1].text in (".", "END")):
            depth += -1 if token.text == "END" else 1
        if token.text == "FOR" and straight and depth == 1 and (loop := _dictionary_loop(tokens, i)):
            loops[loop[0]] = _Event(loop[1], loop=loop[2])
        expression = _run_text(tokens, i)
        if expression is None:
            continue
        if i in loops:
            read |= {k for k, _ in expression}
            found.append((token.at, replace(loops[i], risky=_can_fail_before(tokens, i))))
            continue
        sql, used = _value(expression, constants, names)
        read |= used
        events = _by_text(sql, tainted)
        risky = _can_fail_before(tokens, i)
        found += [(token.at, replace(e, risky=risky or e.risky) if isinstance(e, _Event) else e) for e in events
                  if not (isinstance(e, _Event) and e.on) or (straight and depth == 1)]
    # Literals handed to something else (a scheduler, a helper routine) may still be run.
    rest = [t for i, t in enumerate(tokens) if t.kind == "literal" and i not in read]
    found += _kept_as_text(rest, tainted)
    for operands in _joined(tokens):
        sql, used = _value(operands, constants, names)
        if not used <= read and (_HOLE in sql or _NAME_HOLE in sql or len(used) > 1) and not sql.startswith(_HOLE):
            found += [(operands[0][1].at, _Event(False))] * _may_disable(sql)
        elif not used <= read or sql.startswith(_HOLE):       # UPPER('alter trigger t ') || 'DISABLE'
            pieces = "".join(t.text if t.kind == "literal" else _value([(k, t)], constants, names)[0]
                             for k, t in operands if t.kind in ("literal", "word"))
            found += [(operands[0][1].at, _Event(False))] * bool(_UNNAMED.search(pieces))
    if _calls(text, tainted):
        found.append((0, _Event(False)))
    return found


def _joined(tokens: list[_Token]) -> Iterator[list[tuple[int, _Token]]]:
    """Each argument, column or assigned value in a block that joins text with ||."""
    levels: list[list[tuple[int, _Token]]] = [[]]
    for i, token in enumerate(tokens):
        opening = token.kind == "op" and token.text == "("
        closing = token.kind == "op" and token.text == ")"
        ends = token.kind == "op" and token.text in (",", ";", ":=") or token.kind == "word" and token.text in (
            "SELECT", "FROM", "INTO", "WHERE", "IMMEDIATE", "THEN", "BEGIN", "LOOP", "ELSE", "RETURN")
        if not (ends or closing):
            for level in levels:
                level.append((i, token))
        if opening:
            levels.append([])
        elif ends or closing:
            part = levels[-1]
            if any(t.text == "||" for _, t in part):
                yield part
            if closing and len(levels) > 1:
                levels.pop()
                levels[-1].append((i, token))
            else:
                levels[-1] = []


def _kept_as_text(literals: list[_Token], tainted: frozenset[str]) -> list[tuple[int, _Event | _Renamed]]:
    """DISABLE statements in literals that nothing here is seen to run: a queue table, a helper routine, or a
    query that writes a script (SELECT 'ALTER TRIGGER ' || trigger_name || ' DISABLE;' FROM user_triggers)."""
    whole = [t for t in literals if _UNNAMED.search(t.text)
             or _HOLE in t.text and re.match(r"\s*ALTER\s+T", t.text, re.I) and _may_disable(t.text)]
    found = [(t.at, e) for t in whole for e in _by_text(t.text, tainted) or [_Event(False)]
             if isinstance(e, _Event) and not e.on]
    if not whole and _UNNAMED.search(" ".join(t.text for t in literals)):
        found.append((literals[0].at, _Event(False)))
    return found


def _run_text(tokens: list[_Token], i: int) -> list[tuple[int, _Token]] | None:
    """The expression that is run as SQL by the call that starts at token ``i``, if one does."""
    following = [t.text for t in tokens[i + 1:i + 4]]
    if tokens[i].text == "EXECUTE" and following[:1] == ["IMMEDIATE"]:
        start, stops, position = i + 2, {"INTO", "USING", "RETURNING", "RETURN", "BULK"}, 0
    elif tokens[i].text == "DBMS_SQL" and following == [".", "PARSE", "("]:
        start, stops, position = i + 4, set(), 1
    elif tokens[i].text == "DBMS_UTILITY" and following == [".", "EXEC_DDL_STATEMENT", "("]:
        start, stops, position = i + 4, set(), 0
    else:
        return None
    depth, found = 0, []
    for k in range(start, len(tokens)):
        token = tokens[k]
        if token.kind == "op" and token.text == ")" and depth == 0 or token.text == ";" and token.kind == "op":
            break
        if depth == 0 and token.kind == "word" and token.text in stops:
            break
        if depth == 0 and token.kind == "op" and token.text == ",":
            if position == 0:
                break
            position, found = position - 1, []
            continue
        depth += (token.kind == "op") * ((token.text == "(") - (token.text == ")"))
        found.append((k, token))
    return found


def _dictionary_loop(tokens: list[_Token], i: int) -> tuple[int, bool, tuple] | None:
    """FOR r IN (SELECT ... FROM user_triggers ...) LOOP EXECUTE IMMEDIATE 'ALTER ...' || r.name || ' DISABLE'; END
    LOOP: (where it runs the text, whether that enables, what an ENABLE loop must share with a DISABLE loop to
    undo it). None for a query whose rows can be others the second time (STATUS = 'ENABLED', a variable)."""
    record = tokens[i + 1].text if i + 1 < len(tokens) else ""
    if [t.text for t in tokens[i + 2:i + 5]] != ["IN", "(", "SELECT"]:
        return None
    end = next((k for k in range(i + 5, len(tokens)) if tokens[k].kind == "op" and tokens[k].text in "();"), None)
    if end is None or [t.text for t in tokens[end:end + 4]] != [")", "LOOP", "EXECUTE", "IMMEDIATE"]:
        return None
    query, run = tokens[i + 4:end], end + 2
    expression = [t for _, t in _run_text(tokens, run) or []]
    after = run + 2 + len(expression)
    if [t.text for t in tokens[after:after + 4]] != [";", "END", "LOOP", ";"]:
        return None
    text, fields = "", set()
    for k, token in enumerate(expression):
        if token.kind == "literal":
            text += token.text
        elif token.text == record and k + 2 < len(expression) and expression[k + 1].text == ".":
            text += f"{_NAME_HOLE}{expression[k + 2].text}{_NAME_HOLE}"
            fields.add(expression[k + 2].text)
        elif not (token.text in ("||", ".") or k > 1 and expression[k - 1].text == "."):
            return None
    known = {t.text for t in query if t.kind == "word"} - fields
    sources = [b.text for a, b in zip(query, query[1:], strict=False) if a.text == "FROM"]
    hole = f"{_NAME_HOLE}[^{_NAME_HOLE}]+{_NAME_HOLE}"
    found = re.fullmatch(rf'\s*(ALTER\s+(?:TRIGGER|TABLE)\s+(?:"?{hole}"?\s*\.\s*)?"?{hole}"?)\s+(ENABLE|DISABLE)'
                         r"(\s+ALL\s+TRIGGERS)?\s*", text, re.I)
    if (found is None or not known <= _LOOP_WORDS or fields & {"STATUS"} or len(sources) != 1
            or not re.fullmatch("(?:USER|ALL|DBA)_(?:TRIGGERS|TABLES)", sources[0]) or any(_HOLE in t.text for t in query)
            or (found.group(1).split()[1].upper() == "TABLE") != bool(found.group(3))):
        return None
    shared = (tuple(t.text for t in query), " ".join(found.group(1).upper().split()))
    return run, found.group(2).upper() == "ENABLE", shared


_LOOP_WORDS = frozenset(
    "SELECT DISTINCT FROM WHERE AND OR NOT IN LIKE IS NULL ORDER BY AS USER USER_TRIGGERS ALL_TRIGGERS DBA_TRIGGERS "
    "USER_TABLES ALL_TABLES DBA_TABLES TRIGGER_NAME TABLE_NAME OWNER TABLE_OWNER".split())


def _can_fail_before(tokens: list[_Token], i: int) -> bool:
    """Whether the block has anything before token ``i`` but NULL, other ALTER TRIGGER / TABLE ... TRIGGERS texts
    written out, and loops that run them."""
    if any(t.kind == "op" and t.text == ":=" or t.kind == "word" and t.text == "DEFAULT" for t in tokens[:i]):
        return True
    begin = next((k for k in range(i) if tokens[k].kind == "word" and tokens[k].text == "BEGIN"), i)
    k = begin + 1
    while k < i:
        texts = [t.text for t in tokens[k:k + 2]]
        if texts == ["NULL", ";"]:
            k += 2
        elif tokens[k].text == "FOR" and (loop := _dictionary_loop(tokens, k)):
            if loop[0] == i:
                return False
            k = next(n for n in range(loop[0], len(tokens)) if tokens[n].text == "END") + 3
        elif texts == ["EXECUTE", "IMMEDIATE"] and len(tokens) > k + 3 and tokens[k + 2].kind == "literal" \
                and tokens[k + 3].text == ";" and any(isinstance(e, _Event) for _, e in _alters(_blank(tokens[k + 2].text))):
            k += 4
        else:
            return True
    return False


#: An assignment: where it starts and ends, and the tokens of its value.
_Assignment = tuple[int, int, list[tuple[int, _Token]]]


class _Constants:
    """What the variables of a block hold where they are used: one assigned once, or one assigned only in the
    block itself (not in a branch or a loop), and used in nothing that could change them."""

    def __init__(self, tokens: list[_Token]):
        values: dict[str, list[_Assignment]] = {}
        spoiled: set[str] = set()
        allowed: set[int] = set()
        words = {t.text for t in tokens if t.kind == "word"}
        ordered = (not words & {"EXCEPTION", "GOTO", "PROCEDURE", "FUNCTION"}
                   and not any(t.text == "DECLARE" for t in tokens[1:]))       # a variable of that name inside
        nested: set[str] = set()
        depth = 0
        for i, token in enumerate(tokens):
            if token.kind == "word" and token.text in ("BEGIN", "IF", "CASE", "LOOP", "END") \
                    and not (i and tokens[i - 1].text in (".", "END")):
                depth += -1 if token.text == "END" else 1
            if token.kind == "op" and token.text == ":=":
                start = i - 1
                if tokens[start].text == ")" or tokens[start].kind != "word" or _has_type(tokens, i):
                    while start > 0 and tokens[start - 1].text not in (";", "DECLARE", "IS", "AS"):
                        start -= 1                            # name [CONSTANT] type(size) := value
                name, value, end = tokens[start].text, [], i
                for end in range(i + 1, len(tokens)):
                    if tokens[end].kind == "op" and tokens[end].text == ";":
                        break
                    value.append((end, tokens[end]))
                if depth > 1:
                    nested.add(name)
                values.setdefault(name, []).append((start, end, value))
                allowed |= {start, *(k for k, t in value if not _called(tokens, k))}
            expression = _run_text(tokens, i) if token.kind == "word" else None
            allowed |= {k for k, t in expression or []}
        for i, token in enumerate(tokens):
            if any(0 <= k < len(tokens) and tokens[k].text == "||" for k in (i - 1, i + 1)):
                continue                                      # part of a longer text: only read
            if 0 < i < len(tokens) - 1 and tokens[i - 1].text in (";", "DECLARE", "IS", "AS") \
                    and tokens[i + 1].kind == "word":
                continue                                      # its declaration
            if token.kind == "word" and token.text in values and i not in allowed:
                spoiled.add(token.text)
        self.values = {name: found for name, found in values.items() if name not in spoiled
                       and (len(found) == 1 or ordered and name not in nested)}

    def at(self, name: str, i: int) -> _Assignment | None:
        """The assignment whose value ``name`` has at token ``i``."""
        found = self.values.get(name, [])
        if len(found) == 1:
            return found[0]
        return next((a for a in reversed(found) if a[1] < i), None)


def _has_type(tokens: list[_Token], assign: int) -> bool:
    """Whether := follows a declaration (name type := ...), not a statement's target."""
    return assign >= 2 and tokens[assign - 2].kind == "word" and tokens[assign - 2].text not in (
        "BEGIN", "THEN", "ELSE", "LOOP", "DECLARE") or assign >= 2 and tokens[assign - 2].text == "%"


def _called(tokens: list[_Token], i: int) -> bool:
    """Whether token ``i`` stands inside brackets, so that a function could be given it."""
    depth = 0
    while i > 0 and tokens[i].text != ";":
        i -= 1
        if tokens[i].kind == "op":
            depth += (tokens[i].text == "(") - (tokens[i].text == ")")
    return depth > 0


def _names_only(tokens: list[_Token]) -> frozenset[str]:
    """The words of a block that hold no text with a space or a quote that the block itself puts there: they
    are not in a statement with such a literal (an assignment, a query, a call), nor with CHR()."""
    spoiled, statement, wide = set(), set(), False
    executed = {k for i, t in enumerate(tokens) if t.kind == "word" for k, _ in _run_text(tokens, i) or []}
    for i, token in enumerate(tokens):
        if token.kind == "word":
            statement.add(token.text)
            wide = wide or token.text in ("CHR", "NCHR", "UNISTR")
        elif token.kind == "literal":
            wide = wide or i not in executed and re.search(r"[\s\"/]", token.text) is not None
        if token.kind == "op" and token.text == ";" or token.text == "LOOP" or i == len(tokens) - 1:
            spoiled |= statement if wide else set()
            statement, wide = set(), False
    return frozenset({t.text for t in tokens if t.kind == "word"} - spoiled)


def _value(expression: list[tuple[int, _Token]], constants: _Constants, names: frozenset[str],
           seen: frozenset[int] = frozenset()) -> tuple[str, set[int]]:
    """The text of literals and constants joined with ||, with a hole for everything else, and the literals
    in it that were read."""
    while len(expression) > 2 and expression[0][1].text == "(" and expression[0][1].kind == "op" \
            and _closing(expression) == len(expression) - 1:
        expression = expression[1:-1]
    operands, depth = [[]], 0
    for item in expression:
        token = item[1]
        if token.kind == "op":
            depth += (token.text == "(") - (token.text == ")")
            if token.text == "||" and depth == 0:
                operands.append([])
                continue
        operands[-1].append(item)
    text, read = "", set()
    for operand in operands:
        if len(operand) == 1 and operand[0][1].kind == "literal":
            text += operand[0][1].text
            read.add(operand[0][0])
        elif len(operand) == 1 and operand[0][1].kind == "word" and (
                assigned := constants.at(operand[0][1].text, operand[0][0])) and assigned[0] not in seen:
            inner, used = _value(assigned[2], constants, names, seen | {assigned[0]})
            text += inner
            read |= used
        elif len(operand) > 2 and operand[0][1].text == "(" and _closing(operand) == len(operand) - 1:
            inner, used = _value(operand, constants, names, seen)
            text += inner
            read |= used
        elif operand and all(t.kind == "word" and t.text in names or t.kind == "op" and t.text == "."
                             for _, t in operand):
            text += _NAME_HOLE
        else:
            text += _HOLE
    return text, read


def _closing(expression: list[tuple[int, _Token]]) -> int:
    depth = 0
    for i, (_, token) in enumerate(expression):
        if token.kind == "op":
            depth += (token.text == "(") - (token.text == ")")
            if depth == 0:
                return i
    return -1


def _by_text(sql: str, tainted: frozenset[str]) -> list[_Event | _Renamed]:
    """What one SQL text does to triggers."""
    sql = _without_comments(sql)
    if _HOLE in sql or _NAME_HOLE in sql:
        return [_Event(False)] if _may_disable(sql) else []
    if _BLOCK.match(sql):
        return [e for _, e in sorted(_run_by_block(sql, tainted), key=lambda pair: pair[0])]
    if _calls(sql, tainted) and re.match(r"\s*CALL\b", sql, re.I):
        return [_Event(False)]
    return [e for _, e in sorted(_alters(_blank(sql)), key=lambda pair: pair[0])]


_WORDS = re.compile(rf'(?:"[^"]*"|[\w$#{_HOLE}{_NAME_HOLE}])+|\S')
#: What ALTER TABLE t DISABLE can be about other than triggers.
_NOT_TRIGGERS = frozenset("CONSTRAINT PRIMARY UNIQUE ROW TABLE VALIDATE NOVALIDATE".split())

#: How ALTER TRIGGER and ALTER TABLE go on after the name, other than with DISABLE.
_OTHER_ACTIONS = frozenset(
    "ENABLE COMPILE RENAME EDITIONABLE NONEDITIONABLE ADD MODIFY DROP MOVE TRUNCATE SET SHRINK SPLIT MERGE EXCHANGE "
    "LOGGING NOLOGGING CACHE NOCACHE PARALLEL NOPARALLEL COMPRESS NOCOMPRESS ROW READ ALLOCATE DEALLOCATE INITRANS "
    "PCTFREE PCTUSED STORAGE COALESCE FLASHBACK NO INMEMORY RESULT_CACHE".split())


def _may_disable(sql: str) -> bool:
    """Whether a text with holes may be ALTER TRIGGER ... DISABLE or ALTER TABLE ... DISABLE ALL TRIGGERS, or a
    block that runs one."""
    words = [w.upper() for w in _WORDS.findall(sql)]

    def word(i: int) -> str:
        return words[i] if i < len(words) else _HOLE

    def may_start(i: int, *names: str) -> bool | None:
        """Whether word ``i`` can become one of ``names``; None: it is known."""
        known = re.split(f"[{_HOLE}{_NAME_HOLE}]", word(i))
        return None if len(known) == 1 else any(name.startswith(known[0]) for name in names)
    first = may_start(0, "ALTER", "BEGIN", "DECLARE", "CALL")
    if first is not None:
        return first
    if word(0) != "ALTER":
        return word(0) in ("BEGIN", "DECLARE")
    second = may_start(1, "TRIGGER", "TABLE")
    if second is not None:
        return second
    if word(1) not in ("TRIGGER", "TABLE"):
        return False
    at = 2 + 2 * (word(2) == "IF" and word(3) == "EXISTS")
    while word(at + 1) == ".":
        at += 2
    if _HOLE in "".join(words[2:at + 1]) or sql.count('"') % 2:
        return True                                           # more than a name can be in it
    action, rest = may_start(at + 1, "DISABLE"), words[at + 1:]
    if action is not None:                                    # DISABLE, or no action at all: not a name before it
        return action or not may_start(at + 1, *_OTHER_ACTIONS)
    if word(at + 1) not in _OTHER_ACTIONS and word(at + 1) != "DISABLE":
        return True                                           # not how the statement goes on after its name
    if word(1) == "TRIGGER" or "DISABLE" not in rest:
        return word(at + 1) == "DISABLE"
    return word(at + 2 + rest.index("DISABLE")) not in _NOT_TRIGGERS


def _calls(text: str, routines: frozenset[str]) -> bool:
    return bool(routines) and any(t.kind == "word" and t.text in routines for t in _tokens(text))


def _routines_that_disable(units: Iterable[_Unit]) -> frozenset[str]:
    """The stored routines and views (upper case; a package by its own name) that run text which may disable a trigger,
    themselves or through one another."""
    stored: list[tuple[str, list[_Token], str]] = []
    for unit in units:
        if unit.kind != "stored":
            if view := _VIEW.match(unit.text):                # it calls what its query names
                stored.append((view.group("name").strip('"').upper(), _tokens(unit.text), ""))
            continue
        if re.search(r"\bTRIGGER\b", unit.text[:80], re.I) and _CREATE_TRIGGER.match(unit.text.lstrip()):
            continue                                          # nobody calls a trigger
        stored.append((_STORED.match(unit.text).group("name").strip('"').upper(), _tokens(unit.text), unit.text))
    found = {name for name, tokens, text in stored if any(isinstance(e, _Event) and not e.on
                                                          for _, e in _run_by_block(text, frozenset()))}
    grew = bool(found)
    while grew:
        grew = False
        for name, tokens, _ in stored:
            if name not in found and any(t.kind == "word" and t.text in found for t in tokens):
                found.add(name)
                grew = True
    return frozenset(found)


def with_state(source: str, name: str, enabled: bool) -> str:
    """A trigger's source as the upload leaves the trigger: followed by an ALTER TRIGGER ... DISABLE when it
    is off, so that whoever reads the source sees it; without DISABLE in its header when it was enabled
    later. No line moves."""
    from app.migration.features import mask_oracle

    try:
        masked = mask_oracle(source, keep_positions=True)
    except ValueError:
        return source
    if enabled:
        header = created_disabled(masked)
        return source if header is None else source[:header.start()] + " " * 7 + source[header.end():]
    return source if switched_off(masked) else f"{source}\n\nALTER TRIGGER {name} DISABLE;"
