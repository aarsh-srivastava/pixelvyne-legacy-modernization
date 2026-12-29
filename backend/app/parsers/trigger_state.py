"""OC-35: whether the upload leaves a trigger switched off.

Oracle keeps a disabled trigger but never fires it. Three statements decide:

    CREATE TRIGGER x ... DISABLE ...
    ALTER TRIGGER x ENABLE | DISABLE
    ALTER TABLE t ENABLE | DISABLE ALL TRIGGERS

Within a file the last one wins, as when Oracle runs the script. Between files nothing says which runs
first (the analysis never depends on the upload's file order), so a trigger that any file leaves disabled
counts as disabled: it goes to a person rather than being created switched on.

A statement kept in a string outside stored code (EXECUTE IMMEDIATE 'ALTER TRIGGER x DISABLE' in a script's
anonymous block) counts too when it disables; when its name is put together at run time it counts for every
trigger. The same in a stored routine only happens when somebody calls it, and dynamic SQL is already review.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

_ID = r'(?:"[^"]+"|[\w$#]+)'
_NAME = rf"(?:IF\s+EXISTS\s+)?(?P<name>{_ID}(?:\s*\.\s*{_ID})?)"
_GAP = r'(?:\s+|(?<="))'
_ALTER_TRIGGER = re.compile(
    rf"\bALTER\s+TRIGGER\s*{_NAME}{_GAP}(?:(?P<state>ENABLE|DISABLE)\b|RENAME\s+TO\s*(?P<new>{_ID}))", re.I)
_ALTER_TABLE = re.compile(
    rf"\bALTER\s+TABLE\s*{_NAME}{_GAP}(?:(?!\bALTER\b)[^;])*?\b(?P<state>ENABLE|DISABLE)\s+ALL\s+TRIGGERS\b", re.I)
_UNNAMED = re.compile(r"\bALTER\s+TRIGGER\b.*\bDISABLE\b|\bDISABLE\s+ALL\s+TRIGGERS\b", re.I | re.S)
#: DISABLE in a trigger's header stands right before WHEN (...) or the body; elsewhere it is a name.
_CREATED_DISABLED = re.compile(
    r"(?<![\w$#\".])(?<!\bON\s)(?<!\bOF\s)DISABLE(?=\s+(?:WHEN|DECLARE|BEGIN|CALL|COMPOUND)\b|\s*<<)", re.I)
_HEADER_END = re.compile(r"\b(?:DECLARE|BEGIN|COMPOUND)\b", re.I)
_COMMENTS = re.compile(r"""('(?:''|[^'])*'|"(?:""|[^"])*")|--[^\n]*|/\*.*?\*/""", re.S)


@dataclass(frozen=True)
class _Event:
    """``trigger`` / ``table``: the name as written, dotted parts; both None: every trigger."""

    on: bool
    created: str | None = None           # CREATE TRIGGER: its object id
    trigger: tuple[str, ...] | None = None
    table: tuple[str, ...] | None = None


@dataclass
class _Trigger:
    schema: str                          # canonical, as the parser folds and keeps them
    name: str
    table: tuple[str, ...] | None
    names: set[str] = field(default_factory=set)       # its names after ALTER TRIGGER ... RENAME TO


def created_disabled(source: str) -> re.Match | None:
    """DISABLE in the header of a CREATE TRIGGER statement (``source`` masked, offsets kept)."""
    end = _HEADER_END.search(source)
    found = _CREATED_DISABLED.search(source)
    return found if found and (end is None or found.start() < end.start()) else None


def switched_off(source: str) -> bool:
    """Whether a trigger's own source (masked, offsets kept) says that it is disabled: in its header, or in
    an ALTER statement after it (disabled_triggers adds one, and a missing "/" leaves one there)."""
    if created_disabled(source):
        return True
    return any(m.group("state") and m.group("state").upper() == "DISABLE"
               for pattern in (_ALTER_TRIGGER, _ALTER_TABLE) for m in pattern.finditer(source))


def trigger_states(sources: Mapping[str, str]) -> dict[str, bool]:
    """{trigger object id: whether the upload leaves it enabled}."""
    triggers: dict[str, _Trigger] = {}
    files = [list(_events(content, triggers)) for content in sources.values()]
    for events in files:
        for event in events:                                  # renames first: they only add a name
            if isinstance(event, tuple):
                old, new = event
                for trigger in triggers.values():
                    if _is_trigger(old, trigger, exact=False):
                        trigger.names.add(_canonical(new))
    states = {}
    for object_id, trigger in triggers.items():
        left = [state for events in files if (state := _left_by(events, object_id, trigger)) is not None]
        states[object_id] = all(left)
    return states


def _left_by(events: list, object_id: str, trigger: _Trigger) -> bool | None:
    state = None
    for event in events:
        if isinstance(event, tuple):
            continue
        if event.created is not None:
            applies = event.created == object_id
        elif event.trigger is not None:
            applies = _is_trigger(event.trigger, trigger, exact=event.on)
        elif event.table is not None:
            applies = _is_table(event.table, trigger, exact=event.on)
        else:
            applies = True
        if applies:
            state = event.on
    return state


def _canonical(identifier: str) -> str:
    from app.parsers.oracle_parser import oracle_canonical

    return oracle_canonical(identifier)


def _parts(written: str) -> tuple[str, ...]:
    return tuple(re.findall(_ID, re.sub(r"(?i)^IF\s+EXISTS\s+", "", written)))


def _same(a: str, b: str, exact: bool) -> bool:
    """Names compared as Oracle does; when ``exact`` is off (DISABLE) also with another case in quotes:
    stopping a trigger is the safe side."""
    return a == b or (not exact and a.upper() == b.upper())


def _is_trigger(written: tuple[str, ...], trigger: _Trigger, *, exact: bool) -> bool:
    from app.parsers.oracle_parser import UPLOAD_SCHEMA

    schema = _canonical(written[0]) if len(written) == 2 else UPLOAD_SCHEMA
    name = _canonical(written[-1])
    return _same(schema, trigger.schema, exact) and any(_same(name, n, exact) for n in {trigger.name, *trigger.names})


def _is_table(written: tuple[str, ...], trigger: _Trigger, *, exact: bool) -> bool:
    from app.parsers.oracle_parser import UPLOAD_SCHEMA

    if trigger.table is None:                                 # its table could not be read
        return not exact
    if not _same(_canonical(written[-1]), _canonical(trigger.table[-1]), exact):
        return False
    schema = _canonical(written[0]) if len(written) == 2 else UPLOAD_SCHEMA
    if len(trigger.table) == 2:
        return _same(schema, _canonical(trigger.table[0]), exact)
    # CREATE TRIGGER hr.trg ... ON emp: HR's emp or the upload schema's
    return schema == UPLOAD_SCHEMA == trigger.schema if exact else schema in (UPLOAD_SCHEMA, trigger.schema)


def _events(content: str, triggers: dict[str, _Trigger]) -> Iterator[_Event | tuple]:
    """What ``content`` does to triggers, in order; a (old name, new name) pair for a rename. Adds each
    CREATE TRIGGER to ``triggers``."""
    from app.contracts.object_ids import make_object_id
    from app.migration.features import mask_oracle
    from app.parsers.oracle_parser import (
        CREATE_PATTERN,
        DEFAULT_SCHEMA,
        UPLOAD_SCHEMA,
        extract_trigger_metadata,
        normalize_name,
        split_statements,
    )

    # A comment is a space here: ALTER TRIGGER x/* c */DISABLE.
    text = _COMMENTS.sub(lambda m: m.group(1) or " " + "\n" * m.group(0).count("\n"), content)
    if not re.search(r"\bTRIGGER", text, re.I):
        return
    for statement in split_statements(text):
        try:
            masked = mask_oracle(statement, keep_positions=True)
        except ValueError:                                    # unreadable: searched as written
            masked = statement
        found: list[tuple[int, _Event | tuple]] = []
        create = CREATE_PATTERN.search(statement)
        if create and create.group("kind").upper() == "TRIGGER":
            written = create.group("schema")
            schema = _canonical(written) if written else UPLOAD_SCHEMA
            object_id = make_object_id("trigger", normalize_name(create.group("name")),
                                       schema=normalize_name(written) if written else DEFAULT_SCHEMA)
            meta = extract_trigger_metadata(statement)
            triggers[object_id] = _Trigger(schema, _canonical(create.group("name")),
                                           _parts(meta["table_reference"]) if meta else None)
            found.append((create.start(), _Event(created_disabled(masked[create.start():]) is None, created=object_id)))
        for match in _ALTER_TRIGGER.finditer(masked):
            name = _parts(match.group("name"))
            found.append((match.start(), (name, match.group("new")) if match.group("new")
                          else _Event(match.group("state").upper() == "ENABLE", trigger=name)))
        for match in _ALTER_TABLE.finditer(masked):
            found.append((match.start(), _Event(match.group("state").upper() == "ENABLE",
                                                table=_parts(match.group("name")))))
        if create is None and masked != statement and (hidden := _UNNAMED.search(statement)) \
                and not _UNNAMED.search(masked):              # in a string of an anonymous block
            named = [_Event(False, **{kind: _parts(m.group("name"))})
                     for kind, pattern in (("trigger", _ALTER_TRIGGER), ("table", _ALTER_TABLE))
                     for m in pattern.finditer(statement) if (m.group("state") or "").upper() == "DISABLE"]
            found += [(hidden.start(), event) for event in named or [_Event(False)]]
        yield from (event for _, event in sorted(found, key=lambda pair: pair[0]))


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
