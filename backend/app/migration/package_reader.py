"""A conservative reader of PL/SQL: it accepts only code it understands completely.

Oracle compiles a package body as one unit, so a routine of a package may pass only when every routine and all
package-level code are positively understood (review of PR 82: a list of known errors is never complete). This
module is the allow-list: statements, expressions and SQL in the shapes written here, names resolved in their scope
with what may be assigned, built-in functions with their argument counts and where PL/SQL allows them, columns and
counts of SQL statements. Anything else raises ``NotUnderstood``, whether Oracle would take it or not, and a person
decides.

What it does not claim: that the types of values fit (a number for a date), privileges, or that two parts Oracle
compiles one by one cannot conflict. Boolean and plain values are told apart, and records and collections.
"""

from __future__ import annotations

import datetime
import decimal
import itertools
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from app.contracts import IRObject, ObjectType, parse_object_id
from app.migration.allow_list import ORACLE_RESERVED
from app.migration.features import mask_oracle

_TOKEN = re.compile(r"'[^']*'|\"[^\"]*\"|(?:\d+(?:\.(?!\.)\d*)?|\.\d+)(?:[eE][+-]?\d+)?(?![\w$#])|[A-Za-z][\w$#]*"
                    r"|=>|:=|<<|>>|\.\.|\|\||<>|!=|\^=|<=|>=|\S")
_NUMBER = re.compile(r"(?:\d|\.\d)")
VALUE, BOOL, RECORD, TABLE, CURSOR, ANY = "value", "boolean", "record", "collection", "cursor", "any"

#: Words of statements that no name may use here. Oracle allows some of them as names; that code needs a person.
_STRUCTURE = ORACLE_RESERVED | frozenset("""
    LOOP RETURN ELSIF EXIT WHILE RAISE CONTINUE PRAGMA OUT CONSTANT USING JOIN INNER LEFT RIGHT FULL CROSS NATURAL
    OUTER RETURNING BULK COLLECT FORALL EXECUTE OPEN CLOSE COMMIT ROLLBACK SAVEPOINT MERGE FUNCTION PROCEDURE PACKAGE
    BODY RECORD NOCOPY REVERSE LIMIT OFFSET OVER PARTITION TRUE FALSE NVL DECODE ANY SOME ESCAPE OTHERS CAST EXTRACT
    INTERVAL TIMESTAMP DETERMINISTIC PIPELINED RESULT_CACHE PARALLEL_ENABLE AUTHID LANGUAGE EXTERNAL REF VARRAY
    COLUMN_VALUE NESTED_TABLE_ID PIVOT UNPIVOT MODEL SAMPLE LATERAL CONNECT_BY_ROOT SYS_CONNECT_BY_PATH NEXTVAL CURRVAL SYSTIMESTAMP BOOLEAN
""".split())

#: Data types: name -> (length needed for a variable, most numbers in brackets).
_TYPES = {"NUMBER": (False, 2), "NUMERIC": (False, 2), "DECIMAL": (False, 2), "FLOAT": (False, 1), "INTEGER": (False, 0),
          "INT": (False, 0), "SMALLINT": (False, 0), "PLS_INTEGER": (False, 0), "BINARY_INTEGER": (False, 0),
          "VARCHAR2": (True, 1), "NVARCHAR2": (True, 1), "CHAR": (False, 1), "NCHAR": (False, 1), "RAW": (True, 1),
          "DATE": (False, 0), "TIMESTAMP": (False, 1), "BOOLEAN": (False, 0), "CLOB": (False, 0), "NCLOB": (False, 0),
          "BLOB": (False, 0), "BINARY_FLOAT": (False, 0), "BINARY_DOUBLE": (False, 0), "SYS_REFCURSOR": (False, 0)}
#: Exceptions package STANDARD declares.
EXCEPTIONS: frozenset[str] = frozenset("""
    ACCESS_INTO_NULL CASE_NOT_FOUND COLLECTION_IS_NULL CURSOR_ALREADY_OPEN DUP_VAL_ON_INDEX INVALID_CURSOR
    INVALID_NUMBER LOGIN_DENIED NO_DATA_FOUND NO_DATA_NEEDED NOT_LOGGED_ON PROGRAM_ERROR ROWTYPE_MISMATCH
    SELF_IS_NULL STORAGE_ERROR SUBSCRIPT_BEYOND_COUNT SUBSCRIPT_OUTSIDE_LIMIT SYS_INVALID_ROWID
    TIMEOUT_ON_RESOURCE TOO_MANY_ROWS USERENV_COMMITSCN_ERROR VALUE_ERROR ZERO_DIVIDE
""".split())
_MANY = 200
_TOO_DEEP = "it is nested too deeply"
_TAGS = itertools.count(1)
#: Built-in functions: name -> (fewest, most arguments).
_BUILTIN = {"NVL": (2, 2), "COALESCE": (2, _MANY), "NULLIF": (2, 2), "GREATEST": (1, _MANY), "LEAST": (1, _MANY),
            "ROUND": (1, 2), "TRUNC": (1, 2), "FLOOR": (1, 1), "CEIL": (1, 1), "ABS": (1, 1), "SIGN": (1, 1), "SQRT": (1, 1),
            "EXP": (1, 1), "LN": (1, 1), "LOG": (2, 2), "MOD": (2, 2), "POWER": (2, 2), "UPPER": (1, 1), "LOWER": (1, 1),
            "INITCAP": (1, 1), "LENGTH": (1, 1), "SUBSTR": (2, 3), "INSTR": (2, 4), "REPLACE": (2, 3), "TRANSLATE": (3, 3),
            "LPAD": (2, 3), "RPAD": (2, 3), "LTRIM": (1, 2), "RTRIM": (1, 2), "TRIM": (1, 1), "CHR": (1, 1), "ASCII": (1, 1),
            "CONCAT": (2, 2), "TO_CHAR": (1, 3), "TO_DATE": (1, 3), "TO_NUMBER": (1, 3), "TO_TIMESTAMP": (1, 3),
            "ADD_MONTHS": (2, 2), "MONTHS_BETWEEN": (2, 2), "LAST_DAY": (1, 1), "NEXT_DAY": (2, 2)}
_SQL_ONLY = {"DECODE": (3, _MANY), "NVL2": (3, 3)}
_AGGREGATES = frozenset({"COUNT", "SUM", "AVG", "MIN", "MAX"})
_NO_BRACKETS = frozenset({"SYSDATE", "SYSTIMESTAMP", "USER"})
_PLSQL_ONLY = {"SQLCODE": 0, "SQLERRM": 1}
_OUTPUT = {"PUT_LINE": 1, "PUT": 1, "NEW_LINE": 0}
_COMPARE = frozenset({"=", "<>", "!=", "^=", "<", ">", "<=", ">="})
_UNITS = frozenset({"YEAR", "MONTH", "DAY", "HOUR", "MINUTE", "SECOND"})


class NotUnderstood(ValueError):
    def __init__(self, at: int, why: str):
        self.at, self.why = at, why
        super().__init__(why)


@dataclass(frozen=True)
class Type:
    kind: str = VALUE
    fields: tuple[tuple[str, Type], ...] | None = None      # a record's; None: not known
    element: Type | None = None                             # a collection's
    keyed: bool = False                                     # INDEX BY: no constructor, no EXTEND
    text_keys: bool = False                                 # INDEX BY VARCHAR2: no BULK COLLECT
    varray: bool = False                                    # no DELETE of one element
    tag: int | None = None                                  # its declaration: two equal types are still two types


ANY_TYPE = Type(ANY)
PLAIN, FLAG = Type(VALUE), Type(BOOL)


@dataclass(frozen=True)
class Parameter:
    name: str
    mode: str                                               # IN, OUT or IN OUT
    type: Type
    optional: bool


@dataclass(frozen=True)
class Routine:
    kind: str                                               # FUNCTION or PROCEDURE
    params: tuple[Parameter, ...]
    returns: Type | None
    public: bool = True                                     # SQL can call it


@dataclass
class Symbol:
    kind: str                       # variable, constant, in, index, type, cursor, exception, routine
    type: Type = PLAIN
    routines: list[Routine] = field(default_factory=list)
    params: tuple[Parameter, ...] = ()                      # a cursor's
    not_null: bool = False
    code: int | None = None                                 # an exception's error number
    strong: bool = True                                     # False: a REF CURSOR variable, columns not known


class Scope:
    def __init__(self, parent: Scope | None = None):
        self.parent, self.names = parent, {}

    def find(self, name: str) -> Symbol | None:
        scope: Scope | None = self
        while scope is not None:
            if name in scope.names:
                return scope.names[name]
            scope = scope.parent
        return None


@dataclass
class Source:
    """One item of a FROM list."""

    alias: str | None
    table: str | None                                       # its own name, usable when it has no alias
    columns: tuple[str, ...]
    real: bool = True                                       # a table, not a view, a query or DUAL


@dataclass
class Query:
    sources: list[Source] = field(default_factory=list)
    used: list[tuple[str, str]] = field(default_factory=list)   # columns named outside an aggregate
    aggregates: int = 0
    clause: str = "SELECT"
    in_aggregate: bool = False
    distinct: bool = False
    subqueries: int = 0
    groups: tuple[bool, list] = (False, [])                     # (grouped?, the columns of GROUP BY)

def canonical(word: str) -> str:
    return word[1:-1] if word.startswith('"') else word.upper()


# ---------------------------------------------------------------- the upload


class World:
    """The objects of the upload, each read once and only when code uses it."""

    def __init__(self, objects: Iterable[IRObject], changes=None):
        self.changes = changes                                          # package_ddl.Changes, or None
        self.schemas: dict[str, dict[str, list[IRObject]]] = defaultdict(lambda: defaultdict(list))
        self.package_specs: dict[str, tuple[str, str] | None] = {}      # package id -> (source, masked) of the spec
        self._read: dict[str, object] = {}
        self.tables: dict[str, object] = {}                             # package_ddl's, by object id
        for obj in objects:
            if obj.package is None and obj.type is not ObjectType.TRIGGER:
                self.schemas[parse_object_id(obj.object_id).schema.upper()][_declared_name(obj)].append(obj)

    def find(self, schema: str, name: str) -> list[IRObject]:
        return self.schemas[schema].get(name, []) if schema in self.schemas else []

    def only(self, schema: str, name: str, at: int) -> IRObject | None:
        """The one object of that name. Tables, views, sequences, packages and standalone routines share their names,
        so Oracle takes no second one."""
        found = self.find(schema, name)
        if len(found) > 1:
            raise NotUnderstood(at, f"the upload has more than one object called {name.lower()}")
        if found and self.changes is not None and found[0].object_id in self.changes.lost:
            raise NotUnderstood(at, f"{name.lower()} does not stay as it was created: {self.changes.lost[found[0].object_id]}")
        return found[0] if found else None

    def failure(self, key: str) -> NotUnderstood:
        """What ``once`` caught for ``key``, with its place in that object's own source."""
        return self._read[key]

    def once(self, key: str, at: int, what: str, read):
        """``read()``, once; NotUnderstood of it becomes one of the code at ``at`` that uses the object."""
        if key not in self._read:
            self._read[key] = None
            try:
                self._read[key] = read()
            except NotUnderstood as exc:
                self._read[key] = exc
            except RecursionError:
                self._read[key] = NotUnderstood(0, _TOO_DEEP)
        found = self._read[key]
        if isinstance(found, NotUnderstood):
            raise NotUnderstood(at, f"uses {what}, which PixelVyne does not fully understand: {found.why}")
        if found is None:
            raise NotUnderstood(at, f"uses {what}, which leads back to itself")
        return found


def _declared_name(obj: IRObject) -> str:
    match = re.match(r"\s*CREATE\b[^\"(;]*?\b(?:TABLE|VIEW|SEQUENCE|FUNCTION|PROCEDURE|PACKAGE(?:\s+BODY)?)\s+"
                     r"(?:(?:\"[^\"]+\"|[\w$#]+)\s*\.\s*)?(\"[^\"]+\"|[\w$#]+)", obj.source_code, re.I)
    return canonical(match.group(1)) if match else obj.name.upper()


def _tokens_of(source: str) -> _Tokens:
    try:
        return _Tokens(source, mask_oracle(source, keep_positions=True))
    except ValueError as exc:
        raise NotUnderstood(0, f"it cannot be read ({exc})") from None


class _Tokens:
    def __init__(self, source: str, masked: str, start: int = 0, end: int | None = None):
        self.source = source
        found = list(_TOKEN.finditer(masked, start, len(masked) if end is None else end))
        self.raw = [m.group() for m in found]
        self.up = [w if w[0] in "'\"" else w.upper() for w in self.raw]
        self.at = [m.start() for m in found]
        self.end = [m.end() for m in found]
        self.i = 0

    def word(self, ahead: int = 0) -> str:
        return self.up[self.i + ahead] if self.i + ahead < len(self.up) else ""


# ---------------------------------------------------------------- the reader


class Reader(_Tokens):
    """Reads one piece of code. ``package``: the scope of the package it belongs to, or None."""

    def __init__(self, world: World, schema: str, source: str, masked: str, start: int = 0, end: int | None = None,
                 *, scope: Scope | None = None, package: str | None = None):
        super().__init__(source, masked, start, end)
        self.world, self.schema, self.package = world, schema, package
        self.scope = Scope(scope)
        self.package_scope = scope
        self.queries: list[Query] = []
        self.loops: list[str | None] = []
        self.returns: Type | None | str = "none"             # "none": not in a routine
        self.handler = False
        self.view = False
        self.routine_level = False                            # in the declarations of a routine itself
        self.autonomous = False                               # that routine has its PRAGMA already
        self.specification = False                            # reading a package specification
        self.wall = 0                                         # the queries before it are out of sight of an inline view
        self.itself: tuple = (None, None)                     # a standalone routine that may call itself

    # -- tokens

    def fail(self, why: str, i: int | None = None):
        i = self.i if i is None else i
        if not self.at:
            raise NotUnderstood(0, why)
        raise NotUnderstood(self.at[i] if i < len(self.at) else self.end[-1] - 1, why)

    def expected(self, what: str):
        found = self.raw[self.i] if self.i < len(self.raw) else "the end of the code"
        self.fail(f"PixelVyne does not understand {found} here (it expected {what})")

    def accept(self, *words: str) -> bool:
        """Takes ``words`` if they come next, all of them."""
        if all(self.word(k) == w for k, w in enumerate(words)):
            self.i += len(words)
            return True
        return False

    def expect(self, *words: str) -> None:
        for word in words:
            if not self.accept(word):
                self.expected(word)

    def is_name(self, ahead: int = 0) -> bool:
        word = self.word(ahead)
        return word.startswith('"') or bool(word) and word[0].isalpha() and word not in _STRUCTURE

    def name(self, what: str = "a name") -> str:
        if not self.is_name():
            self.expected(what)
        found = canonical(self.raw[self.i])
        if not 1 <= len(found) <= 30:
            self.fail(f"{self.raw[self.i]}: not every Oracle version takes a name of this length")
        self.i += 1
        return found

    def whole_number(self, least: int, most: int) -> int:
        sign = -1 if self.accept("-") else 1
        if not self.word().isdigit() or not least <= sign * int(self.word()) <= most:
            self.expected(f"a whole number from {least} to {most}")
        self.i += 1
        return sign * int(self.raw[self.i - 1])

    def literal_text(self) -> str:
        return self.source[self.at[self.i]:self.end[self.i]]

    @property
    def in_sql(self) -> bool:
        return bool(self.queries)

    # -- declarations

    def declare(self, name: str, symbol: Symbol, i: int) -> None:
        if name in self.scope.names:
            self.fail(f"{name.lower()} is declared twice in the same block", i)
        self.scope.names[name] = symbol

    def type(self, *, constrained: bool = True) -> Type:
        """A data type. ``constrained``: a variable's (VARCHAR2 needs a length); else a parameter's (none allowed)."""
        word, first = self.word(), self.i
        if word in _TYPES:
            self.i += 1
            needs, most = _TYPES[word]
            if self.word() == "(":
                if not constrained:
                    self.fail(f"a parameter or return type cannot have a size ({self.raw[first]}(...))")
                if not most:
                    self.expected(f"no size after {word}")
                self.i += 1
                top = {"NUMBER": 38, "NUMERIC": 38, "DECIMAL": 38, "FLOAT": 126, "TIMESTAMP": 9,
                       "NVARCHAR2": 16383, "NCHAR": 16383}.get(word, 32767)
                if self.in_sql:
                    top = min(top, {"VARCHAR2": 4000, "CHAR": 2000}.get(word, top))
                self.whole_number(0 if word == "TIMESTAMP" else 1, top)
                if most == 2 and self.accept(","):
                    self.whole_number(-84, 127)
                if word in ("VARCHAR2", "CHAR") and self.word() in ("CHAR", "BYTE"):
                    self.i += 1
                self.expect(")")
            elif needs and constrained:
                self.fail(f"a variable of type {word} needs a length", first)
            if word == "TIMESTAMP" and self.accept("WITH"):
                self.accept("LOCAL")
                self.expect("TIME", "ZONE")
            return FLAG if word == "BOOLEAN" else Type(CURSOR) if word == "SYS_REFCURSOR" else PLAIN
        parts = self.dotted()
        written = ".".join(self.raw[first:self.i:2])
        if self.accept("%"):
            if self.accept("ROWTYPE"):
                return self.row_type(parts, written, first)
            self.expect("TYPE")
            return self.anchor(parts, written, first)
        symbol = self.scope.find(parts[0]) if len(parts) == 1 else self.package_symbol(parts, first)
        if symbol is None or symbol.kind != "type":
            self.fail(f"{written} is not a type PixelVyne can find", first)
        return symbol.type

    def dotted(self) -> list[str]:
        parts = [self.name()]
        while self.word() == "." and self.is_name(1):
            self.i += 1
            parts.append(self.name())
        return parts

    def row_type(self, parts: list[str], written: str, first: int) -> Type:
        symbol = self.scope.find(parts[0]) if len(parts) == 1 else self.package_symbol(parts, first)
        if symbol is not None and symbol.kind == "cursor" and symbol.strong:
            return symbol.type
        if symbol is not None:
            self.fail(f"{written}%ROWTYPE: {written} is not a table or cursor", first)
        columns = self.table(parts, first)[1]
        return Type(RECORD, tuple((c, PLAIN) for c in columns))

    def anchor(self, parts: list[str], written: str, first: int) -> Type:
        symbol = self.scope.find(parts[0])
        if symbol is None and len(parts) > 1:
            symbol = self.package_symbol(parts, first)
            if symbol is not None:
                parts = parts[-1:]
        if symbol is not None:
            if symbol.kind not in ("variable", "constant", "in", "index"):
                self.fail(f"{written}%TYPE: {written} is not a variable or column", first)
            if symbol.not_null:
                self.fail(f"{written} is NOT NULL, and so is every variable of its type", first)
            found = symbol.type
            for part in parts[1:]:
                found = self.field(found, part, written, first)
            return found
        if len(parts) not in (2, 3):
            self.fail(f"{written}%TYPE: {written} is declared nowhere PixelVyne can see", first)
        if parts[-1] not in self.table(parts[:-1], first)[1]:
            self.fail(f"{written}%TYPE: the upload declares no such column", first)
        return PLAIN

    def field(self, record: Type, name: str, written: str, i: int) -> Type:
        if record.kind != RECORD or record.fields is None:
            self.fail(f"{written}: only a record has fields", i)
        found = [t for n, t in record.fields if n == name]
        if len(found) != 1:
            self.fail(f"{written}: the record has no such field", i)
        return found[0]

    def declarations(self) -> None:
        """Everything up to BEGIN."""
        routine = False
        while self.word() != "BEGIN":
            if self.word() in ("FUNCTION", "PROCEDURE"):
                routine = True
                self.local_routine()
            elif routine:
                self.fail("a declaration after a routine is not allowed")
            else:
                self.declaration()

    def declaration(self) -> None:
        first = self.i
        if self.accept("PRAGMA"):
            return self.pragma()
        if self.accept("TYPE"):
            i = self.i
            name = self.name()
            self.expect("IS")
            self.declare(name, Symbol("type", replace(self.type_body(), tag=next(_TAGS))), i)
            return self.expect(";")
        if self.accept("SUBTYPE"):
            i = self.i
            name = self.name()
            self.expect("IS")
            self.declare(name, Symbol("type", self.type()), i)
            return self.expect(";")
        if self.accept("CURSOR"):
            return self.cursor()
        name = self.name("a declaration")
        if self.accept("EXCEPTION"):
            if name in EXCEPTIONS or self.scope.find(name) is not None:
                self.fail(f"a second exception {name.lower()} is not understood", first)
            self.declare(name, Symbol("exception"), first)
            return self.expect(";")
        constant = self.accept("CONSTANT")
        found = self.type()
        if found.kind == CURSOR and (constant or self.scope is self.package_scope):
            self.fail("a package cannot declare a cursor variable (PLS-00994), nor can it be constant", first)
        not_null = not constant and found.kind == VALUE and self.accept("NOT", "NULL")
        if not_null:
            if not self.accept(":="):
                self.expect("DEFAULT")
            self.literal()
        else:
            self.value(found, needed="a constant needs a value" if constant else None)
        self.declare(name, Symbol("constant" if constant else "variable", found, strong=found.kind != CURSOR,
                                  not_null=not_null), first)
        self.expect(";")
        return None

    def value(self, wanted: Type, needed: str | None = None) -> bool:
        """[:= | DEFAULT expression]"""
        if self.accept(":=") or self.accept("DEFAULT"):
            i = self.i
            self.fits(wanted, self.expression(), i)
            return True
        if needed:
            self.fail(needed)
        return False

    def fits(self, wanted: Type, given: Type, i: int) -> None:
        if given.kind == ANY and wanted.kind == BOOL and self.in_sql:
            self.fail("NULL is not a condition in SQL", i)
        if given.kind == ANY and wanted.kind in (TABLE, CURSOR):
            self.fail(f"NULL cannot be used as a {wanted.kind} here", i)
        if ANY in (wanted.kind, given.kind):
            return
        same = wanted.kind == given.kind
        if same and wanted.kind == RECORD:
            # A row fits a record type of the code, or a row with the same columns; a record of such a type fits only
            # its own type.
            columns = [[name for name, _ in t.fields or ()] for t in (wanted, given)]
            same = wanted.tag == given.tag if given.tag is not None else \
                len(columns[0]) == len(columns[1]) and (wanted.tag is not None or columns[0] == columns[1])
        elif same and wanted.kind == TABLE:
            same = wanted.tag is not None and wanted.tag == given.tag
        if not same:
            self.fail(f"a {given.kind} cannot be used as a {wanted.kind} here", i)

    def pragma(self) -> None:
        if self.accept("AUTONOMOUS_TRANSACTION", ";"):
            if not self.routine_level:
                self.fail("PRAGMA AUTONOMOUS_TRANSACTION belongs to the declarations of a routine", self.i - 2)
            if self.autonomous:
                self.fail("PRAGMA AUTONOMOUS_TRANSACTION is given twice", self.i - 2)
            self.autonomous = True
            return
        self.expect("EXCEPTION_INIT", "(")
        i = self.i
        symbol = self.scope.names.get(self.name())
        if symbol is None or symbol.kind != "exception":
            self.fail(f"PRAGMA EXCEPTION_INIT needs an exception declared in the same block, not {self.raw[i]}", i)
        self.expect(",")
        code = self.whole_number(-20999, -20000)
        scope: Scope | None = self.scope
        while scope is not None:                                # two exceptions of one number cannot both be handled
            if any(other.code == code for other in scope.names.values()):
                self.fail(f"the error number {code} is given twice", i)
            scope = scope.parent
        if symbol.code is not None:
            self.fail(f"{self.raw[i]} gets a second error number", i)
        symbol.code = code
        self.expect(")", ";")

    def type_body(self) -> Type:
        if self.accept("RECORD", "("):
            fields: list[tuple[str, Type]] = []
            while True:
                i = self.i
                name = self.name("a field")
                if name in dict(fields):
                    self.fail(f"field {name.lower()} is declared twice", i)
                found = self.element_type()
                self.value(found)
                fields.append((name, found))
                if not self.accept(","):
                    break
            self.expect(")")
            return Type(RECORD, tuple(fields))
        if self.accept("REF", "CURSOR"):
            return Type(CURSOR)
        if self.accept("VARRAY", "("):
            self.whole_number(1, 2147483647)
            self.expect(")", "OF")
            return Type(TABLE, element=self.element_type(), varray=True)
        self.expect("TABLE", "OF")
        element, keyed, text_keys = self.element_type(), False, False
        if self.accept("INDEX", "BY"):
            keyed = True
            if self.word() not in ("PLS_INTEGER", "BINARY_INTEGER", "VARCHAR2"):
                self.expected("PLS_INTEGER, BINARY_INTEGER or VARCHAR2(n)")
            text_keys = self.word() == "VARCHAR2"
            self.type()
        return Type(TABLE, element=element, keyed=keyed, text_keys=text_keys)

    def element_type(self) -> Type:
        i, found = self.i, self.type()
        if found.kind != VALUE:
            self.fail(f"a record or collection of {found.kind} values is not understood", i)
        return found

    def cursor(self) -> None:
        i = self.i
        name = self.name()
        scope, self.scope = self.scope, Scope(self.scope)
        params = self.parameters(cursor=True)
        returned = None
        if self.accept("RETURN"):
            returned = self.type()
        if returned is not None and self.word() == ";":               # a specification's: the body defines it
            self.scope = scope
            self.declare(name, Symbol("cursor", returned, params=params), i)
            return self.expect(";")
        self.expect("IS")
        columns = self.query("cursor")
        self.scope = scope
        found = self.row_of(columns)
        if returned is not None and (returned.kind != RECORD or len(returned.fields or ()) != len(columns)):
            self.fail(f"cursor {name.lower()} selects another number of columns than its RETURN type has", i)
        previous = self.scope.names.get(name)
        if previous is not None and previous.kind == "cursor" and returned is not None and self.returns == "none":
            del self.scope.names[name]                               # declared in the specification
        self.declare(name, Symbol("cursor", returned or found, params=params), i)
        return self.expect(";")

    def row_of(self, columns: list[str | None]) -> Type:
        """A cursor's row; a column without a name, or two with one name, cannot be used by name."""
        return Type(RECORD, tuple((c if c is not None and columns.count(c) == 1 else f"?{k}", PLAIN)
                                  for k, c in enumerate(columns)))

    def parameters(self, *, cursor: bool = False) -> tuple[Parameter, ...]:
        """( name [IN|OUT|IN OUT [NOCOPY]] type [default], ...), declared in the current scope."""
        found: list[Parameter] = []
        places: list[int] = []
        if not self.accept("("):
            return ()
        while True:
            i = self.i
            name, mode = self.name("a parameter"), "IN"
            if self.accept("IN"):
                mode = "IN OUT" if self.accept("OUT") else "IN"
            elif self.accept("OUT"):
                mode = "OUT"
            if mode != "IN":
                if cursor:
                    self.fail("a cursor takes IN parameters only", i)
                self.accept("NOCOPY")
            wanted = self.type(constrained=False)
            optional = False
            if self.word() in (":=", "DEFAULT"):
                if mode != "IN":
                    self.fail("only an IN parameter has a default", i)
                optional = self.value(wanted)
            found.append(Parameter(name, mode, wanted, optional))
            places.append(i)
            if not self.accept(","):
                break
        self.expect(")")
        for p, i in zip(found, places, strict=True):             # a default cannot use another parameter
            self.declare(p.name, Symbol("in" if p.mode == "IN" else "variable", p.type, strong=p.type.kind != CURSOR), i)
        return tuple(found)

    def heading(self, *, public: bool = True) -> tuple[str, Routine]:
        """FUNCTION|PROCEDURE name [(parameters)] [RETURN type] [options]; its parameters go into the scope."""
        kind = self.word()
        if kind not in ("FUNCTION", "PROCEDURE"):
            self.expected("FUNCTION or PROCEDURE")
        self.i += 1
        name = self.name()
        params = self.parameters()
        returns = None
        if kind == "FUNCTION":
            self.expect("RETURN")
            returns = self.type(constrained=False)
            seen = set()
            while self.word() in ("DETERMINISTIC", "PARALLEL_ENABLE") and self.word() not in seen:
                seen.add(self.word())
                self.i += 1
        return name, Routine(kind, params, returns, public)

    def routine_symbol(self, name: str, routine: Routine, i: int) -> None:
        symbol = self.scope.names.get(name)
        if symbol is None:
            self.scope.names[name] = Symbol("routine", routines=[routine])
        elif symbol.kind != "routine":
            self.fail(f"{name.lower()} is declared twice in the same block", i)
        elif not any(_same_heading(routine, r) for r in symbol.routines):
            symbol.routines.append(routine)

    def local_routine(self) -> None:
        """A routine inside a routine: declared, or declared and implemented."""
        i, outer = self.i, self.scope
        self.scope = Scope(outer)
        name, routine = self.heading(public=False)
        inner, self.scope = self.scope, outer
        if self.accept(";"):
            self.fail(f"the forward declaration of local routine {name.lower()} is not followed", i)
        if outer.find(name) is not None:
            self.fail(f"a second {name.lower()} in the same routine or package is not understood", i)
        self.routine_symbol(name, routine, i)
        self.scope = inner
        self.implementation(name, routine)
        self.scope = outer

    def implementation(self, name: str, routine: Routine) -> None:
        """IS|AS declarations BEGIN ... END [name]; in the scope that holds the parameters: a local cannot have the name
        of one."""
        if not self.accept("IS"):
            self.expect("AS")
        saved = self.returns, self.loops, self.handler
        self.returns, self.loops, self.handler = routine.returns, [], False
        level, self.routine_level = self.routine_level, True
        autonomous, self.autonomous = self.autonomous, False
        self.declarations()
        self.routine_level = False
        self.block(name)
        self.routine_level, self.autonomous = level, autonomous
        self.returns, self.loops, self.handler = saved

    # -- statements

    def block(self, name: str | None) -> None:
        """BEGIN statements [EXCEPTION handlers] END [name];"""
        self.expect("BEGIN")
        self.statements("END", "EXCEPTION")
        if self.accept("EXCEPTION"):
            self.handlers()
        self.expect("END")
        if self.word() != ";":
            i = self.i
            if name is None or self.name("a semicolon") != name:
                self.fail(f"{self.raw[i]} does not name the block that ends here", i)
        self.expect(";")

    def handlers(self) -> None:
        saved, self.handler = self.handler, True
        seen: set[str] = set()
        while self.accept("WHEN"):
            if "OTHERS" in seen:
                self.fail("WHEN OTHERS must be the last handler")
            if self.accept("OTHERS"):
                seen.add("OTHERS")
            else:
                while True:
                    if self.word(1) == ".":
                        self.fail("a handler for an exception of another unit is not understood")
                    name = self.exception()
                    if name in seen:
                        self.fail(f"exception {name.lower()} has two handlers", self.i - 1)
                    seen.add(name)
                    if not self.accept("OR"):
                        break
            self.expect("THEN")
            self.statements("WHEN", "END")
        if not seen:
            self.expected("WHEN")
        self.handler = saved

    def exception(self) -> str:
        first = self.i
        parts = self.dotted()
        written = ".".join(parts)
        symbol = self.scope.find(parts[0]) if len(parts) == 1 else self.package_symbol(parts, first)
        if symbol is None and len(parts) == 1 and parts[0] in EXCEPTIONS:
            return written
        if symbol is None or symbol.kind != "exception":
            self.fail(f"{written.lower()} is not an exception PixelVyne can find", first)
        return written

    def statements(self, *ends: str) -> None:
        """One or more statements, up to one of ``ends``."""
        count = 0
        while self.word() not in ends:
            self.statement()
            count += 1
        if not count:
            self.fail(f"there is no statement before {self.word()}")

    def statement(self) -> None:
        word, first = self.word(), self.i
        label = None
        if self.accept("<<"):
            label = self.name("a label")
            self.expect(">>")
            word = self.word()
            if word not in ("LOOP", "WHILE", "FOR", "BEGIN", "DECLARE"):
                self.fail("a label is understood only before a loop or a block", first)
        simple = {"NULL": self.null, "RETURN": self.return_, "IF": self.if_, "CASE": self.case_statement,
                  "EXIT": self.exit, "CONTINUE": self.exit, "RAISE": self.raise_, "SELECT": self.select_into,
                  "INSERT": self.dml, "UPDATE": self.dml, "DELETE": self.dml, "OPEN": self.open,
                  "FETCH": self.fetch, "CLOSE": self.close, "COMMIT": self.transaction, "ROLLBACK": self.transaction,
                  "SAVEPOINT": self.transaction, "EXECUTE": self.execute}
        if word in ("LOOP", "WHILE", "FOR"):
            self.loop(label)
        elif word in ("BEGIN", "DECLARE"):
            outer, handler = self.scope, self.handler
            self.scope, self.handler = Scope(outer), False    # RAISE; in a block inside a handler: a person decides
            if self.accept("DECLARE"):
                self.declarations()
            self.block(label)
            self.scope, self.handler = outer, handler
        elif word in simple:
            simple[word]()
        else:
            self.assignment_or_call()

    def null(self) -> None:
        self.expect("NULL", ";")

    def return_(self) -> None:
        i = self.i
        self.expect("RETURN")
        if self.returns == "none":
            self.fail("RETURN outside a routine", i)
        if self.returns is not None:
            if self.word() == ";":
                self.fail("a function must return a value", i)
            i = self.i
            self.fits(self.returns, self.expression(), i)
        self.expect(";")

    def condition(self) -> None:
        i = self.i
        self.fits(FLAG, self.expression(), i)

    def if_(self) -> None:
        self.expect("IF")
        self.condition()
        self.expect("THEN")
        self.statements("ELSIF", "ELSE", "END")
        while self.accept("ELSIF"):
            self.condition()
            self.expect("THEN")
            self.statements("ELSIF", "ELSE", "END")
        if self.accept("ELSE"):
            self.statements("END")
        self.expect("END", "IF", ";")

    def case_statement(self) -> None:
        self.expect("CASE")
        subject = self.case_subject()
        if self.word() != "WHEN":
            self.expected("WHEN")
        while self.accept("WHEN"):
            i = self.i
            self.fits(FLAG if subject is None else subject, self.expression(), i)
            self.expect("THEN")
            self.statements("WHEN", "ELSE", "END")
        if self.accept("ELSE"):
            self.statements("END")
        self.expect("END", "CASE", ";")

    def case_subject(self) -> Type | None:
        if self.word() == "WHEN":
            return None
        i, found = self.i, self.expression()
        if found.kind != VALUE:
            self.fail(f"CASE of a {found.kind} is not understood", i)
        return found

    def exit(self) -> None:
        i = self.i
        self.i += 1
        if not self.loops:
            self.fail(f"{self.raw[i]} outside a loop", i)
        if self.word() not in (";", "WHEN"):
            at = self.i
            if self.name("a loop's label") not in self.loops:
                self.fail(f"{self.raw[at]} is not the label of a loop around this statement", at)
        if self.accept("WHEN"):
            self.condition()
        self.expect(";")

    def raise_(self) -> None:
        i = self.i
        self.expect("RAISE")
        if self.word() == ";":
            if not self.handler:
                self.fail("RAISE without a name outside an exception handler", i)
        else:
            self.exception()
        self.expect(";")

    def loop(self, label: str | None) -> None:
        outer = self.scope
        self.scope = Scope(outer)
        if self.accept("WHILE"):
            self.condition()
        elif self.accept("FOR"):
            i = self.i
            name = self.name("a loop variable")
            self.expect("IN")
            self.declare(name, self.loop_range(), i)
        self.expect("LOOP")
        self.loops.append(label)
        self.statements("END")
        self.loops.pop()
        self.expect("END", "LOOP")
        if self.word() != ";":
            i = self.i
            if self.name("a semicolon") != label:
                self.fail(f"{self.raw[i]} does not name the loop that ends here", i)
        self.expect(";")
        self.scope = outer

    def loop_range(self) -> Symbol:
        if self.word() == "(" and self.word(1) == "SELECT":
            self.i += 1
            columns = self.query("cursor")
            self.expect(")")
            return Symbol("index", self.row_of(columns))
        if self.is_name():
            i = self.i
            symbol = self.cursor_symbol(needed=False)
            if symbol is not None:
                if not symbol.strong:
                    self.fail("a cursor variable cannot be read by a FOR loop", i)
                self.arguments_of(symbol, i)
                return Symbol("index", symbol.type)
            self.i = i
        self.accept("REVERSE")
        self.certain()
        self.expect("..")
        self.certain()
        return Symbol("index")

    def plain(self) -> None:
        """An expression that is a plain value."""
        i = self.i
        self.fits(PLAIN, self.additive(), i)

    def certain(self) -> None:
        """A plain value that is not a bare NULL: Oracle would have to choose a type for it."""
        i = self.i
        self.not_null(self.additive(), i)

    def not_null(self, found: Type, i: int) -> None:
        if found.kind == ANY:
            self.fail("whether Oracle takes a bare NULL here is not certain", i)
        self.fits(PLAIN, found, i)

    # cursors

    def cursor_symbol(self, needed: bool = True) -> Symbol | None:
        first = self.i
        parts = self.dotted()
        symbol = self.scope.find(parts[0]) if len(parts) == 1 else self.package_symbol(parts, first, needed=False)
        if symbol is not None and (symbol.kind == "cursor" or symbol.kind in ("variable", "in")
                                   and symbol.type.kind == CURSOR):
            return symbol
        if needed:
            self.fail(f"{'.'.join(parts).lower()} is not a cursor PixelVyne can find", first)
        return None

    def arguments_of(self, symbol: Symbol, i: int) -> None:
        self.arguments([Routine("cursor", symbol.params, None)], "the cursor", i)

    def open(self) -> None:
        self.expect("OPEN")
        i = self.i
        symbol = self.cursor_symbol()
        if symbol.kind == "cursor":
            self.arguments_of(symbol, i)
        else:
            if symbol.kind == "in":
                self.fail("an IN parameter cannot be opened", i)
            self.expect("FOR")
            if self.word() == "SELECT":
                self.query("cursor")
            else:
                self.certain()
                self.using()
        self.expect(";")

    def using(self) -> None:
        if self.accept("USING"):
            while True:
                self.accept("IN")
                self.certain()
                if not self.accept(","):
                    break

    def fetch(self) -> None:
        self.expect("FETCH")
        i = self.i
        symbol = self.cursor_symbol()
        count = len(symbol.type.fields or ()) if symbol.kind == "cursor" else None
        self.into(count, i)
        self.expect(";")

    def close(self) -> None:
        self.expect("CLOSE")
        i = self.i
        if self.cursor_symbol().kind == "in":
            self.fail("an IN parameter cannot be closed", i)
        self.expect(";")

    def transaction(self) -> None:
        if self.accept("SAVEPOINT"):
            self.name()
        else:
            rollback = self.word() == "ROLLBACK"
            self.i += 1
            self.accept("WORK")
            if rollback and self.accept("TO"):
                self.accept("SAVEPOINT")
                self.name()
        self.expect(";")

    def execute(self) -> None:
        self.expect("EXECUTE", "IMMEDIATE")
        i = self.i
        self.certain()
        if self.word() == "INTO":
            self.into(None, i)
        self.using()
        self.expect(";")

    def into(self, count: int | None, i: int) -> None:
        """[BULK COLLECT] INTO targets, for ``count`` columns (None: not known)."""
        bulk = self.accept("BULK", "COLLECT")
        self.expect("INTO")
        targets = [self.target()]
        while self.accept(","):
            targets.append(self.target())
        if bulk:
            if any(t.kind != TABLE for t in targets):
                self.fail("BULK COLLECT needs a collection", i)
            if any(t.text_keys for t in targets):
                self.fail("BULK COLLECT cannot fill a collection with INDEX BY VARCHAR2", i)
            targets = [t.element for t in targets]
        if any(kind != VALUE for t in targets if t.kind == RECORD for kind in (f.kind for _, f in t.fields or ())):
            self.fail("INTO a record with fields that are no plain values is not understood", i)
        if len(targets) == 1 and targets[0].kind == RECORD:
            if count is not None and len(targets[0].fields or ()) != count:
                self.fail(f"{count} columns do not fit the record's {len(targets[0].fields or ())} fields", i)
            return
        if any(t.kind not in (VALUE, ANY) for t in targets):
            self.fail("INTO needs plain variables or one record", i)
        if count is not None and count != len(targets):
            self.fail(f"{count} columns are read into {len(targets)} variables", i)

    # assignments and calls

    def literal(self) -> None:
        """A number or a string that is not empty: all that a NOT NULL variable takes here."""
        if not _NUMBER.match(self.word()) and not (self.word().startswith("'") and len(self.word()) > 2):
            self.expected("a number or text for a variable that is NOT NULL")
        self.i += 1

    def target(self, *, literal: bool = False) -> Type:
        """Something that can be assigned: its type. ``literal``: by a literal, which a NOT NULL variable needs."""
        first = self.i
        name = self.name("a variable")
        symbol = self.scope.find(name)
        if symbol is None and self.word() == ".":
            self.i = first
            parts = self.dotted()
            symbol = self.package_symbol(parts, first)
        if symbol is None:
            self.fail(f"{name.lower()} is declared nowhere PixelVyne can see", first)
        why = {"in": "an IN parameter", "index": "a loop variable", "constant": "a constant"}.get(symbol.kind)
        if why:
            self.fail(f"{name.lower()} is {why}, so it cannot be assigned", first)
        if symbol.kind != "variable":
            self.fail(f"{name.lower()} is not a variable", first)
        if symbol.not_null and not literal:
            self.fail(f"{name.lower()} is NOT NULL, and only a literal is understood as its value", first)
        found = symbol.type
        while True:
            if self.word() == "." and self.is_name(1):
                self.i += 1
                i = self.i
                found = self.field(found, self.name(), ".".join(self.raw[first:self.i:2]), i)
            elif self.word() == "(" and found.kind == TABLE:
                self.i += 1
                self.plain()
                self.expect(")")
                found = found.element
            else:
                return found

    def assignment_or_call(self) -> None:
        first = self.i
        if not self.is_name() and self.word() not in ("RAISE_APPLICATION_ERROR", "DBMS_OUTPUT"):
            self.expected("a statement")
        end = self.i
        depth = 0
        while end < len(self.up) and (depth or self.up[end] not in (":=", ";")):
            depth += (self.up[end] == "(") - (self.up[end] == ")")
            end += 1
        if end < len(self.up) and self.up[end] == ":=":
            symbol = self.scope.find(canonical(self.raw[first]))
            literal = symbol is not None and symbol.not_null
            wanted = self.target(literal=literal)
            self.expect(":=")
            i = self.i
            if literal:
                self.literal()
            elif wanted.kind != VALUE or not self.sequence_value(";"):
                self.fits(wanted, self.expression(), i)
            return self.expect(";")
        if self.accept("RAISE_APPLICATION_ERROR") and self.scope.find("RAISE_APPLICATION_ERROR") is None:
            self.plain_arguments("RAISE_APPLICATION_ERROR", 2, 3, first)
            return self.expect(";")
        if self.accept("DBMS_OUTPUT", "."):
            name = self.name()
            if name not in _OUTPUT:
                self.fail(f"DBMS_OUTPUT.{name} is not a call PixelVyne knows", first)
            self.plain_arguments(f"DBMS_OUTPUT.{name}", _OUTPUT[name], _OUTPUT[name], first)
            return self.expect(";")
        parts = self.dotted()
        if self.word() == "." and self.word(1) == "DELETE":              # a reserved word, but also a method
            self.i += 2
            parts.append("DELETE")
        written = ".".join(self.raw[first:self.i:2])
        symbol = self.scope.find(parts[0])
        if len(parts) == 2 and symbol is not None and symbol.type.kind == TABLE and symbol.kind == "variable" \
                and parts[1] in ("DELETE", "EXTEND", "TRIM"):
            if parts[1] != "DELETE" and symbol.type.keyed:
                self.fail(f"{written}: not for a collection with INDEX BY", first)
            self.plain_arguments(written, 0, 0 if parts[1] == "DELETE" and symbol.type.varray
                                 else 2 if parts[1] != "TRIM" else 1, first)
            return self.expect(";")
        routines = [r for r in self.routines(parts, written, first) if r.kind == "PROCEDURE"]
        if not routines:
            self.fail(f"{written} is not a procedure", first)
        self.arguments(routines, written, first)
        return self.expect(";")

    def plain_arguments(self, name: str, least: int, most: int, i: int) -> None:
        count = 0
        if self.accept("("):
            while self.word() != ")" or count:
                k = self.i
                given = self.expression()
                if name == "RAISE_APPLICATION_ERROR" and count == 2:
                    if given.kind != BOOL:
                        self.fail(f"the third argument of {name} is TRUE or FALSE", k)
                elif given.kind not in (VALUE, ANY):
                    self.fail(f"{name} does not take a {given.kind}", k)
                if given.kind == ANY and count == 0 and name in _BUILTIN:
                    self.not_null(given, k)
                count += 1
                if not self.accept(","):
                    break
            self.expect(")")
        if not least <= count <= most:
            self.fail(f"{name} takes {least}{'' if least == most else f' to {most}'} arguments, not {count}", i)

    def routines(self, parts: list[str], written: str, i: int) -> list[Routine]:
        """The routines a name means: local, of the package, standalone, or of another package."""
        symbol = self.scope.find(parts[0]) if len(parts) == 1 else None
        if symbol is None and len(parts) > 1:
            symbol = self.package_symbol(parts, i, needed=False)
        if symbol is not None:
            if symbol.kind != "routine":
                self.fail(f"{written} is not a routine", i)
            if self.specification and symbol in self.package_scope.names.values():
                self.fail(f"the specification calls its own {written} before the body exists", i)
            return symbol.routines
        schema, rest = self.split_schema(parts)
        one = self.world.only(schema, rest[0], self.at[i])
        found = [one] if one is not None and one.type in (ObjectType.FUNCTION, ObjectType.PROCEDURE) else []
        if len(rest) != 1 or not found:
            self.fail(f"{written} is declared nowhere PixelVyne can see: not in the routine, not in the package, not in "
                      "the upload", i)
        if found[0].object_id == self.itself[0]:
            return [self.itself[1]]
        return [read_standalone(self.world, found[0], self.at[i])]

    def split_schema(self, parts: list[str]) -> tuple[str, list[str]]:
        if len(parts) > 1 and parts[0] in self.world.schemas and not self.world.find(self.schema, parts[0]):
            return parts[0], parts[1:]
        return self.schema, parts

    def package_symbol(self, parts: list[str], i: int, needed: bool = True) -> Symbol | None:
        """What [schema.]package.name means; None when no uploaded package is named."""
        schema, rest = self.split_schema(parts)
        if len(rest) == 2 and schema == self.schema and rest[0] == self.package and self.package_scope is not None:
            symbol = self.package_scope.find(rest[1])
            if symbol is None:
                self.fail(f"package {rest[0].lower()} declares no {rest[1].lower()} before this place", i)
            return symbol
        if len(rest) < 2 or not any(o.type is ObjectType.PACKAGE for o in self.world.find(schema, rest[0])):
            return None
        found = self.world.only(schema, rest[0], self.at[i])
        if len(rest) != 2:
            self.fail(f"{'.'.join(parts).lower()} is not understood", i)
        names = package_scope(self.world, found, self.at[i]).names
        if rest[1] not in names:
            self.fail(f"the specification of package {rest[0].lower()} does not declare {rest[1].lower()}", i)
        return names[rest[1]]

    def arguments(self, routines: list[Routine], written: str, i: int) -> Routine:
        """The bracketed arguments of a call: they must fit every routine they can mean by number and names."""
        given: list[tuple[str | None, Type, bool, int]] = []       # (name, type, assignable, where)
        if self.accept("("):
            while self.word() != ")" or given:
                name = None
                if self.word(1) == "=>":
                    name = self.name("a parameter")
                    self.i += 1
                elif given and given[-1][0] is not None:
                    self.fail("a positional argument after a named one")
                start = self.i
                found = self.expression()
                end, self.i = self.i, start
                assignable = False
                if self.is_name() and not self.in_sql:
                    try:
                        self.target()
                        assignable = self.i == end
                    except NotUnderstood:
                        pass
                self.i = end
                given.append((name, found, assignable, start))
                if not self.accept(","):
                    break
            self.expect(")")
        fitting = [r for r in routines if self._takes(r, given)]
        if not fitting:
            self.fail(f"{written} does not take these arguments", i)
        for routine in fitting:
            by_name = {p.name: p for p in routine.params}
            for position, (name, found, assignable, start) in enumerate(given):
                param = by_name[name] if name is not None else routine.params[position]
                if param.mode != "IN" and not assignable:
                    self.fail(f"parameter {param.name.lower()} of {written} gives a value back, so it needs a variable "
                              "that can be assigned", start)
                self.fits(param.type, found, start)
                if param.type.kind == RECORD and found.kind == ANY:
                    self.fail("whether Oracle takes a bare NULL for a record is not certain", start)
        return fitting[0]

    @staticmethod
    def _takes(routine: Routine, given: list) -> bool:
        names = [p.name for p in routine.params]
        filled = names[:sum(1 for g in given if g[0] is None)]
        filled += [g[0] for g in given if g[0] is not None]
        return (len(given) <= len(names) and len(set(filled)) == len(given) and set(filled) <= set(names)
                and all(p.name in filled or p.optional for p in routine.params))

    # -- expressions: the type says whether it is a condition or a value

    def expression(self) -> Type:
        first, found = self.i, self.conjunction()
        while self.accept("OR"):
            self.fits(FLAG, found, first)
            i = self.i
            found = self.conjunction()
            self.fits(FLAG, found, i)
        return found

    def conjunction(self) -> Type:
        first, found = self.i, self.negation()
        while self.accept("AND"):
            self.fits(FLAG, found, first)
            i = self.i
            found = self.negation()
            self.fits(FLAG, found, i)
        return found

    def negation(self) -> Type:
        if self.accept("NOT"):
            i = self.i
            self.fits(FLAG, self.negation(), i)
            return FLAG
        return self.predicate()

    def predicate(self) -> Type:
        if self.word() == "EXISTS" and self.word(1) == "(":
            if not self.in_sql:
                self.fail("EXISTS is allowed only inside an SQL statement")
            self.i += 2
            self.subquery()
            self.expect(")")
            return FLAG
        first, left = self.i, self.additive()
        if self.word() in _COMPARE:
            self.i += 1
            if self.word() in ("ANY", "ALL", "SOME"):
                self.expected("a value")
            i = self.i
            right = self.additive()
            if left.kind == right.kind == ANY:
                self.not_null(left, first)
            if left.kind not in (VALUE, BOOL, ANY) or right.kind not in (VALUE, BOOL, ANY):
                self.fail(f"a {left.kind} cannot be compared", first)
            self.fits(left, right, i)
            if BOOL in (left.kind, right.kind) and self.up[i - 1] not in ("=", "<>", "!="):
                self.fail("boolean values have no order", first)
            if self.in_sql and BOOL in (left.kind, right.kind):
                self.fail("SQL has no boolean values", first)
            return FLAG
        if self.accept("IS"):
            self.accept("NOT")
            self.expect("NULL")
            if left.kind not in (VALUE, BOOL, ANY):
                self.fail(f"a {left.kind} cannot be tested for NULL", first)
            if self.in_sql and left.kind == BOOL:
                self.fail("a condition cannot be tested for NULL in SQL", first)
            if left.kind == ANY:
                self.not_null(left, first)
            return FLAG
        if self.word() in ("BETWEEN", "IN", "LIKE") or self.word() == "NOT" and self.word(1) in ("BETWEEN", "IN", "LIKE"):
            self.not_null(left, first)
            self.accept("NOT")
            if self.accept("BETWEEN"):
                self.plain()
                self.expect("AND")
                self.plain()
            elif self.accept("LIKE"):
                self.plain()
                if self.accept("ESCAPE"):
                    self.plain()
            else:
                self.expect("IN", "(")
                if self.word() == "SELECT":
                    self.subquery()
                else:
                    self.plain()
                    while self.accept(","):
                        self.plain()
                self.expect(")")
            return FLAG
        return left

    def subquery(self) -> None:
        """A query inside a condition or value: one column, and no groups."""
        i = self.i
        if not self.in_sql or self.queries[-1].clause in ("ON", "RETURNING"):
            self.fail("a query is not understood here")
        self.queries[-1].subqueries += 1
        if len(self.query("value")) != 1:
            self.fail("this query must have one column", i)

    def additive(self) -> Type:
        first, found = self.i, self.term()
        while self.word() in ("+", "-", "||"):
            check = (lambda given, at: self.fits(PLAIN, given, at)) if self.word() == "||" else self.not_null
            check(found, first)
            self.i += 1
            i = self.i
            check(self.term(), i)
            found = PLAIN
        return found

    def term(self) -> Type:
        first, found = self.i, self.factor()
        while self.word() in ("*", "/"):
            self.not_null(found, first)
            self.i += 1
            i = self.i
            self.not_null(self.factor(), i)
            found = PLAIN
        return found

    def factor(self) -> Type:
        if self.word() in ("+", "-"):
            sign = self.i
            self.i += 1
            if not _NUMBER.match(self.word()) and self.up[sign - 1:sign] and self.up[sign - 1] in ("+", "-", "*", "/", "||"):
                self.expected("a number after two operators")
            i = self.i
            self.not_null(self.primary(), i)
            return PLAIN
        return self.primary()

    def primary(self) -> Type:
        word = self.word()
        if _NUMBER.match(word) or word.startswith("'"):
            self.check_literal(word)
            self.i += 1
            return PLAIN
        if self.accept("NULL"):
            return ANY_TYPE
        if word in ("TRUE", "FALSE"):
            if self.in_sql:
                self.fail(f"{word} is not allowed inside an SQL statement")
            self.i += 1
            return FLAG
        if word in ("DATE", "TIMESTAMP", "INTERVAL"):
            return self.dated_literal(word)
        if self.accept("("):
            if self.word() == "SELECT":
                self.subquery()
                found = PLAIN
            else:
                found = self.expression()
            self.expect(")")
            return found
        if self.accept("CASE"):
            return self.case_expression()
        return self.named()

    def check_literal(self, word: str) -> None:
        if word.startswith("'"):
            if len(self.literal_text().encode()) - 2 > (4000 if self.in_sql else 32767):
                self.fail("this text is too long")
        elif not (value := decimal.Decimal(word)).is_zero() and not -130 <= value.adjusted() <= 125:
            self.fail(f"{word} is outside the range of NUMBER")

    def dated_literal(self, word: str) -> Type:
        self.i += 1
        if not self.word().startswith("'"):
            self.expected(f"a string after {word}")
        text = self.literal_text()[1:-1]
        try:
            if word == "DATE":
                datetime.date.fromisoformat(text if re.fullmatch(r"\d{4}-\d\d-\d\d", text) else "")
            elif word == "TIMESTAMP":
                datetime.datetime.fromisoformat(
                    text if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d{3}|\.\d{6})?", text) else "")
            elif not re.fullmatch(r"\d{1,2}", text):
                raise ValueError
        except ValueError:
            self.fail(f"PixelVyne does not understand this {word} literal")
        self.i += 1
        if word == "INTERVAL":
            if self.word() not in _UNITS:
                self.expected("YEAR, MONTH, DAY, HOUR, MINUTE or SECOND")
            self.i += 1
        return PLAIN

    def case_expression(self) -> Type:
        subject = self.case_subject()
        found: Type | None = None
        if self.word() != "WHEN":
            self.expected("WHEN")

        def result() -> None:
            nonlocal found
            i = self.i
            given = self.expression()
            if self.in_sql and given.kind == BOOL:
                self.fail("SQL has no boolean values", i)
            if found is None or found.kind == ANY:
                found = given
            else:
                self.fits(found, given, i)
        while self.accept("WHEN"):
            i = self.i
            self.fits(FLAG if subject is None else subject, self.expression(), i)
            self.expect("THEN")
            result()
        if self.accept("ELSE"):
            result()
        self.expect("END")
        if found is None or found.kind == ANY:
            self.fail("every result of this CASE is NULL", self.i - 1)
        if found.kind not in (VALUE, BOOL):
            self.fail(f"a CASE with a {found.kind} as its result is not understood", self.i - 1)
        return found

    def named(self) -> Type:
        """A function call, variable, column, sequence, cursor attribute or collection element."""
        word, first = self.word(), self.i
        if self.accept("SQL", "%"):
            if self.in_sql or self.word() not in ("ROWCOUNT", "FOUND", "NOTFOUND", "ISOPEN"):
                self.expected("a cursor attribute")
            self.i += 1
            return PLAIN if self.up[self.i - 1] == "ROWCOUNT" else FLAG
        hidden = self.scope.find(word) is not None or self.in_sql and self.is_column(word)
        if not hidden and self.word(1) != ".":
            found = self.builtin(word, first)
            if found is not None:
                return found
        if not self.is_name():
            self.expected("a value")
        if self.in_sql:
            found = self.column()
            if found:
                return PLAIN
        parts = self.dotted_value()
        written = ".".join(self.raw[first:self.i:2])
        if self.word() == ".":
            self.fail("a sequence is understood only as x := s.NEXTVAL;, as a value of INSERT, or in SELECT s.NEXTVAL "
                      "INTO x FROM dual;", first)
        symbol = self.scope.find(parts[0])
        used = 1
        if symbol is None and len(parts) > 1:
            schema, rest = self.split_schema(parts)
            taken = len(parts) - len(rest) + 2
            symbol = self.package_symbol(parts[:taken], first, needed=False)
            used = taken if symbol is not None else 1
        if symbol is None or symbol.kind == "routine":
            if used != len(parts) and symbol is not None:
                self.fail(f"{written} is not understood", first)
            routines = [r for r in self.routines(parts, written, first) if r.kind == "FUNCTION"]
            if not routines:
                self.fail(f"{written} is a procedure, not a function", first)
            routine = self.arguments(routines, written, first)
            if self.in_sql and (not all(r.public for r in routines) or routine.returns.kind not in (VALUE,)
                                or any(p.mode != "IN" or p.type.kind != VALUE for p in routine.params)):
                self.fail(f"{written} cannot be called from SQL: it is private, or has a parameter or result SQL does "
                          "not know", first)
            return self.selected(routine.returns, written, first)
        if self.view:
            self.fail(f"a view cannot use {written}", first)
        if symbol.kind == "type":
            return self.constructor(symbol, written, first)
        if symbol.kind == "cursor" or symbol.type.kind == CURSOR:
            if used == len(parts) and self.accept("%"):
                if self.word() not in ("ROWCOUNT", "FOUND", "NOTFOUND", "ISOPEN") or self.in_sql:
                    self.expected("a cursor attribute")
                self.i += 1
                return PLAIN if self.up[self.i - 1] == "ROWCOUNT" else FLAG
            if symbol.kind == "cursor" or used != len(parts):
                self.fail(f"the cursor {written} is not a value", first)
            return symbol.type
        if symbol.kind == "exception":
            self.fail(f"the exception {written} is not a value", first)
        found = symbol.type
        for k, part in enumerate(parts[used:], start=used):
            if found.kind == TABLE and k == len(parts) - 1:
                return self.collection_method(found, part, written, first)
            found = self.field(found, part, written, first)
        found = self.selected(found, written, first)
        if self.in_sql and found.kind != VALUE:
            self.fail(f"{written} is a {found.kind}, which SQL does not know", first)
        return found

    def sequence_value(self, *ends: str) -> bool:
        """Takes [schema.]sequence.NEXTVAL (or CURRVAL) when it stands alone before one of ``ends``."""
        k = 0
        while self.is_name(k) and self.word(k + 1) == ".":
            k += 2
        if not k or self.word(k) not in ("NEXTVAL", "CURRVAL") or self.word(k + 1) not in ends:
            return False
        schema, rest = self.split_schema([canonical(w) for w in self.raw[self.i:self.i + k:2]])
        found = self.world.only(schema, rest[0], self.at[self.i]) if len(rest) == 1 else None
        if found is None or self.scope.find(rest[0]) is not None or found.type is not ObjectType.SEQUENCE:
            self.fail(f"{self.word()} is not a sequence PixelVyne can find")
        from app.migration.package_ddl import check_sequence

        self.world.once(found.object_id, self.at[self.i], f"sequence {found.name}", lambda: check_sequence(self.world, found))
        self.i += k + 1
        return True

    def dotted_value(self) -> list[str]:
        """The parts of a name in an expression; the methods of a collection are no reserved words here."""
        parts = [self.name("a value")]
        while self.word() == "." and self.word(1) not in ("NEXTVAL", "CURRVAL", "*"):
            self.i += 1
            if self.word() in ("EXISTS", "PRIOR"):
                self.i += 1
                parts.append(self.up[self.i - 1])
            else:
                parts.append(self.name())
        return parts

    def selected(self, found: Type, written: str, first: int) -> Type:
        """Elements and fields after a value: (i), .field, (i).field ..."""
        while True:
            if self.word() == "(":
                if found.kind != TABLE:
                    self.fail(f"{written} is not a function or collection", first)
                self.i += 1
                self.plain()
                self.expect(")")
                found = found.element
            elif self.word() == "." and self.raw[self.i - 1] == ")":
                self.i += 1
                name = self.name()
                if found.kind == TABLE:
                    return self.collection_method(found, name, written, first)
                found = self.field(found, name, written, first)
            else:
                return found

    def collection_method(self, found: Type, name: str, written: str, first: int) -> Type:
        most = {"COUNT": 0, "FIRST": 0, "LAST": 0, "EXISTS": 1, "NEXT": 1, "PRIOR": 1}.get(name)
        if most is None or self.in_sql:
            self.fail(f"{written} is not understood", first)
        self.plain_arguments(written, most, most, first)
        return FLAG if name == "EXISTS" else PLAIN

    def constructor(self, symbol: Symbol, written: str, first: int) -> Type:
        found = symbol.type
        if found.kind != TABLE or found.keyed or self.in_sql or self.word() != "(":
            self.fail(f"the type {written} is not a value", first)
        self.i += 1
        while self.word() != ")":
            i = self.i
            self.fits(found.element, self.expression(), i)
            if not self.accept(","):
                break
        self.expect(")")
        return found

    def builtin(self, word: str, first: int) -> Type | None:
        """A built-in function; None when ``word`` is not one that PixelVyne knows."""
        if word in _NO_BRACKETS or word == "ROWNUM":
            if word == "ROWNUM":
                if not self.in_sql or self.queries[-1].clause not in ("SELECT", "WHERE") or not self.queries[-1].sources:
                    self.fail("ROWNUM is not allowed here")
                self.queries[-1].used.append(("", "ROWNUM"))
            self.i += 1
            if self.word() == "(":
                self.expected(f"no brackets after {word}")
            return PLAIN
        if word in _PLSQL_ONLY:
            if self.in_sql:
                self.fail(f"{word} is not allowed inside an SQL statement")
            self.i += 1
            if self.word() == "(" and word == "SQLERRM":
                self.plain_arguments(word, 1, 1, first)
            return PLAIN
        if self.word(1) != "(":
            return None
        if word in _AGGREGATES:
            return self.aggregate(word)
        if word == "CAST":
            self.i += 2
            self.plain()
            self.expect("AS")
            if self.word() not in ("NUMBER", "INTEGER", "VARCHAR2", "CHAR", "DATE", "TIMESTAMP"):
                self.expected("NUMBER, INTEGER, VARCHAR2, CHAR, DATE or TIMESTAMP")
            self.type()
            self.expect(")")
            return PLAIN
        if word == "EXTRACT":
            self.i += 2
            if self.word() not in _UNITS:
                self.expected("YEAR, MONTH, DAY, HOUR, MINUTE or SECOND")
            self.i += 1
            clock = self.word(-1) in ("HOUR", "MINUTE", "SECOND")
            self.expect("FROM")
            if clock and self.word() == "SYSDATE":
                self.fail("a DATE has no hour, minute or second for EXTRACT")
            self.certain()
            self.expect(")")
            return PLAIN
        if word in _SQL_ONLY and not self.in_sql:
            self.fail(f"{word} is allowed only inside an SQL statement")
        counts = _BUILTIN.get(word) or _SQL_ONLY.get(word)
        if counts is None:
            return None
        self.i += 1
        self.plain_arguments(word, *counts, first)
        return PLAIN

    def aggregate(self, word: str) -> Type:
        first = self.i
        if not self.in_sql:
            self.fail(f"{word} is allowed only inside an SQL statement")
        query = self.queries[-1]
        if query.clause not in ("SELECT", "HAVING", "ORDER") or query.in_aggregate:
            self.fail(f"{word} is not allowed in this part of a statement")
        self.i += 2
        query.aggregates += 1
        query.in_aggregate = True
        if not (word == "COUNT" and self.accept("*")):
            if self.word() in ("DISTINCT", "ALL", "UNIQUE"):
                self.i += 1
            self.plain()
        query.in_aggregate = False
        self.expect(")")
        if self.word() in ("OVER", "KEEP", "WITHIN", "FILTER"):
            self.fail(f"{word} ... {self.word()} is not a form PixelVyne reads", first)
        return PLAIN

    # -- SQL

    def table(self, parts: list[str], i: int) -> tuple[IRObject, tuple[str, ...], frozenset[str]]:
        """(object, columns, virtual columns) of an uploaded table or view."""
        schema, rest = (parts[0], parts[1:]) if len(parts) == 2 else (self.schema, parts)
        obj = self.world.only(schema, rest[0], self.at[i]) if len(rest) == 1 else None
        if obj is None or obj.type not in (ObjectType.TABLE, ObjectType.VIEW):
            self.fail(f"{'.'.join(parts).lower()} is not a table or view of the upload", i)
        what = f"{obj.type.value} {obj.name}"
        if obj.type is ObjectType.TABLE:
            from app.migration.package_ddl import read_table

            columns, virtual = self.world.once(obj.object_id, self.at[i], what, lambda: read_table(self.world, obj))
            return obj, columns, virtual
        return obj, self.world.once(obj.object_id, self.at[i], what, lambda: read_view(self.world, obj)), frozenset()

    def is_column(self, name: str) -> bool:
        return any(name in s.columns for q in self.queries for s in q.sources)

    def column(self) -> bool:
        """Takes a column at this place, [alias.]name or schema.table.name; False when there is none."""
        first = self.i
        parts = [canonical(self.raw[first])]
        while self.word(2 * len(parts) - 1) == "." and self.is_name(2 * len(parts)):
            parts.append(canonical(self.raw[first + 2 * len(parts)]))
        after = self.word(2 * len(parts) - 1)
        if after in ("(", ".", "%"):
            return False
        for level, query in reversed(list(enumerate(self.queries))):
            if len(parts) == 1:
                found = [s for s in query.sources if parts[0] in s.columns]
                if len(found) > 1:
                    self.fail(f"the column {parts[0].lower()} is in more than one table here")
            else:
                found = [s for s in query.sources if len(parts) == 2 and parts[0] in (s.alias, s.table)]
                if found and parts[-1] not in found[0].columns:
                    self.fail(f"{'.'.join(parts).lower()}: there is no such column")
            if found:
                if level < self.wall or level < len(self.queries) - 2:
                    self.fail(f"the column {'.'.join(parts).lower()} belongs to a query further out than Oracle surely looks")
                if not query.in_aggregate:
                    query.used.append((found[0].alias or found[0].table or "", parts[-1]))
                self.i += 2 * len(parts) - 1
                return True
        return False

    def query(self, use: str) -> list[str | None]:
        """A query; the names of its columns (None: an expression without one). ``use`` says where it stands and so
        which clauses it may have: "cursor" and "into" take ORDER BY or FOR UPDATE, "view" ORDER BY, the others
        ("rows": a FROM list or INSERT; "value": a condition or value) neither. WITH, UNION, HAVING and row limits are
        not read: a person looks at them."""
        columns, query = self.select(use == "into")
        if use in ("cursor", "view") or use == "rows" and self.queries:
            if None in columns or len(set(columns)) != len(columns):
                self.fail("every column of this query needs a name of its own")
        if self.word() == "ORDER" and use in ("cursor", "into", "view"):
            self.order_by(columns, query)
        elif self.word() == "FOR" and use in ("cursor", "into"):
            if query.distinct or query.groups[0] or len(query.sources) != 1 or not query.sources[0].real:
                self.fail("FOR UPDATE is understood only for a plain query of one table")
            self.expect("FOR", "UPDATE")
            self.accept("NOWAIT")
        return columns

    def name_list(self) -> list[str]:
        self.expect("(")
        found = [self.name()]
        while self.accept(","):
            found.append(self.name())
        if len(set(found)) != len(found):
            self.fail("a name is listed twice")
        self.expect(")")
        return found

    def select(self, into: bool) -> tuple[list[str | None], Query]:
        """SELECT ... FROM ... WHERE ... GROUP BY. The FROM list is read first: it says what names mean."""
        first = self.i
        self.expect("SELECT")
        distinct = self.word() in ("DISTINCT", "UNIQUE")
        if distinct or self.word() == "ALL":
            self.i += 1
        start, depth = self.i, 0
        while self.i < len(self.up) and (depth or self.word() != "FROM"):
            depth += (self.word() == "(") - (self.word() == ")")
            if depth < 0 or self.word() == ";":
                break
            self.i += 1
        if self.word() != "FROM" or depth:
            self.expected("FROM")
        query = Query()
        self.queries.append(query)
        self.i += 1
        query.clause = "FROM"
        self.from_list(query)
        query.used.clear()
        after = self.i
        self.i, query.clause = start, "SELECT"
        items: list[tuple[str | None, str, list, int]] = []        # (name, text, columns used, aggregates)
        while True:
            if self.word() == "*" and items or items and items[-1][1] == "**":
                self.fail("* cannot stand beside other columns")
            items += self.select_item(query)
            if not self.accept(","):
                break
        names = [item[0] for item in items]
        if into:
            self.queries.pop()                                      # targets are PL/SQL variables
            self.into(len(names), first)
            self.queries.append(query)
        if self.word() != "FROM":
            self.expected("FROM")
        self.i = after
        selected = query.subqueries                                 # those of the SELECT list
        if self.accept("WHERE"):
            query.clause = "WHERE"
            self.condition()
        if query.aggregates and selected:
            self.fail("a subquery beside an aggregate or GROUP BY is not understood", first)
        groups: list[tuple[str, str]] = []
        if self.accept("GROUP", "BY"):
            if selected or distinct:
                self.fail("GROUP BY with a subquery or DISTINCT is not understood")
            while True:
                mark = len(query.used)
                if not self.is_name() or not self.column() or len(query.used) == mark:
                    self.expected("a column of this query")
                groups.append(query.used[-1])
                if not self.accept(","):
                    break
        query.groups = (bool(groups) or query.aggregates > 0, groups)
        if distinct and query.groups[0]:
            self.fail("DISTINCT with an aggregate is not understood", first)
        for item in items:
            self.grouped(query, item[2], first)
        query.distinct = distinct
        self.queries.pop()
        return names, query

    def text(self, start: int) -> str:
        return " ".join(self.up[start:self.i])

    def grouped(self, query: Query, used: list, i: int) -> None:
        """In a query with GROUP BY or an aggregate, a column outside an aggregate must be in GROUP BY."""
        active, groups = query.groups
        missing = [c for c in used if c not in groups]
        if active and missing:
            self.fail(f"the column {missing[0][1].lower()} is neither in GROUP BY nor inside an aggregate", i)

    def select_item(self, query: Query) -> list[tuple]:
        i = self.i
        if self.accept("*"):
            if len({c for s in query.sources for c in s.columns}) != sum(len(s.columns) for s in query.sources):
                self.fail("SELECT * reads two columns of one name", i)
            query.used += (found := [(s.alias or s.table or "", c) for s in query.sources for c in s.columns])
            return [(c[1], "**", [c], 0) for c in found]
        if self.is_name() and self.word(1) == "." and self.word(2) == "*":
            head = canonical(self.raw[i])
            source = next((s for s in query.sources if head in (s.alias, s.table)), None)
            if source is None:
                self.fail(f"{head.lower()} is no table of this query")
            self.i += 3
            return [(c, "*", [(source.alias or source.table or "", c)], 0) for c in source.columns]
        mark, aggregates = len(query.used), query.aggregates
        self.plain()
        text, used = self.text(i), query.used[mark:]
        name = canonical(self.raw[self.i - 1]) if len(used) == 1 and re.fullmatch(
            r'(?:[\w$#"]+ \. )*[\w$#"]+', text) else None
        if self.accept("AS"):
            name = self.name("an alias")
        elif self.is_name():
            name = self.name()
        return [(name, text, used, query.aggregates - aggregates)]

    def from_list(self, query: Query) -> None:
        while True:
            before, query.sources = query.sources, []          # ON does not see what stands before a comma
            self.from_item(query)
            while self.word() in ("JOIN", "INNER", "LEFT"):
                if not self.accept("INNER") and self.accept("LEFT"):
                    self.accept("OUTER")
                self.expect("JOIN")
                self.from_item(query)
                self.expect("ON")
                query.clause = "ON"
                self.condition()
                query.clause = "FROM"
            names = [s.alias or s.table for s in before + query.sources if s.alias or s.table]
            if len(set(names)) != len(names):
                self.fail("two tables of this query have one name")
            query.sources = before + query.sources
            if not self.accept(","):
                break

    def from_item(self, query: Query) -> None:
        i = self.i
        if self.accept("("):
            around, wall = self.queries, self.wall
            self.queries = self.queries[:-1] or [Query()]                          # it does not see its neighbours,
            self.wall = len(self.queries)                                          # nor surely the queries around
            columns = self.query("rows")
            self.queries, self.wall = around, wall
            self.expect(")")
            table, named, real = None, tuple(columns), False
        elif self.accept("DUAL"):
            table, named, real = "DUAL", ("DUMMY",), False
        else:
            parts = self.dotted()
            obj, named, _ = self.table(parts, i)
            table, real = parts[-1], obj.type is ObjectType.TABLE
        alias = self.name() if self.is_name() else None
        name = alias or table
        if name is not None and name in {s.alias or s.table for s in query.sources}:
            self.fail(f"two tables of this query are called {name.lower()}", i)
        query.sources.append(Source(alias, None if alias else table, named, real))

    def order_by(self, columns: list[str | None], query: Query) -> None:
        """ORDER BY plain columns: selected ones by name, or others of a query without DISTINCT or groups."""
        self.expect("ORDER", "BY")
        self.queries.append(query)
        while True:
            name = canonical(self.word()) if self.is_name() else None
            if name in columns and self.word(1) != ".":
                if columns.count(name) > 1:
                    self.fail(f"{self.word()} names two columns of the query")
                self.i += 1
            elif query.distinct or query.groups[0] or name is None or not self.column():
                self.expected("a column of the query")
            if self.word() in ("ASC", "DESC"):
                self.i += 1
            if self.accept("NULLS"):
                if self.word() not in ("FIRST", "LAST"):
                    self.expected("FIRST or LAST")
                self.i += 1
            if not self.accept(","):
                break
        self.queries.pop()

    def select_into(self) -> None:
        self.i += 1
        if self.sequence_value("INTO"):                    # SELECT s.NEXTVAL INTO x FROM dual;
            self.into(1, self.i)
            return self.expect("FROM", "DUAL", ";")
        self.i -= 1
        self.query("into")
        return self.expect(";")

    def dml(self) -> None:
        word = self.word()
        self.i += 1
        if word == "INSERT":
            self.expect("INTO")
        elif word == "DELETE":
            self.accept("FROM")
        i = self.i
        parts = self.dotted()
        obj, columns, virtual = self.table(parts, i)
        if obj.type is not ObjectType.TABLE:
            self.fail(f"PixelVyne does not judge a change through the view {obj.name}", i)
        alias = self.name() if self.is_name() else None
        source = Source(alias, None if alias else parts[-1], columns)
        writable = [c for c in columns if c not in virtual]
        if word == "INSERT":
            self.insert(columns, writable, source)
        else:
            query = Query([source], clause="SET")
            self.queries.append(query)
            if word == "UPDATE":
                self.expect("SET")
                self.assignments(writable)
            query.clause = "WHERE"
            if self.accept("WHERE"):
                if self.accept("CURRENT", "OF"):
                    k = self.i
                    if self.cursor_symbol().kind != "cursor":
                        self.fail("CURRENT OF needs a declared cursor", k)
                    self.fail("whether this cursor locks its rows is not checked (WHERE CURRENT OF)", k)
                self.condition()
            self.queries.pop()
        if self.word() in ("RETURNING", "RETURN"):
            k = self.i
            self.i += 1
            self.queries.append(Query([source], clause="RETURNING"))
            count = 1
            self.plain()
            while self.accept(","):
                self.plain()
                count += 1
            self.queries.pop()
            self.into(count, k)
        self.expect(";")

    def column_name(self, columns: list[str], seen: list[str]) -> None:
        i = self.i
        name = self.name("a column")
        if name not in columns:
            self.fail(f"the table has no column {name.lower()} that can be written", i)
        if name in seen:
            self.fail(f"the column {name.lower()} is written twice", i)
        seen.append(name)

    def insert(self, columns: tuple[str, ...], writable: list[str], source: Source) -> None:
        seen: list[str] = []
        if self.word() == "(" and self.word(1) != "SELECT":
            self.i += 1
            self.column_name(writable, seen)
            while self.accept(","):
                self.column_name(writable, seen)
            self.expect(")")
        elif len(writable) != len(columns):
            self.fail("an INSERT without column names into a table with a virtual column")
        wanted, i = len(seen or columns), self.i
        if self.accept("VALUES"):
            if self.word() != "(":
                symbol = self.scope.find(self.name("a record or ("))
                if symbol is None or symbol.type.kind != RECORD or len(symbol.type.fields or ()) != wanted or seen:
                    self.fail("VALUES needs a list, or a record with a field for each column", i)
                return
            self.i += 1
            self.queries.append(Query(clause="VALUES"))
            count = 0
            while True:
                if not self.accept("DEFAULT") and not self.sequence_value(",", ")"):
                    self.plain()
                count += 1
                if not self.accept(","):
                    break
            self.queries.pop()
            self.expect(")")
        elif self.word() == "SELECT":
            count = len(self.query("rows"))
            if self.word() in ("RETURNING", "RETURN"):
                self.fail("RETURNING is not allowed after INSERT ... SELECT")
        else:
            self.expected("VALUES or SELECT")
        if count != wanted:
            self.fail(f"{count} values for {wanted} columns", i)

    def assignments(self, writable: list[str]) -> None:
        seen: list[str] = []
        source = self.queries[-1].sources[0]
        while True:
            if self.word(1) == "." and self.is_name() and canonical(self.raw[self.i]) in (source.alias, source.table):
                self.i += 2
            self.column_name(writable, seen)
            self.expect("=")
            if not self.accept("DEFAULT"):
                self.plain()
            if not self.accept(","):
                break


def _same_heading(a: Routine, b: Routine) -> bool:
    return a.kind == b.kind and [(p.name, p.mode) for p in a.params] == [(p.name, p.mode) for p in b.params]


# ---------------------------------------------------------------- whole objects


def _object_reader(world: World, obj: IRObject) -> Reader:
    tokens = _tokens_of(obj.source_code)
    schema = parse_object_id(obj.object_id).schema.upper()
    reader = Reader(world, schema, obj.source_code, mask_oracle(obj.source_code, keep_positions=True))
    if not tokens.up:
        reader.fail("it is empty")
    reader.expect("CREATE")
    if reader.accept("OR"):
        reader.expect("REPLACE")
    if reader.word() in ("EDITIONABLE", "NONEDITIONABLE"):
        reader.i += 1
    return reader


def _finished(reader: Reader) -> None:
    """Nothing after the object but the / that runs it."""
    reader.accept("/")
    if reader.word():
        reader.expected("the end of the statement")


def read_standalone(world: World, obj: IRObject, at: int) -> Routine:
    """The heading of a standalone function or procedure, once all of it is understood. While it is being read
    (it calls itself, or code that calls it) the heading alone counts."""
    key = f"heading of {obj.object_id}"

    def heading() -> tuple[Reader, str, Routine]:
        reader = _object_reader(world, obj)
        if reader.word(2) == "." and reader.word() in ("FUNCTION", "PROCEDURE"):     # its own schema's name
            del reader.up[reader.i + 1:reader.i + 3], reader.raw[reader.i + 1:reader.i + 3]
            del reader.at[reader.i + 1:reader.i + 3], reader.end[reader.i + 1:reader.i + 3]
        reader.scope = Scope(reader.scope)
        name, routine = reader.heading()
        if reader.accept("AUTHID") and not reader.accept("DEFINER"):
            reader.expect("CURRENT_USER")
        return reader, name, routine

    what = f"{obj.type.value} {obj.name}"
    reader, name, routine = world.once(key, at, what, heading)

    def body() -> bool:
        reader.itself = obj.object_id, routine
        reader.implementation(name, routine)
        _finished(reader)
        return True

    world.once(obj.object_id, at, what, body)
    return routine


def read_view(world: World, obj: IRObject) -> tuple[str, ...]:
    """The columns of a view whose query is understood."""
    reader = _object_reader(world, obj)
    reader.view = True
    reader.expect("VIEW")
    reader.dotted()
    names = reader.name_list() if reader.word() == "(" else None
    reader.expect("AS")
    columns = reader.query("view")
    if reader.accept("WITH"):
        reader.expect("READ", "ONLY")
    reader.accept(";")
    _finished(reader)
    if names is not None and len(names) != len(columns) or names is None and (
            None in columns or len(set(columns)) != len(columns)):
        reader.fail("its columns are not clear")
    return tuple(names or columns)


def package_scope(world: World, obj: IRObject, at: int) -> Scope:
    """What the specification of an uploaded package declares."""
    def read() -> Scope:
        text = world.package_specs.get(obj.object_id)
        if text is None:
            raise NotUnderstood(0, "the upload has no specification for it")
        return read_specification(world, obj, *text)
    return world.once(f"specification of {obj.object_id}", at, f"package {obj.name}", read)


def read_header(reader: Reader, body: bool) -> str:
    """CREATE ... PACKAGE [BODY] [schema.]name options IS|AS"""
    reader.expect("CREATE")
    if reader.accept("OR"):
        reader.expect("REPLACE")
    if reader.word() in ("EDITIONABLE", "NONEDITIONABLE"):
        reader.i += 1
    reader.expect("PACKAGE")
    if body:
        reader.expect("BODY")
    name = reader.dotted()[-1]
    seen: set[str] = set()
    while reader.word() not in ("IS", "AS"):
        option = reader.word()
        if option in seen or body and option != "SHARING":
            reader.expected("IS or AS")
        seen.add(option)
        reader.i += 1
        if option == "AUTHID":
            if not reader.accept("DEFINER"):
                reader.expect("CURRENT_USER")
        elif option == "SHARING":
            reader.expect("=")
            if not reader.accept("NONE"):
                reader.expect("METADATA")
        elif option == "DEFAULT":
            reader.expect("COLLATION", "USING_NLS_COMP")
        else:
            reader.i -= 1
            reader.expected("IS, AS or an option of CREATE PACKAGE")
    reader.i += 1
    return name


def read_specification(world: World, obj: IRObject, source: str, masked: str) -> Scope:
    schema = parse_object_id(obj.object_id).schema.upper()
    reader = Reader(world, schema, source, masked)
    name = read_header(reader, body=False)
    reader.package, reader.package_scope, reader.specification = name, reader.scope, True
    while reader.word() not in ("END", ""):
        package_item(reader, public=True)
    package_end(reader, name)
    return reader.scope


def package_item(reader: Reader, *, public: bool) -> None:
    """One declaration of a package, or the heading of a routine with its semicolon."""
    if reader.word() not in ("FUNCTION", "PROCEDURE"):
        return reader.declaration()
    i, outer = reader.i, reader.scope
    reader.scope = Scope(outer)
    name, routine = reader.heading(public=public)
    reader.scope = outer
    reader.routine_symbol(name, routine, i)
    return reader.expect(";")


def package_end(reader: Reader, name: str) -> None:
    reader.expect("END")
    if reader.word() != ";" and reader.name("a semicolon") != name:
        reader.fail("the package ends with another name", reader.i - 1)
    reader.expect(";")
    _finished(reader)


def read_body(world: World, obj: IRObject, source: str, masked: str, spec: Scope) -> Iterable[tuple[int, NotUnderstood]]:
    """Reads a package body; gives (where the item starts, why) for each item that is not understood."""
    schema = parse_object_id(obj.object_id).schema.upper()
    reader = Reader(world, schema, source, masked)
    try:
        name = read_header(reader, body=True)
    except NotUnderstood as exc:
        yield -1, exc
        return
    scope = Scope()
    for key, symbol in spec.names.items():                    # routines get the body's own list
        scope.names[key] = replace(symbol, routines=list(symbol.routines))
    reader.scope = reader.package_scope = scope
    reader.package = name
    while reader.word() not in ("BEGIN", "END", ""):
        start = reader.i
        try:
            if reader.word() in ("FUNCTION", "PROCEDURE"):
                _body_routine(reader)
            else:
                reader.declaration()
        except (NotUnderstood, RecursionError) as exc:
            yield reader.at[start], _cause(exc, reader.at[start])
            return                                            # what follows may only fail because of this
    try:
        if reader.word() == "BEGIN":
            reader.scope = Scope(scope)
            reader.block(name)
            _finished(reader)
        else:
            package_end(reader, name)
    except (NotUnderstood, RecursionError) as exc:
        yield -1, _cause(exc, reader.at[-1])


def _cause(exc: Exception, at: int) -> NotUnderstood:
    return exc if isinstance(exc, NotUnderstood) else NotUnderstood(at, _TOO_DEEP)


def _body_routine(reader: Reader) -> None:
    i, outer = reader.i, reader.scope
    reader.scope = Scope(outer)
    name, routine = reader.heading(public=False)
    inner, reader.scope = reader.scope, outer
    reader.routine_symbol(name, routine, i)
    if reader.accept(";"):
        return
    reader.scope = inner
    reader.implementation(name, routine)
    reader.scope = outer
