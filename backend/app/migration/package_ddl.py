"""The tables and sequences a package uses, as strictly read as its code (package_reader.py).

A package body compiles only when what it uses exists as it was read. So this module refuses a table or sequence that
Oracle would not create, and follows the statements that change one after its CREATE: DROP, RENAME and ALTER TABLE.
What is not known is refused, never guessed. Not read: statements that a script runs as text (EXECUTE IMMEDIATE).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from app.contracts import IRObject, ObjectType, default_schema, parse_object_id
from app.config import settings
from app.migration.features import mask_oracle
from app.migration.package_reader import NotUnderstood, World, _declared_name, _Tokens, canonical

_NAME = r'(?:"[^"]+"|[\w$#]+)'
_PATH = rf"(?P<name>{_NAME}(?:\s*\.\s*{_NAME})?)"
_CHANGE = re.compile(
    rf"(?:^|;)[ \t]*(?P<what>DROP\s+(?P<kind>TABLE|SEQUENCE|(?:MATERIALIZED\s+)?VIEW|FUNCTION|PROCEDURE|"
    rf"PACKAGE(?:\s+BODY)?)\s+(?:IF\s+EXISTS\s+)?|ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?|RENAME\s+)(?<=[\s]){_PATH}"
    r"(?P<rest>[^;]*?)(?=;|^[ \t]*/[ \t]*$|\Z)", re.I | re.M)
_COMMAND_LINE = re.compile(r"^[ \t]*(?:REM(?:ARK)?|PRO(?:M(?:P(?:T)?)?)?)(?=[ \t]|$)[^\n]*", re.I | re.M)
_CREATE = re.compile(r"^[ \t]*CREATE\b", re.I | re.M)

#: Words SQL takes for itself: no column can have one as its name without quotes.
_SQL_RESERVED = frozenset("""
    ACCESS ADD ALL ALTER AND ANY AS ASC AUDIT BETWEEN BY CHAR CHECK CLUSTER COLUMN COLUMN_VALUE COMMENT COMPRESS CONNECT
    CREATE CURRENT DATE DECIMAL DEFAULT DELETE DESC DISTINCT DROP ELSE EXCLUSIVE EXISTS FILE FLOAT FOR FROM GRANT GROUP
    HAVING IDENTIFIED IMMEDIATE IN INCREMENT INDEX INITIAL INSERT INTEGER INTERSECT INTO IS LEVEL LIKE LOCK LONG
    MAXEXTENTS MINUS MLSLABEL MODE MODIFY NESTED_TABLE_ID NOAUDIT NOCOMPRESS NOT NOWAIT NULL NUMBER OF OFFLINE ON ONLINE
    OPTION OR ORDER PCTFREE PRIOR PUBLIC RAW RENAME RESOURCE REVOKE ROW ROWID ROWNUM ROWS SELECT SESSION SET SHARE SIZE
    SMALLINT START SUCCESSFUL SYNONYM SYSDATE TABLE THEN TO TRIGGER UID UNION UNIQUE UPDATE USER VALIDATE VALUES VARCHAR
    VARCHAR2 VIEW WHENEVER WHERE WITH""".split())
#: Column types: name -> (a size is needed, the largest size or None when it takes none).
_TYPES = {"NUMBER": (False, 38), "NUMERIC": (False, 38), "DECIMAL": (False, 38), "DEC": (False, 38), "FLOAT": (False, 126),
          "INTEGER": (False, None), "INT": (False, None), "SMALLINT": (False, None), "REAL": (False, None),
          "VARCHAR2": (True, 4000), "VARCHAR": (True, 4000), "NVARCHAR2": (True, 2000), "CHAR": (False, 2000),
          "NCHAR": (False, 1000), "RAW": (True, 2000), "DATE": (False, None), "TIMESTAMP": (False, 9), "CLOB": (False, None),
          "NCLOB": (False, None), "BLOB": (False, None), "BINARY_FLOAT": (False, None), "BINARY_DOUBLE": (False, None),
          "ROWID": (False, None), "UROWID": (False, 4000), "XMLTYPE": (False, None)}
_AFTER_TYPE = frozenset("DEFAULT NOT NULL CONSTRAINT PRIMARY UNIQUE CHECK REFERENCES GENERATED AS ENABLE DISABLE VISIBLE "
                        "SORT COLLATE ENCRYPT".split())
_CONSTRAINT = frozenset("CONSTRAINT PRIMARY FOREIGN UNIQUE CHECK SUPPLEMENTAL".split())


@dataclass
class Changes:
    """What the scripts do to uploaded objects after their CREATE."""

    lost: dict[str, str] = field(default_factory=dict)                      # object id -> the statement, for people
    columns: dict[str, list[str]] = field(default_factory=dict)             # table id -> columns added, in order
    keys: dict[str, list[tuple[bool, tuple[str, ...]]]] = field(default_factory=dict)      # (primary?, its columns)


def changes(sources: Mapping[str, str], objects: Iterable[IRObject], locations: Mapping[str, object]) -> Changes:
    """A statement before the CREATE in the same file is about an older object. Between files nothing says which runs
    first, so there it counts."""
    found, named = Changes(), {}
    for obj in objects:
        if obj.package is None and obj.type is not ObjectType.TRIGGER:
            named.setdefault(_declared_name(obj), []).append(obj)
    own = default_schema(settings.ORACLE_USER)
    for file, content in sources.items():
        text = _COMMAND_LINE.sub(lambda m: " " * len(m.group()), content)
        try:
            masked = mask_oracle(text, keep_positions=True)
        except ValueError as exc:                             # nobody can say what it changes
            found.lost |= {o.object_id: f"{file} cannot be read ({exc})" for same in named.values() for o in same}
            continue
        for match in _CHANGE.finditer(masked):
            path = [canonical(p) for p in re.findall(_NAME, match["name"])]
            what = " ".join(match["what"].upper().split())
            kind = (match["kind"] or "TABLE").upper().split()
            wanted = {ObjectType.PACKAGE if "PACKAGE" in kind else ObjectType(kind[-1].lower())}
            if what == "RENAME":
                if not re.match(r"\s+TO\b", match["rest"], re.I):
                    continue
                wanted |= {ObjectType.VIEW, ObjectType.SEQUENCE}
            line = masked.count("\n", 0, match.start("what")) + 1
            candidates = [o for o in named.get(path[-1], ()) if o.type in wanted]
            schema = path[0].lower() if len(path) == 2 else own
            exact = [o for o in candidates if parse_object_id(o.object_id).schema == schema]
            for obj in exact or (candidates if len(path) == 1 else ()):
                place = locations.get(obj.object_id)
                if place is not None and place.file == file and line < place.line:
                    continue
                said = f"{file} line {line} has {what} {match['name']}"
                if not what.startswith("ALTER"):
                    found.lost.setdefault(obj.object_id, said)
                elif not _altered(match["rest"], obj.object_id, found):
                    found.lost.setdefault(obj.object_id, f"{said} {' '.join(match['rest'].split())[:60]}")
    return found


def _altered(rest: str, table: str, found: Changes) -> bool:
    """Notes the columns and keys an ALTER TABLE adds; False when it takes a column away or is not understood."""
    words = _Tokens(rest, rest)
    up, depth = words.up, 0
    for i, word in enumerate(up):
        depth += (word == "(") - (word == ")")
        following = up[i + 1] if i + 1 < len(up) else ""
        if word in ("UNUSED", "INVISIBLE", "VISIBLE"):
            return False
        if depth:
            continue
        if word == "RENAME" and following != "CONSTRAINT":
            return False
        if word == "DROP" and following not in ("CONSTRAINT", "PRIMARY", "UNIQUE", "PARTITION", "SUBPARTITION", "SUPPLEMENTAL"):
            return False
        if word == "ADD" and following not in ("PARTITION", "SUBPARTITION", "SUPPLEMENTAL"):
            for first, last in _parts(up, i + 1):
                key = _key(words, first, last)
                if key is not None:
                    found.keys.setdefault(table, []).append(key)
                if up[first] in _CONSTRAINT:
                    continue
                name = words.raw[first]
                if name.upper() in _SQL_RESERVED or not re.fullmatch(_NAME, name) or last - first < 2:
                    return False
                found.columns.setdefault(table, []).append(canonical(name))
    return True


def _parts(up: list[str], i: int) -> list[tuple[int, int]]:
    """The comma-separated parts of the brackets at ``i``, or the one part that starts there."""
    if i >= len(up):
        return []
    if up[i] != "(":
        depth, k = 0, i
        while k < len(up) and (depth or k == i or up[k] not in ("ADD", "DROP", "RENAME", "/")):
            depth += (up[k] == "(") - (up[k] == ")")
            k += 1
        return [(i, k)]
    depth, start, found = 0, i + 1, []
    for k in range(i, len(up)):
        depth += (up[k] == "(") - (up[k] == ")")
        if depth == 0 or depth == 1 and up[k] == ",":
            found.append((start, k))
            start = k + 1
        if depth == 0:
            break
    return found


def _listed(words: _Tokens, i: int) -> tuple[str, ...]:
    """The names in the brackets at ``i``."""
    if words.word(i) != "(":
        raise NotUnderstood(0, "a key without its columns")
    end = words.up.index(")", i) if ")" in words.up[i:] else i
    names = words.raw[i + 1:end:2]
    if not names or any(w != "," for w in words.up[i + 2:end:2]) or not all(re.fullmatch(_NAME, n) for n in names):
        raise NotUnderstood(0, "the columns of a key cannot be read")
    return tuple(canonical(n) for n in names)


def _key(words: _Tokens, first: int, last: int) -> tuple[bool, tuple[str, ...]] | None:
    """The primary or unique key a part of a CREATE or ALTER TABLE declares."""
    at = first + 2 if words.up[first:first + 1] == ["CONSTRAINT"] else first
    table_level = words.word(at) == "PRIMARY" or words.word(at) == "UNIQUE" or words.up[first] in _CONSTRAINT
    if table_level:
        if words.word(at) not in ("PRIMARY", "UNIQUE"):
            return None
        primary = words.word(at) == "PRIMARY"
        try:
            return primary, _listed(words, at + 1 + primary)
        except NotUnderstood:
            return None
    marks = _outside(words, first + 1, last)
    if "PRIMARY" in marks or "UNIQUE" in marks:
        return "PRIMARY" in marks, (canonical(words.raw[first]),)
    return None


def _outside(words: _Tokens, first: int, last: int) -> list[str]:
    """The words of a part that stand in no brackets."""
    found, depth = [], 0
    for k in range(first, last):
        depth += (words.up[k] == "(") - (words.up[k] == ")")
        if not depth:
            found.append(words.up[k])
    return found


def _read(source: str) -> _Tokens:
    """The statement without the SQL*Plus lines that can stand before it."""
    start = _CREATE.search(source)
    text = source[start.start():] if start else source
    try:
        return _Tokens(text, mask_oracle(text, keep_positions=True))
    except ValueError as exc:
        raise NotUnderstood(0, f"it cannot be read ({exc})") from None


def _definition(obj: IRObject) -> tuple[_Tokens, list[tuple[int, int]]]:
    words = _read(obj.source_code)
    if "(" not in words.up or "AS" in words.up[:words.up.index("(")]:
        raise NotUnderstood(0, "its columns are not listed")
    parts = _parts(words.up, words.up.index("("))
    if any(first >= last for first, last in parts):
        raise NotUnderstood(0, "a column is missing after a comma")
    return words, parts


def read_table(world: World, obj: IRObject) -> tuple[tuple[str, ...], frozenset[str]]:
    """(columns in order, the virtual ones) of a table that Oracle would create, as far as PixelVyne can tell."""
    words, parts = _definition(obj)
    names, virtual, primary = [], set(), 0
    for first, last in parts:
        key = _key(words, first, last)
        primary += key is not None and key[0]
        if words.up[first] in _CONSTRAINT:
            continue
        name = words.raw[first]
        if not re.fullmatch(_NAME, name) or not (name[0] == '"' or name[0].isalpha()) or name.upper() in _SQL_RESERVED:
            raise NotUnderstood(0, f"{name} cannot be the name of a column")
        names.append(canonical(name))
        if "AS" in words.up[first:last]:
            virtual.add(canonical(name))
        _column(words, first + 1, last)
    added = world.changes.columns.get(obj.object_id, []) if world.changes else []
    names += added
    if len(names) == len(added) or len(set(names)) != len(names):
        raise NotUnderstood(0, "its columns cannot be read")
    if primary > 1:
        raise NotUnderstood(0, "it has two primary keys")
    for first, last in parts:
        _constraint(world, obj, words, first, last, names)
    return tuple(names), frozenset(virtual)


def _column(words: _Tokens, i: int, last: int) -> None:
    """The type of a column, and that only known words follow it."""
    word = words.up[i] if i < last else ""
    name = words.raw[i - 1]
    if word in ("AS", "GENERATED"):
        return
    if word == "INTERVAL":
        while i < last and words.up[i] not in _AFTER_TYPE:
            if words.up[i] not in ("INTERVAL", "YEAR", "MONTH", "DAY", "SECOND", "TO", "(", ")") and not words.up[i].isdigit():
                raise NotUnderstood(0, f"the type of column {name} is not understood")
            i += 1
    elif word == "DOUBLE" and i + 1 < last and words.up[i + 1] == "PRECISION":
        i += 2
    elif word in _TYPES:
        needed, most = _TYPES[word]
        i += 1
        if i < last and words.up[i] == "(":
            end = words.up.index(")", i)
            size = " ".join(words.up[i + 1:end])
            match = re.fullmatch(r"(\d+|\*)(?: , (- )?(\d+))?(?: (?:CHAR|BYTE))?", size)
            number = word in ("NUMBER", "NUMERIC", "DECIMAL", "DEC")
            if most is None or match is None or (match[1] == "*" or match[3]) and not number or \
                    match[1] != "*" and not (0 if word == "TIMESTAMP" else 1) <= int(match[1]) <= most or \
                    match[3] and not (-84 if match[2] else 0) <= int(match[3]) * (-1 if match[2] else 1) <= 127 or \
                    size.endswith(("CHAR", "BYTE")) and word not in ("VARCHAR2", "VARCHAR", "CHAR"):
                raise NotUnderstood(0, f"the size of column {name} is not understood")
            i = end + 1
        elif needed:
            raise NotUnderstood(0, f"column {name} needs a length")
        if word == "TIMESTAMP" and words.up[i:i + 1] == ["WITH"]:
            i += 1 + (words.up[i + 1:i + 2] == ["LOCAL"])
            if words.up[i:i + 2] != ["TIME", "ZONE"]:
                raise NotUnderstood(0, f"the type of column {name} is not understood")
            i += 2
    else:
        raise NotUnderstood(0, f"the type of column {name} is not understood")
    if i < last and words.up[i] not in _AFTER_TYPE or "INVISIBLE" in _outside(words, i, last):
        raise NotUnderstood(0, f"the definition of column {name} is not understood")


def _constraint(world: World, obj: IRObject, words: _Tokens, first: int, last: int, names: list[str]) -> None:
    """The keys of one part use columns of the table, and a foreign key another table's key."""
    table_level = words.up[first] in _CONSTRAINT
    at = first + 2 if words.up[first] == "CONSTRAINT" else first
    used = (canonical(words.raw[first]),)
    if table_level:
        if words.word(at) not in ("PRIMARY", "UNIQUE", "FOREIGN"):
            return
        used = _listed(words, at + (1 if words.word(at) == "UNIQUE" else 2))
        if len(set(used)) != len(used) or not set(used) <= set(names):
            raise NotUnderstood(0, "a key names a column that the table does not have")
    depth = 0
    for k in range(first, last):
        depth += (words.up[k] == "(") - (words.up[k] == ")")
        if depth or words.up[k] != "REFERENCES" or k == first:
            continue
        path, k = [canonical(words.raw[k + 1])] if k + 1 < last else [""], k + 2
        if k + 1 < last and words.up[k] == ".":
            path, k = [*path, canonical(words.raw[k + 1])], k + 2
        schema = path[0] if len(path) == 2 else parse_object_id(obj.object_id).schema.upper()
        found = [o for o in world.find(schema, path[-1]) if o.type is ObjectType.TABLE]
        if len(found) != 1:
            raise NotUnderstood(0, f"its foreign key uses table {'.'.join(path).lower()}, which the upload does not have")
        keys = _keys(world, found[0])
        wanted = _listed(words, k) if k < last and words.up[k] == "(" else None
        if wanted is None:
            fits = any(primary and len(columns) == len(used) for primary, columns in keys)
        else:
            fits = len(wanted) == len(used) and any(set(columns) == set(wanted) for _, columns in keys)
        if not fits:
            raise NotUnderstood(0, f"its foreign key fits no primary or unique key of table {'.'.join(path).lower()}")


def _keys(world: World, obj: IRObject) -> list[tuple[bool, tuple[str, ...]]]:
    words, parts = _definition(obj)
    found = [key for first, last in parts if (key := _key(words, first, last)) is not None]
    return found + (world.changes.keys.get(obj.object_id, []) if world.changes else [])


def check_sequence(obj: IRObject) -> bool:
    """That Oracle would create the sequence: only known options, with values it takes."""
    text = " ".join(_read(obj.source_code).up)
    head = re.match(rf"CREATE SEQUENCE (?:IF NOT EXISTS )?{_NAME}(?: \. {_NAME})?", text)
    options = text[head.end():] if head else "?"
    seen = set()
    while options.strip(" ;/"):
        match = re.match(r" (?:(START WITH|INCREMENT BY|MAXVALUE|MINVALUE|CACHE) (- )?(\d+)|(NOMAXVALUE|NOMINVALUE|CYCLE|NOCYCLE"
                         r"|NOCACHE|ORDER|NOORDER|KEEP|NOKEEP|GLOBAL|SESSION))(?= |$)", options)
        name = (match[1] or match[4]).removeprefix("NO") if match else None
        if match is None or name in seen or len((match[3] or "").lstrip("0")) > 27 or \
                name == "INCREMENT BY" and int(match[3]) == 0 or match[1] == "CACHE" and (match[2] or int(match[3]) < 2):
            raise NotUnderstood(0, "its options are not understood")
        seen.add(name)
        options = options[match.end():]
    return True
