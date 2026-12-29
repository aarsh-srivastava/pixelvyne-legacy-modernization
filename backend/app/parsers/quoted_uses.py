"""Which quoted names no object id can hold ("My Table") a piece of code takes from outside itself.

Every such name counts as an outside object, wherever it stands, unless the code proves that it is not one:
a column in a place where only a column can stand, a column or table alias, a label, a parameter, or a variable,
type, cursor or local routine declared in the same code and visible there. A proof that is missing only stops an
object too many. So the code below lists the proofs; anything it does not know is an outside name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.contracts import normalize_identifier

_TOKEN = re.compile(r"\"[^\"]*\"|'[^']*'|[^\W\d][\w$#]*|\d[\w.]*|:=|=>|<<|>>|\.\.|\S")
_CLAUSES = frozenset("WHERE GROUP HAVING CONNECT START VALUES MODEL FETCH OFFSET WINDOW RETURNING RETURN LOG FOR "
                     "QUALIFY".split())
#: Words that a quoted name can follow without being an alias: they need an operand.
_OPERATORS = frozenset(
    "SELECT DISTINCT UNIQUE ALL NOT AND OR LIKE LIKEC LIKE2 LIKE4 IN BETWEEN IS THEN ELSE WHEN CASE PRIOR ESCAPE OF BY NEW "
    "CONNECT_BY_ROOT COLLATE ZONE OVER MEMBER SUBMULTISET MULTISET EXCEPT INTERVAL DATE TIMESTAMP ANY SOME EXISTS MOD REM SET "
    "EMPTY WITHIN KEEP TO FROM INTO USING ON AT CURSOR ROW TYPE CURRENT".split())
_PLSQL = frozenset(("function", "procedure", "trigger", "package"))
_AFTER_ALIAS = frozenset((",", ")", ";", "", "FROM", "INTO", "BULK", "UNION", "INTERSECT", "MINUS", "EXCEPT"))
_BEFORE_OPERAND = frozenset(("(", ",", "=", "<", ">", "+", "-", "*", "/", "|", "!", "AND", "OR", "NOT", "BETWEEN", "IN",
                             "LIKE", "CHECK"))
_NOT_A_CHAIN = _CLAUSES | _OPERATORS | frozenset(
    "AS JOIN UPDATE DELETE INSERT MERGE ORDER MINUS UNION INTERSECT BEGIN DECLARE END LOOP IF ELSIF FORALL PROCEDURE "
    "FUNCTION SUBTYPE CONSTRAINT REFERENCES RECORD LEFT RIGHT FULL INNER OUTER CROSS NATURAL BULK COLLECT WITH LOCK "
    "EXIT CONTINUE GOTO CONSTANT PRAGMA FIRST".split())


def is_supported(written: str) -> bool:
    try:
        normalize_identifier(written)
    except ValueError:
        return False
    return True


@dataclass
class _Scope:
    """One SELECT, UPDATE, ... : its tables' names and aliases, seen from the queries inside it too."""

    parent: _Scope | None = None
    tables: set[str] = field(default_factory=set)

    def sees(self, name: str) -> bool:
        return name in self.tables or (self.parent is not None and self.parent.sees(name))


@dataclass
class _Frame:
    """What is known inside one open bracket."""

    scope: _Scope = field(default_factory=_Scope)
    kind: str = ""                             # what its items are: params, columns, fields, names
    clause: str = ""
    expect: bool = False                       # a table comes next
    after_table: bool = False                  # an alias can come next
    verb: str = ""                             # INSERT, MERGE, ...
    query: bool = False                        # it has a SELECT
    titles: set[str] = field(default_factory=set)      # its column aliases
    item: str = ""                             # the first name of the item being read


@dataclass
class _Block:
    names: set[str] = field(default_factory=set)
    declaring: bool = True


def quoted_unsupported(text: str) -> set[str]:
    """Every such name in ``text``, whatever it is."""
    return {name[1:-1] for name in re.findall(r"\"[^\"]+\"", text) if not is_supported(name)}


def outside_names(code: str, kind: str) -> set[str]:
    """The unsupported quoted names in ``code`` that are not proven to be its own. ``code``: comments and strings
    masked, and the CREATE with the object's name blanked. ``kind``: an ObjectType value, or "" for a statement that
    is no object."""
    if not quoted_unsupported(code):
        return set()
    reader = _Reader(code, kind)
    reader.read()
    if len(reader.blocks) != 1:                # the blocks were not understood, so neither was what is visible
        return quoted_unsupported(code)
    return reader.found


class _Reader:
    def __init__(self, code: str, kind: str):
        self.tokens = _TOKEN.findall(code)
        self.kind = kind
        self.found: set[str] = set()
        self.blocks = [_Block()]
        self.frames = [_Frame()]
        self.header: set[str] | None = set() if kind in ("function", "procedure") else None      # its parameters
        self.statement: set[str] = set()       # names that hold up to the next semicolon
        self.loop: set[str] = set()            # the index of a FOR whose LOOP comes next
        self.start = True                      # at the start of a declaration or statement
        self.later: list[tuple[set[str], str, _Scope]] = []
        self.columns: set[str] = set()         # of a CREATE TABLE
        self.query = False                     # a SELECT was read
        self.checked: list[tuple[set[str], str]] = []

    def word(self, i: int) -> str:
        """The token at ``i``, a word in upper case; a quoted name as '"'."""
        if not 0 <= i < len(self.tokens):
            return ""
        token = self.tokens[i]
        return '"' if token[0] == '"' else token.upper()

    def is_name(self, i: int) -> bool:
        word = self.word(i)
        return word == '"' or word[:1].isalpha() or word[:1] == "_"

    def read(self) -> None:
        i = 0
        while i < len(self.tokens):
            word = self.word(i)
            if self.is_name(i) and (word not in _NOT_A_CHAIN or self.word(i + 1) == "."):
                i = self.chain(i)
                continue
            if self.is_name(i):
                i = self.keyword(i, word)
                continue
            self.symbol(i, word)
            i += 1
        self.end_statement()
        for names, name in self.checked:
            if name not in self.columns:
                self.found |= names

    def end_statement(self) -> None:
        for names, head, scope in self.later:
            if not scope.sees(head):
                self.found |= names
        self.later, self.frames, self.statement, self.start = [], [_Frame()], set(), True

    # --- brackets, commas and semicolons

    def symbol(self, i: int, word: str) -> None:
        frame = self.frames[-1]
        starts = False
        if word == ";":
            self.end_statement()
            self.header = None
            return
        if word == "(":
            self.open(i, frame)
        elif word == ")" and len(self.frames) > 1:
            self.frames.pop()
        elif word == ",":
            frame.item = ""
            if frame.clause in ("from", "on"):
                frame.clause, frame.expect, frame.after_table = "from", True, False
        elif word == ">>":
            starts = True
        self.start = starts

    def open(self, i: int, frame: _Frame) -> None:
        inner = _Frame(_Scope(frame.scope.parent if frame.expect else frame.scope))      # a query in FROM sees no sibling
        before = self.word(i - 1)
        if frame.expect:                       # a query, or a join in brackets, in the place of a table
            frame.expect, frame.after_table = False, True
            j = i
            while self.word(j) == "(":
                j += 1
            if self.word(j) not in ("SELECT", "WITH"):
                inner.scope, inner.clause, inner.expect = frame.scope, "from", True
        elif self.header is not None and len(self.frames) == 1:
            inner.kind = "params"
        elif self.word(i - 2) == "CURSOR" and self.is_name(i - 1):
            inner.kind = "cursor params"
        elif before == "RECORD":
            inner.kind = "fields"
        elif i == 0 and self.kind == "table":
            inner.kind = "columns"
        elif (i == 0 and self.kind == "view") or before == "SET" or before == "INSERT" or (
                frame.verb == "INSERT" and frame.after_table) or self.after_references(i - 1):
            inner.kind, frame.after_table = "names", False
        self.frames.append(inner)

    def after_references(self, i: int) -> bool:
        while self.is_name(i) and self.word(i - 1) == ".":
            i -= 2
        return self.is_name(i) and self.word(i - 1) == "REFERENCES"

    # --- keywords

    def keyword(self, i: int, word: str) -> int:
        frame, before, starts = self.frames[-1], self.word(i - 1), False
        frame.item, frame.after_table = frame.item or word, False
        if word == "SELECT":
            frame.clause, frame.expect, frame.query, self.query = "select", False, True, True
        elif word == "LOCK":
            frame.clause = "lock"
        elif word in ("UNION", "INTERSECT", "MINUS", "EXCEPT"):
            frame.scope, frame.clause = _Scope(frame.scope.parent), ""
        elif word == "FROM":
            if frame.query or frame.verb == "DELETE":
                self.table_next(frame)
        elif word == "JOIN":
            self.table_next(frame)
        elif word in ("UPDATE", "DELETE", "INSERT", "MERGE"):
            frame.verb = word
            if word in ("UPDATE", "DELETE") and before != "FOR":
                self.table_next(frame)
        elif word == "INTO":
            if frame.verb in ("INSERT", "MERGE") and frame.clause != "returning":
                self.table_next(frame)
            else:
                frame.clause = "into"
        elif word == "USING" and frame.verb == "MERGE":
            self.table_next(frame)
        elif word == "ON":
            frame.clause, frame.expect = "on", False
        elif word == "SET":
            frame.clause, frame.expect = "set", False
        elif word == "ORDER":
            frame.clause, frame.expect = "order", False
        elif word in ("WHEN", "OR", "OF"):         # inside an expression, or after an event of a trigger
            frame.expect = False
        elif word in _CLAUSES:
            frame.clause = "returning" if word in ("RETURNING", "RETURN") else "other"
            frame.expect = False
        elif word in ("IS", "AS"):
            if self.header is not None and len(self.frames) == 1:
                self.blocks.append(_Block(self.header))
                self.header, starts = None, True
            elif self.start or before in ("DEFINER", "CURRENT_USER"):          # of the package
                starts = True
        elif word == "DECLARE":
            self.blocks.append(_Block())
            starts = True
        elif word == "BEGIN":
            if self.blocks[-1].declaring:
                self.blocks[-1].declaring = False
            else:
                self.blocks.append(_Block(declaring=False))
        elif word == "LOOP":
            self.blocks.append(_Block(self.loop, declaring=False))
            self.loop = set()
        elif word == "CASE":
            self.blocks.append(_Block(declaring=False))
        elif word == "END":
            i = self.end(i)
        elif word in ("PROCEDURE", "FUNCTION"):
            if self.blocks[-1].declaring:
                self.header = set()
        self.start = starts
        return i + 1

    def table_next(self, frame: _Frame) -> None:
        frame.clause, frame.expect, frame.after_table = "from", True, False

    def end(self, i: int) -> int:
        """END, and the word that belongs to it: IF, LOOP, CASE, a label, the routine's name or a column alias."""
        if self.word(i + 1) == "IF":
            return i + 1
        if len(self.blocks) > 1:
            self.blocks.pop()
        else:
            self.blocks[0].declaring = True
        if self.word(i + 1) in ("LOOP", "CASE"):
            i += 1
        if self.word(i + 1) == '"' and self.word(i + 2) in _AFTER_ALIAS:
            self.frames[-1].titles.add(self.tokens[i + 1][1:-1])
            return i + 1
        return i

    # --- names

    def chain(self, i: int) -> int:
        """A name with its dots, at ``i``. Returns where it ends."""
        parts, j = [self.tokens[i]], i + 1
        while self.word(j) == "." and self.is_name(j + 1):
            parts.append(self.tokens[j + 1])
            j += 2
        names = [p[1:-1] if p[0] == '"' else p.upper() for p in parts]
        unsupported = {p[1:-1] for p in parts if p[0] == '"' and not is_supported(p)}
        frame, start, self.start = self.frames[-1], self.start, False
        first_of_item, frame.item = not frame.item, frame.item or names[0]
        if frame.expect:                                              # a table: never the code's own
            frame.expect, frame.after_table = False, True
            frame.scope.tables.add(names[-1])
            self.found |= unsupported
            return j
        if len(names) == 1 and self.own(i, names[0], frame, start, first_of_item):
            return j
        frame.after_table = False
        if not unsupported or self.visible(i, j, names, frame):
            return j
        if len(names) == 1 and self.kind == "table" and not self.query and self.word(j) != "(" and self.word(i - 1) in _BEFORE_OPERAND:
            self.checked.append((unsupported, names[0]))
        elif len(names) == 2 and self.word(j) not in ("(", "@") and names[-1] not in ("NEXTVAL", "CURRVAL"):
            self.later.append((unsupported, names[0], frame.scope))    # alias.column, when the alias turns up
        else:
            self.found |= unsupported
        return j

    def visible(self, i: int, j: int, names: list[str], frame: _Frame) -> bool:
        """Whether a use of a name means something the code declared, or can only be a column or a parameter."""
        before, after = self.word(i - 1), self.word(j)
        if frame.clause == "lock" or before in ("@", "REFERENCES", "TABLE") or after == "@" or names[-1] in ("NEXTVAL", "CURRVAL"):
            return False
        if before == ":":
            return names[0] in ("NEW", "OLD", "PARENT") and len(names) == 2
        if names[0] in self.statement or any(names[0] in block.names for block in self.blocks):
            return True
        if before == "COLUMN" and self.word(i - 3) == "COMMENT":
            return len(names) > 1 and all(is_supported(f'"{n}"') for n in names[:-1])
        return len(names) == 1 and (after == "=>" or (
            frame.clause == "order" and before in ("BY", ",") and after != "(" and names[0] in frame.titles))

    def own(self, i: int, name: str, frame: _Frame, start: bool, first_of_item: bool) -> bool:
        """Whether the name at ``i`` is declared here, or stands where only a column, an alias or a label can."""
        before, after = self.word(i - 1), self.word(i + 1)
        declaring = self.blocks[-1].declaring and self.kind in _PLSQL and len(self.frames) == 1
        if before in ("PROCEDURE", "FUNCTION") and self.header is not None:
            if len(self.frames) == 1:
                self.blocks[-1].names.add(name)
                return True
        if declaring and before in ("CURSOR", "TYPE", "SUBTYPE") and self.word(i - 2) in ("", ";", "IS", "AS", "DECLARE"):
            self.blocks[-1].names.add(name)
            return True
        if declaring and start and self.is_name(i + 1) and self.header is None:
            self.blocks[-1].names.add(name)
            return True
        if before in ("FOR", "FORALL") and after == "IN":
            (self.loop if before == "FOR" else self.statement).add(name)
            return True
        if first_of_item and frame.kind in ("params", "cursor params", "columns", "fields"):
            if frame.kind == "params":
                self.header.add(name)
            elif frame.kind == "cursor params":
                self.statement.add(name)
            elif frame.kind == "columns":
                self.columns.add(name)
            return True
        if frame.kind == "names" and before in ("(", ",") and after in (",", ")"):
            return True
        if before == "<<" and after == ">>":
            return True
        if before in ("EXIT", "CONTINUE", "GOTO", "CONSTRAINT"):
            return True
        if frame.clause == "set" and before in ("SET", ",") and after == "=":
            return True
        if frame.after_table and after != "(" and (self.is_name(i - 1) or before == ")"):
            frame.scope.tables.add(name)
            return True
        if frame.clause == "select" and after in _AFTER_ALIAS and before not in _OPERATORS and (
                before == "AS" or before == ")" or before[:1] == "'" or before[:1].isdigit() or self.is_name(i - 1)):
            frame.titles.add(name)
            return True
        return False
