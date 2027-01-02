"""The tables and sequences a package uses, as strictly read as its code (package_reader.py).

A package body compiles only when what it uses exists as it was read. So this module refuses a table or sequence that
Oracle would not create, and follows the statements that change one after its CREATE: DROP, RENAME and ALTER TABLE.
What is not known is refused, never guessed. Not read: statements that a script runs as text (EXECUTE IMMEDIATE).

Refused although some Oracle database takes them: columns of type JSON, BOOLEAN, LONG and LONG RAW, text longer than
4000, external and clustered tables. Not looked at: what each partition says of itself, and whether two tables have a
constraint of the same name.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field

from app.contracts import IRObject, ObjectType, default_schema, parse_object_id
from app.config import settings
from app.migration.features import mask_oracle
from app.migration.package_reader import (
    FLAG,
    PLAIN,
    NotUnderstood,
    Query,
    Reader,
    Source,
    Type,
    World,
    _declared_name,
    _finished,
    _Tokens,
    canonical,
)

_NAME = r'(?:"[^"]+"|[\w$#]+)'
_PATH = rf"(?P<name>{_NAME}(?:\s*\.\s*{_NAME})?)"
_CHANGE = re.compile(
    rf"(?:^|;)[ \t]*(?P<what>DROP\s+(?P<kind>USER|TABLE|SEQUENCE|(?:MATERIALIZED\s+)?VIEW|FUNCTION|PROCEDURE|"
    rf"PACKAGE(?:\s+BODY)?)\s+(?:IF\s+EXISTS\s+)?|ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?|RENAME\s+)(?<=[\s]){_PATH}"
    r"(?P<rest>[^;]*?)(?=;|^[ \t]*/[ \t]*$|\Z)", re.I | re.M)
#: A comment or string, in which such a line is none, or a line that SQL*Plus only shows or skips.
_COMMAND_LINE = re.compile(
    r"/\*.*?\*/|--[^\n]*|(?<![\w$#])n?q'(?:\[.*?\]|\{.*?\}|\(.*?\)|<.*?>|(?P<mark>[^\s\[{(<]).*?(?P=mark))'|'[^']*'|"
    r"(?P<line>^[ \t]*(?:REM(?:ARK)?|PRO(?:M(?:P(?:T)?)?)?)(?=[ \t]|$)[^\n]*)", re.I | re.M | re.S)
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
#: Column types: name -> (a size is needed, the largest size or None when it takes none, what a key compares).
_TYPES = {**dict.fromkeys(("NUMBER", "NUMERIC", "DECIMAL", "DEC"), (False, 38, "number")), "FLOAT": (False, 126, "number"),
          **dict.fromkeys(("INTEGER", "INT", "SMALLINT", "REAL"), (False, None, "number")),
          "VARCHAR2": (True, 4000, "varchar2"), "VARCHAR": (True, 4000, "varchar2"), "NVARCHAR2": (True, 2000, "nvarchar2"),
          "CHAR": (False, 2000, "char"), "CHARACTER": (False, 2000, "char"), "NCHAR": (False, 1000, "nchar"),
          "RAW": (True, 2000, "raw"), "DATE": (False, None, "date"), "TIMESTAMP": (False, 9, "timestamp"),
          "BINARY_FLOAT": (False, None, "binary_float"), "BINARY_DOUBLE": (False, None, "binary_double"),
          "ROWID": (False, None, "rowid"), "UROWID": (False, 4000, "rowid"),
          **dict.fromkeys(("CLOB", "NCLOB", "BLOB", "XMLTYPE"), (False, None, "none"))}
_CONSTRAINT = frozenset("CONSTRAINT PRIMARY FOREIGN UNIQUE CHECK SUPPLEMENTAL".split())
#: More functions of a CHECK, a DEFAULT or a virtual column than package code is read with: (fewest, most arguments).
_FUNCTIONS = {"REGEXP_SUBSTR": (2, 6), "REGEXP_REPLACE": (2, 6), "REGEXP_INSTR": (2, 7), "REGEXP_COUNT": (2, 4), "LENGTHB": (1, 1),
              "BITAND": (2, 2), "RAWTOHEX": (1, 1), "HEXTORAW": (1, 1), "ORA_HASH": (1, 3), "STANDARD_HASH": (1, 2),
              "NUMTODSINTERVAL": (2, 2), "NUMTOYMINTERVAL": (2, 2)}
#: They change from call to call, so only a DEFAULT can have them. None: written without brackets.
_ONLY_DEFAULT = {"SYS_GUID": (0, 0), "EMPTY_CLOB": (0, 0), "EMPTY_BLOB": (0, 0), "SYS_CONTEXT": (2, 3), "USERENV": (1, 1),
                 **dict.fromkeys(("SYSDATE", "SYSTIMESTAMP", "USER", "UID", "CURRENT_DATE", "CURRENT_TIMESTAMP", "LOCALTIMESTAMP",
                                  "SESSIONTIMEZONE", "DBTIMEZONE"), None)}
#: Options of a table or index that say where and how it is stored, by how they go on.
_NUMBER_AFTER = frozenset("PCTFREE PCTUSED INITRANS MAXTRANS".split())
_ALONE = frozenset("LOGGING NOLOGGING NOCOMPRESS CACHE NOCACHE NOPARALLEL MONITORING NOMONITORING ROWDEPENDENCIES "
                   "NOROWDEPENDENCIES REVERSE NOSORT SORT ONLINE".split())
_LARGEST = 10 ** 28 - 1                                                     # of a sequence


@dataclass
class Changes:
    """What the scripts do to uploaded objects after their CREATE."""

    lost: dict[str, str] = field(default_factory=dict)                      # object id -> the statement, for people
    added: dict[str, list[tuple[str, str]]] = field(default_factory=dict)   # table id -> (what follows ALTER TABLE t, the statement)
    modified: set[str] = field(default_factory=set)                         # tables with a column of another type now


def changes(sources: Mapping[str, str], objects: Iterable[IRObject], locations: Mapping[str, object]) -> Changes:
    """A statement before the CREATE in the same file is about an older object. Between files nothing says which runs
    first, so there it counts."""
    found, named = Changes(), {}
    for obj in objects:
        if obj.package is None and obj.type is not ObjectType.TRIGGER:
            named.setdefault(_declared_name(obj), []).append(obj)
    own = default_schema(settings.ORACLE_USER)
    for file, content in sources.items():
        text = _COMMAND_LINE.sub(lambda m: " " * len(m.group()) if m["line"] else m.group(), content)
        try:
            masked = mask_oracle(text, keep_positions=True)
        except ValueError as exc:                             # nobody can say what it changes
            found.lost |= {o.object_id: f"{file} cannot be read ({exc})" for same in named.values() for o in same}
            continue
        for match in _CHANGE.finditer(masked):
            path = [canonical(p) for p in re.findall(_NAME, match["name"])]
            what = " ".join(match["what"].upper().split())
            kind = (match["kind"] or "TABLE").upper().split()
            line = masked.count("\n", 0, match.start("what")) + 1
            if kind == ["USER"]:
                for obj in (o for same in named.values() for o in same if parse_object_id(o.object_id).schema == path[-1].lower()):
                    place = locations.get(obj.object_id)
                    if place is None or place.file != file or line >= place.line:
                        found.lost.setdefault(obj.object_id, f"{file} line {line} has {what} {match['name']}")
                continue
            wanted = {ObjectType.PACKAGE if "PACKAGE" in kind else ObjectType(kind[-1].lower())}
            if what == "RENAME":
                if not re.match(r"\s+TO\b", match["rest"], re.I):
                    continue
                wanted |= {ObjectType.VIEW, ObjectType.SEQUENCE}
            candidates = [o for o in named.get(path[-1], ()) if o.type in wanted]
            schema = path[0].lower() if len(path) == 2 else own
            exact = [o for o in candidates if parse_object_id(o.object_id).schema == schema]
            for obj in exact or (candidates if len(path) == 1 else ()):
                place = locations.get(obj.object_id)
                if place is not None and place.file == file and line < place.line:
                    continue
                said = f"{file} line {line} has {what} {match['name']}"
                rest = text[match.start("rest"):match.end("rest")]
                said = f"{said} {' '.join(match['rest'].split())[:60]}" if what.startswith("ALTER") else said
                if not what.startswith("ALTER") or not _altered(rest, match["rest"], said, obj.object_id, found):
                    found.lost.setdefault(obj.object_id, said)
    return found


def _altered(source: str, masked: str, said: str, table: str, found: Changes) -> bool:
    """Notes an ALTER TABLE that adds or modifies something; False when it takes a column away."""
    up, depth = _Tokens(source, masked).up, 0
    for word, following in zip(up, [*up[1:], ""], strict=True):
        depth += (word == "(") - (word == ")")
        if word in ("UNUSED", "INVISIBLE", "VISIBLE"):
            return False
        if depth:
            continue
        if word == "RENAME" and following != "CONSTRAINT":
            return False
        if word == "DROP" and following not in ("CONSTRAINT", "PRIMARY", "UNIQUE", "PARTITION", "SUBPARTITION", "SUPPLEMENTAL"):
            return False
        if word == "MODIFY" and following not in ("CONSTRAINT", "PRIMARY", "UNIQUE", "PARTITION", "SUBPARTITION"):
            found.modified.add(table)
        if word == "ADD" and following not in ("PARTITION", "SUBPARTITION", "SUPPLEMENTAL") and \
                (source, said) not in found.added.setdefault(table, []):
            found.added[table].append((source, said))
    return True


# ---------------------------------------------------------------- one table


@dataclass
class Table:
    columns: list[str] = field(default_factory=list)
    types: dict[str, str | None] = field(default_factory=dict)              # what a key compares; None: not known
    virtual: set[str] = field(default_factory=set)
    keys: list[tuple[bool, tuple[str, ...], bool]] = field(default_factory=list)      # (primary?, its columns, enabled?)
    names: set[str] = field(default_factory=set)                            # of its constraints
    identity: bool = False
    foreign: list[tuple[tuple[str, ...], list[str], tuple[str, ...] | None]] = field(default_factory=list)


class _Definition(Reader):
    """Reads the columns, constraints and options of a table. Each place has a list of what may stand there."""

    def __init__(self, world: World, obj: IRObject, source: str, table: Table):
        try:
            masked = mask_oracle(source, keep_positions=True)
        except ValueError as exc:
            raise NotUnderstood(0, f"it cannot be read ({exc})") from None
        super().__init__(world, parse_object_id(obj.object_id).schema.upper(), source, masked)
        self.table_read = table
        self.default = False                                   # reading a DEFAULT

    def one_of(self, *words: str) -> bool:
        return any(self.accept(*w.split()) for w in words)

    def free_name(self, what: str = "a name") -> str:
        """The name of a column, constraint, tablespace, ...: Oracle's own rule, without the 30 characters of the reader."""
        word = self.raw[self.i] if self.i < len(self.raw) else ""
        if not re.fullmatch(_NAME, word) or word[0] != '"' and (not word[0].isalpha() or word.upper() in _SQL_RESERVED):
            self.expected(what)
        if len(canonical(word).encode()) > 128:
            self.fail(f"{word[:20]}... is too long for a name")
        self.i += 1
        return canonical(word)

    def path(self) -> list[str]:
        found = [self.free_name()]
        if self.accept("."):
            found.append(self.free_name())
        return found

    def listed(self) -> tuple[str, ...]:
        """The names in brackets, each once."""
        self.expect("(")
        found = [self.free_name("a column")]
        while self.accept(","):
            found.append(self.free_name("a column"))
        self.expect(")")
        if len(set(found)) != len(found):
            self.fail("a column is listed twice")
        return tuple(found)

    def brackets(self, first: str = "") -> None:
        """Skips what stands in brackets; ``first`` must start every item of it."""
        self.expect("(")
        depth, item = 1, True
        while depth:
            if not self.word():
                self.expected(")")
            if item and first and self.word() != first:
                self.expected(first)
            depth += (self.word() == "(") - (self.word() == ")")
            item = depth == 1 and self.word() == ","
            self.i += 1

    # -- columns and constraints

    def items(self) -> int:
        """The columns and constraints in brackets, or the one that stands here; the number of columns among them."""
        table, inside = self.table_read, self.accept("(")
        starts = [first for first, last in _parts(self.up, self.i, inside) if first < last]
        added = [canonical(self.raw[i]) for i in starts if self.up[i] not in _CONSTRAINT]
        if not set(added).isdisjoint(table.columns) or len(set(added)) != len(added):
            self.fail("it has two columns of one name")
        table.columns += added
        table.virtual |= {canonical(self.raw[first]) for first, last in _parts(self.up, self.i, inside)
                          if self.up[first] not in _CONSTRAINT and _is_virtual(self.up[first:last])}
        while True:
            if self.word() in _CONSTRAINT:
                self.constraint(None)
            else:
                self.column_definition()
            if not inside or not self.accept(","):
                break
        if inside:
            self.expect(")")
        return len(added)

    def column_definition(self) -> None:
        table = self.table_read
        name = self.free_name("the name of a column")
        virtual = name in table.virtual
        table.types[name] = None if self.word() in ("AS", "GENERATED") and virtual else self.column_type(name)
        value, null = None, None
        while self.word() not in (",", ")", ""):
            if self.word() == "DEFAULT" or self.word() == "GENERATED" or self.word() == "AS":
                if value is not None:
                    self.expected("one value")
                value = self.word()
                self.column_value(name)
            elif self.word() == "NULL" or self.up[self.i:self.i + 2] == ["NOT", "NULL"]:
                null = self.nullable(null)
            elif self.word() in _CONSTRAINT or self.word() == "REFERENCES":
                if self.up[self.i:self.i + 1] == ["CONSTRAINT"] and (self.word(2) == "NULL" or self.word(2) == "NOT"):
                    self.i += 1
                    self.constraint_name()
                    null = self.nullable(null)
                else:
                    self.constraint(name)
            elif self.accept("COLLATE"):
                self.free_name()
            elif self.accept("ENCRYPT"):
                if self.accept("USING"):
                    self.a_text()
                self.one_of("NO SALT", "SALT")
            elif not self.one_of("SORT", "VISIBLE"):
                if self.word() in ("ADD", "MODIFY", "DROP", "LOB"):       # the next clause of ALTER TABLE t ADD c ...
                    return
                self.expected(f"nothing more about column {name}")

    def a_text(self) -> None:
        if not self.word().startswith("'"):
            self.expected("a text")
        self.i += 1

    def nullable(self, before: bool | None) -> bool:
        if before is not None:
            self.fail("NULL or NOT NULL stands twice")
        found = not self.accept("NOT")
        self.expect("NULL")
        self.state()
        return found

    def column_type(self, name: str) -> str:
        first, word = self.i, self.word()
        if self.accept("INTERVAL"):
            if self.accept("YEAR"):
                self.size(0, 9)
                self.expect("TO", "MONTH")
                return "interval year"
            self.expect("DAY")
            self.size(0, 9)
            self.expect("TO", "SECOND")
            self.size(0, 9)
            return "interval day"
        if self.accept("DOUBLE", "PRECISION"):
            return "number"
        if word in ("SYS", '"SYS"') and self.word(1) == "." and canonical(self.raw[self.i + 2]) == "XMLTYPE":
            self.i += 3
            return "none"
        if word not in _TYPES:
            self.fail(f"the type of column {name} is not understood")
        needed, most, group = _TYPES[word]
        self.i += 1
        if group == "char" and self.accept("VARYING"):
            needed, most, group = _TYPES["VARCHAR2"]
        if self.word() == "(" and most is None or self.word() != "(" and needed:
            self.fail(f"column {name} " + ("needs a length" if needed else "cannot have a size"), first)
        if self.accept("("):
            decimals = word in ("NUMBER", "NUMERIC", "DECIMAL", "DEC")
            if not (decimals and self.accept("*")):
                self.whole_number(0 if word == "TIMESTAMP" else 1, most)
            if decimals and self.accept(","):
                self.whole_number(-84, 127)
            if group in ("char", "varchar2"):
                self.one_of("CHAR", "BYTE")
            self.expect(")")
        if word == "TIMESTAMP" and self.accept("WITH"):
            local = self.accept("LOCAL")
            self.expect("TIME", "ZONE")
            return "timestamp local" if local else "none"
        return group

    def size(self, least: int, most: int) -> None:
        if self.accept("("):
            self.whole_number(least, most)
            self.expect(")")

    def column_value(self, name: str) -> None:
        """DEFAULT ..., GENERATED ... AS IDENTITY, or AS (...) of a virtual column."""
        table = self.table_read
        if self.accept("DEFAULT"):
            if self.accept("ON", "NULL") and self.accept("FOR", "INSERT") and not self.accept("ONLY"):
                self.expect("AND", "UPDATE")
            self.default = True
            self.queries = [Query([], clause="DEFAULT")]
            if not self.sequence_value(",", ")", "", "NOT", "NULL", "CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "REFERENCES"):
                self.plain()
            self.queries, self.default = [], False
            return
        generated = self.accept("GENERATED")
        always = generated and not self.accept("BY", "DEFAULT")
        if always:
            self.accept("ALWAYS")
        elif generated:
            self.accept("ON", "NULL")
        self.expect("AS")
        if generated and self.accept("IDENTITY"):
            if table.identity or table.types[name] != "number":
                self.fail("only one column, and that a number, can be an identity")
            table.identity = True
            inside = self.accept("(")
            _sequence_options(self, identity=True)
            if inside:
                self.expect(")")
            return
        if generated and not always:
            self.expected("IDENTITY")
        self.rule([c for c in table.columns if c not in table.virtual], self.plain)
        self.accept("VIRTUAL")

    def rule(self, columns: Iterable[str], read) -> None:
        """An expression in brackets that sees these columns only."""
        self.expect("(")
        self.queries = [Query([Source(None, None, tuple(columns))], clause="CHECK")]
        read()
        self.queries = []
        self.expect(")")

    def constraint_name(self) -> None:
        name = self.free_name("the name of a constraint")
        if name in self.table_read.names:
            self.fail(f"two constraints are called {name}")
        self.table_read.names.add(name)

    def constraint(self, column: str | None) -> None:
        """A constraint of ``column``, or of the table."""
        table = self.table_read
        if self.accept("SUPPLEMENTAL"):
            self.expect("LOG")
            if self.accept("DATA"):
                self.brackets()
                self.expect("COLUMNS")
            else:
                self.expect("GROUP")
                self.free_name()
                self.brackets()
                self.accept("ALWAYS")
            return
        if self.accept("CONSTRAINT"):
            self.constraint_name()
        if self.accept("CHECK"):
            self.rule(table.columns if column is None else [column], self.condition)
            self.state()
            return
        primary = self.accept("PRIMARY", "KEY")
        if primary or self.accept("UNIQUE"):
            used = self.known(self.listed()) if column is None else (column,)
            if any(table.types.get(c) == "none" for c in used):
                self.fail("a key cannot have a column of this type")
            if primary and any(k[0] for k in table.keys):
                self.fail("it has two primary keys")
            if any(k[1] == used for k in table.keys):
                self.fail("it has two keys of the same columns")
            table.keys.append((primary, used, self.state()))
            return
        if column is None:
            self.expect("FOREIGN", "KEY")
        used = self.known(self.listed()) if column is None else (column,)
        self.expect("REFERENCES")
        path = self.path()
        table.foreign.append((used, path, self.listed() if self.word() == "(" else None))
        if self.accept("ON", "DELETE") and not self.one_of("CASCADE", "SET NULL"):
            self.expected("CASCADE or SET NULL")
        self.state()

    def known(self, used: tuple[str, ...]) -> tuple[str, ...]:
        if not set(used) <= set(self.table_read.columns):
            self.fail("a key names a column that the table does not have")
        return used

    def state(self) -> bool:
        """What can follow a constraint. False when it is disabled."""
        enabled, seen = True, set()
        while True:
            word = self.word()
            if self.one_of("NOT DEFERRABLE", "DEFERRABLE"):
                kind = "deferrable"
            elif self.one_of("INITIALLY IMMEDIATE", "INITIALLY DEFERRED"):
                kind = "initially"
            elif self.one_of("RELY", "NORELY"):
                kind = "rely"
            elif self.one_of("ENABLE", "DISABLE"):
                kind, enabled = "enable", word == "ENABLE"
            elif self.one_of("VALIDATE", "NOVALIDATE"):
                kind = "validate"
            elif self.accept("USING", "INDEX"):
                kind = "index"
                if self.word() == "(":
                    self.brackets("CREATE")
                elif not self.stored() and self.word() not in (",", ")", "", ";", "/", "ENABLE", "DISABLE", "RELY", "NORELY"):
                    self.path()
                while self.stored():
                    pass
            else:
                return enabled
            if kind in seen:
                self.fail(f"{word} stands twice")
            seen.add(kind)

    # -- expressions: no query, no function of the upload

    def subquery(self) -> None:
        self.fail("a query cannot stand here")

    def routines(self, parts: list[str], written: str, i: int):
        self.fail(f"{written} is no column of the table and no function PixelVyne knows here", i)

    def predicate(self) -> Type:
        first = self.i
        if self.accept("REGEXP_LIKE"):
            self.plain_arguments("REGEXP_LIKE", 2, 3, first)
            return FLAG
        if self.word(1) == "IS" and "JSON" in (self.word(2), self.word(3)) and self.column():
            self.i += 1
            self.accept("NOT")
            self.expect("JSON")
            self.one_of("STRICT", "LAX", "( STRICT )", "( LAX )")
            if self.accept("WITH") or self.accept("WITHOUT"):
                self.expect("UNIQUE", "KEYS")
            return FLAG
        return super().predicate()

    def builtin(self, word: str, first: int) -> Type | None:
        if word in _ONLY_DEFAULT or word == "ROWNUM":
            if not self.default or word == "ROWNUM":
                self.fail(f"{word} is not allowed here")
            self.i += 1
            counts = _ONLY_DEFAULT[word]
            if counts == (0, 0):
                self.expect("(", ")")
            elif counts:
                self.plain_arguments(word, *counts, first)
            elif self.word() == "(":
                self.expected(f"no brackets after {word}")
            return PLAIN
        if word in _FUNCTIONS and self.word(1) == "(":
            self.i += 1
            self.plain_arguments(word, *_FUNCTIONS[word], first)
            return PLAIN
        return super().builtin(word, first)

    # -- what follows the columns

    def stored(self) -> bool:
        """One option that says where and how a table or index is stored."""
        word = self.word()
        if word in _NUMBER_AFTER:
            self.i += 1
            self.whole_number(0, 255)
        elif word in _ALONE:
            self.i += 1
        elif self.accept("TABLESPACE"):
            self.free_name("a tablespace")
        elif self.accept("STORAGE"):
            self.brackets()
        elif self.accept("PARALLEL"):
            if self.word().isdigit():
                self.i += 1
        elif self.accept("COMPRESS"):
            if self.word().isdigit():
                self.i += 1
            elif self.accept("FOR") and not self.one_of("OLTP", "ALL OPERATIONS", "DIRECT_LOAD OPERATIONS", "QUERY LOW",
                                                        "QUERY HIGH", "ARCHIVE LOW", "ARCHIVE HIGH"):
                self.expected("a kind of compression")
            else:
                self.accept("BASIC")
        else:
            return self.one_of("COMPUTE STATISTICS", "LOCAL")
        return True

    def options(self) -> None:
        """What may follow the closing bracket of the columns, up to the end of the statement."""
        table = self.table_read
        while self.word() not in ("", ";", "/"):
            if self.one_of("SEGMENT CREATION IMMEDIATE", "SEGMENT CREATION DEFERRED", "ENABLE ROW MOVEMENT",
                           "DISABLE ROW MOVEMENT", "ORGANIZATION HEAP", "READ WRITE", "NO INMEMORY", "INMEMORY", "INDEXING ON",
                           "INDEXING OFF", "NO FLASHBACK ARCHIVE", "ROW STORE COMPRESS ADVANCED", "ROW STORE COMPRESS BASIC",
                           "ROW STORE COMPRESS", "ON COMMIT DELETE ROWS", "ON COMMIT PRESERVE ROWS"):
                continue
            if self.accept("ORGANIZATION", "INDEX"):
                if not any(primary for primary, *_ in table.keys):
                    self.fail("ORGANIZATION INDEX needs a primary key")
            elif self.accept("DEFAULT", "COLLATION"):
                self.free_name()
            elif self.accept("LOB"):
                self.known(self.listed())
                self.expect("STORE", "AS")
                self.stored_as()
            elif self.accept("XMLTYPE"):
                self.accept("COLUMN")
                self.known((self.free_name("a column"),))
                self.expect("STORE", "AS")
                self.stored_as()
            elif self.accept("PARTITION", "BY"):
                self.partitions()
            elif not self.stored():
                self.expected("the end of the statement")

    def stored_as(self) -> None:
        kind = self.one_of("SECUREFILE", "BASICFILE")
        kind = self.one_of("BINARY XML", "CLOB", "OBJECT RELATIONAL") or kind
        if self.word() != "(" and (not kind or self.word(1) == "("):
            self.free_name("the name of a segment")
        if self.word() == "(":
            self.brackets()
        while self.one_of("ALLOW NONSCHEMA", "DISALLOW NONSCHEMA", "ALLOW ANYSCHEMA", "DISALLOW ANYSCHEMA"):
            pass

    def partitions(self) -> None:
        """How the rows are divided. What each partition says of itself is not read."""
        self.partition_columns()
        if self.accept("INTERVAL"):
            self.brackets()
        if self.accept("SUBPARTITION", "BY"):
            self.partition_columns()
            if self.accept("SUBPARTITION", "TEMPLATE"):
                self.brackets("SUBPARTITION")
            elif self.accept("SUBPARTITIONS"):
                self.whole_number(1, 1048575)
        if self.accept("PARTITIONS"):
            self.whole_number(1, 1048575)
        else:
            self.brackets("PARTITION")

    def partition_columns(self) -> None:
        if not self.one_of("RANGE", "LIST", "HASH"):
            self.expected("RANGE, LIST or HASH")
        self.known(self.listed())


def _is_virtual(part: list[str]) -> bool:
    depth = 0
    for word, following in zip(part, part[1:], strict=False):
        depth += (word == "(") - (word == ")")
        if word == "AS" and not depth:
            return following != "IDENTITY"
    return False


def _parts(up: list[str], i: int, inside: bool) -> list[tuple[int, int]]:
    """The parts between commas from ``i`` to the end of the open bracket, or the one part that starts there."""
    depth, start, found = 0, i, []
    for k in range(i, len(up)):
        if not depth and (up[k] == ")" or inside and up[k] == ","):
            found.append((start, k))
            start = k + 1
            if up[k] == ")":
                return found
        depth += (up[k] == "(") - (up[k] == ")")
    return [*found, (start, len(up))] if start < len(up) else found


def _read(source: str) -> str:
    """The statement without the SQL*Plus lines that can stand before it."""
    start = _CREATE.search(source)
    return source[start.start():] if start else source


def _table(world: World, obj: IRObject) -> Table:
    """The table after its CREATE and every ALTER TABLE ... ADD. Its foreign keys are only noted."""
    known = world.tables.get(obj.object_id)
    if known is None:
        try:
            known = _table_of(world, obj)
        except NotUnderstood as exc:
            known = exc
        world.tables[obj.object_id] = known
    if isinstance(known, NotUnderstood):
        raise known
    return known


def _table_of(world: World, obj: IRObject) -> Table:
    table = Table()
    reader = _Definition(world, obj, _read(obj.source_code), table)
    reader.expect("CREATE")
    reader.accept("GLOBAL", "TEMPORARY")
    reader.expect("TABLE")
    reader.path()
    if reader.accept("SHARING", "="):
        reader.one_of("METADATA", "NONE")
    if reader.accept("DEFAULT", "COLLATION"):
        reader.free_name()
    if reader.word() != "(":
        reader.fail("its columns are not listed")
    reader.items()
    reader.options()
    if not reader.accept(";") or reader.word() not in ("ALTER", "CREATE"):   # the parser adds what later statements
        _finished(reader)                                                    # say; ``changes`` below reads those
    if not table.columns:
        raise NotUnderstood(0, "it has no columns")
    changes = world.changes
    if changes is not None and obj.object_id in changes.modified:
        table.types = dict.fromkeys(table.types)
    for rest, said in changes.added.get(obj.object_id, []) if changes is not None else []:
        after = deepcopy(table)
        try:
            columns = _add(_Definition(world, obj, rest, after))
        except NotUnderstood as exc:
            if _adds_columns(rest):
                raise NotUnderstood(0, f"{said}: {exc.why}") from None
            continue                                           # the table stays as it was, without the constraint
        if not columns:
            after.foreign = table.foreign
        table = after
    return table


def _add(reader: _Definition) -> int:
    """Reads the ADD clauses of an ALTER TABLE; the number of columns they add."""
    columns, only = 0, True
    while reader.word():
        if reader.accept("ADD"):
            columns += reader.items()
            while reader.accept("LOB"):
                reader.known(reader.listed())
                reader.expect("STORE", "AS")
                reader.stored_as()
            if reader.word() not in ("", "ADD", "MODIFY", "DROP", "ENABLE", "DISABLE"):
                reader.expected("the end of the statement")
        else:
            only = False
            depth = 0
            while reader.word() and (depth or reader.word() != "ADD"):
                depth += (reader.word() == "(") - (reader.word() == ")")
                reader.i += 1
    if columns and not only:
        reader.fail("only ADD is understood in a statement that adds a column")
    return columns


def _adds_columns(rest: str) -> bool:
    """Whether an ALTER TABLE that is not understood may add a column."""
    up = _Tokens(rest, mask_oracle(rest, keep_positions=True)).up
    for i, word in enumerate(up):
        if word == "ADD":
            inside = up[i + 1:i + 2] == ["("]
            if any(up[first] not in _CONSTRAINT for first, last in _parts(up, i + 1 + inside, inside) if first < last):
                return True
    return False


def read_table(world: World, obj: IRObject) -> tuple[tuple[str, ...], frozenset[str]]:
    """(columns in order, the virtual ones) of a table that Oracle would create, as far as PixelVyne can tell."""
    table = _table(world, obj)
    for used, path, wanted in table.foreign:
        written = ".".join(path).lower()
        schema = path[0] if len(path) == 2 else parse_object_id(obj.object_id).schema.upper()
        found = [o for o in world.find(schema, path[-1]) if o.type is ObjectType.TABLE]
        if len(found) != 1:
            raise NotUnderstood(0, f"its foreign key uses table {written}, which the upload does not have")
        parent = _table(world, found[0])
        keys = [columns for primary, columns, enabled in parent.keys if enabled and (primary or wanted is not None)]
        columns = wanted if wanted is not None else keys[0] if keys else ()
        if len(columns) != len(used) or not any(set(columns) == set(k) for k in keys):
            raise NotUnderstood(0, f"its foreign key fits no primary or unique key of table {written}")
        for mine, theirs in zip(used, columns, strict=True):
            a, b = table.types.get(mine), parent.types.get(theirs)
            if a is not None and b is not None and a != b:
                raise NotUnderstood(0, f"its foreign key compares {mine.lower()} with a column of another type in table {written}")
    return tuple(table.columns), frozenset(table.virtual)


# ---------------------------------------------------------------- one sequence


def check_sequence(world: World, obj: IRObject) -> bool:
    """That Oracle would create the sequence: only known options, with values it takes."""
    reader = _Definition(world, obj, _read(obj.source_code), Table())
    reader.expect("CREATE", "SEQUENCE")
    reader.path()
    if reader.accept("SHARING", "=") and not reader.one_of("METADATA", "DATA", "NONE"):
        reader.expected("METADATA, DATA or NONE")
    _sequence_options(reader)
    reader.accept(";")
    _finished(reader)
    return True


def _sequence_options(reader: _Definition, identity: bool = False) -> None:
    """The options of a sequence or an identity column, and that their values fit together."""
    given: dict[str, int | None] = {}

    def once(name: str, value: int | None = None) -> None:
        if name in given:
            reader.fail(f"{name} stands twice")
        given[name] = value

    def number() -> int:
        reader.accept("+")
        return reader.whole_number(-_LARGEST, _LARGEST)

    first = reader.i
    while True:
        if reader.accept("START", "WITH"):
            once("START", None if identity and reader.accept("LIMIT", "VALUE") else number())
        elif reader.accept("INCREMENT", "BY"):
            once("INCREMENT", number())
        elif reader.word() in ("MAXVALUE", "MINVALUE", "CACHE"):
            reader.i += 1
            once(reader.word(-1), number())
        elif reader.word() in ("NOMAXVALUE", "NOMINVALUE", "NOCACHE"):
            reader.i += 1
            once(reader.word(-1)[2:])
        elif reader.word() in ("CYCLE", "NOCYCLE", "ORDER", "NOORDER", "KEEP", "NOKEEP"):
            reader.i += 1
            once(reader.word(-1).removeprefix("NO"), int(not reader.word(-1).startswith("NO")))
        elif not identity and reader.word() in ("GLOBAL", "SESSION"):
            reader.i += 1
            once("GLOBAL or SESSION")
        elif reader.accept("NOSCALE") or reader.accept("SCALE"):
            if reader.word(-1) == "SCALE":
                reader.one_of("EXTEND", "NOEXTEND")
            once("SCALE")
        elif reader.accept("NOPARTITION"):
            once("PARTITION")
        else:
            break
    step = given.get("INCREMENT", 1)
    low, high = given.get("MINVALUE"), given.get("MAXVALUE")
    least = low if low is not None else 1 if step > 0 else 1 - 10 ** 27
    most = high if high is not None else _LARGEST if step > 0 else -1
    start = given.get("START")
    cache = given.get("CACHE", 20)
    if step == 0 or least >= most or abs(step) >= most - least or start is not None and not least <= start <= most or \
            cache is not None and cache < 2:
        reader.fail("its values do not fit together", first)
    if given.get("CYCLE"):
        if (high if step > 0 else low) is None:
            reader.fail("CYCLE needs a last value", first)
        if cache is not None and cache > -((least - most) // abs(step)):
            reader.fail("it keeps more values than one cycle has", first)
