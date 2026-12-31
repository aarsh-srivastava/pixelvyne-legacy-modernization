"""Which quoted names no object id can hold ("My Table") a piece of code takes from outside itself.

Every such name counts as an outside object, wherever it stands, unless the code proves that it is not one:
a column in a place where only a column can stand, a column or table alias, a label, a parameter, or a variable,
type, cursor or local routine declared in the same code and visible there. A proof that is missing only stops an
object too many. So the code below lists the proofs; anything it does not know is an outside name.

An alias or a column holds only inside the SQL statement that has it, from its first keyword to its own end, and there
only where Oracle sees it: in its own SELECT, UPDATE, DELETE or MERGE and in the queries inside that, not in a sibling
in the FROM clause, in a WITH query, in another part of a UNION, or in the PL/SQL around it. A declaration does not see
its own name: ``"My T" "My T"%ROWTYPE`` takes "My T" from outside. An ON sees only the tables of its own join that stand before it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from app.contracts import normalize_identifier

_TOKEN = re.compile(r"\"[^\"]*\"|'[^']*'|[^\W\d][\w$#]*|\d[\w.]*|:=|=>|<<|>>|\.\.|\S")
_CLAUSES = frozenset("WHERE GROUP HAVING CONNECT START VALUES MODEL FETCH OFFSET WINDOW RETURNING RETURN LOG FOR "
                     "QUALIFY".split())
#: Words that a quoted name can follow without being an alias: they need an operand.
_STARTS_SQL = frozenset("SELECT WITH INSERT UPDATE DELETE MERGE".split())
#: What can stand before an operand that is a column.
_BEFORE_COLUMN = frozenset("( , = < > + - * / | ! AND OR NOT BETWEEN IN LIKE CHECK SELECT DISTINCT UNIQUE WHERE ON BY "
                           "HAVING WHEN THEN ELSE CASE PRIOR MODIFY COLUMN".split())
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
class _Join:
    """The tables joined so far in one item of a FROM list: all that an ON there can use."""

    tables: set[str] = field(default_factory=set)
    columns: set[str] = field(default_factory=set)


@dataclass
class _Scope:
    """One SELECT, UPDATE, ... : its tables' names and aliases, seen from the queries inside it too."""

    parent: _Scope | None = None
    tables: set[str] = field(default_factory=set)
    columns: set[str] = field(default_factory=set)     # of its tables that are in the upload
    join: _Join = field(default_factory=_Join)
    in_on: bool = False                                # now, inside an ON of its own

    def add(self, name: str, columns: Iterable[str] = ()) -> None:
        for known in (self, self.join):
            known.tables.add(name)
            known.columns.update(columns)

    def sees(self, name: str, as_column: bool, end: _Scope | None = None) -> bool:
        """Once the statement is read. ``end``: only the scopes inside that one."""
        scope: _Scope | None = self
        while scope is not None and scope is not end:
            if name in (scope.columns if as_column else scope.tables):
                return True
            scope = scope.parent
        return False

    def on_sees(self, name: str, as_column: bool) -> bool:
        """Whether an ON sees the table or column at this point: of its own join, or of a query around it."""
        known = self.join if self.in_on else self
        return name in (known.columns if as_column else known.tables) or (
            self.parent is not None and self.parent.on_sees(name, as_column))

    def joining(self) -> _Scope | None:
        """The innermost scope whose ON is being read."""
        return self if self.in_on or self.parent is None else self.parent.joining()


@dataclass
class _Frame:
    """What is known inside one open bracket."""

    scope: _Scope = field(default_factory=_Scope)
    kind: str = ""                             # what its items are: params, columns, fields, names
    clause: str = ""
    expect: bool = False                       # a table comes next
    after_table: bool = False                  # an alias can come next
    verb: str = ""                             # INSERT, MERGE, ...
    sql: bool = False                          # it is inside its SQL statement
    query: bool = False                        # it has a SELECT
    in_on: bool = False                        # inside the ON of a join, which sees only its tables so far
    around: _Join | None = None                # the join that this bracket is a part of
    titles: set[str] = field(default_factory=set)      # its column aliases
    item: str = ""                             # the first name of the item being read
    default: bool = False                      # in the DEFAULT of a column, where Oracle allows no column
    in_default: bool = False                   # inside a bracket of one


@dataclass
class _Block:
    names: set[str] = field(default_factory=set)
    declaring: bool = True


def quoted_unsupported(text: str) -> set[str]:
    """Every such name in ``text``, whatever it is."""
    return {name[1:-1] for name in re.findall(r"\"[^\"]+\"", text) if not is_supported(name)}


Columns = Mapping[str, set[str]]


def outside_names(code: str, kind: str, columns: Columns | None = None) -> set[str]:
    """The unsupported quoted names in ``code`` that are not proven to be its own. ``code``: comments and strings
    masked, and the CREATE with the object's name blanked. ``kind``: an ObjectType value, or "" for a statement that
    is no object. ``columns``: the uploaded tables an unqualified name can mean here, with their columns."""
    if not quoted_unsupported(code):
        return set()
    tokens, found, given = _TOKEN.findall(code), set(), set()
    if kind == "":
        tokens, kind, given = _statement(tokens, columns or {})
    elif kind == "trigger":                    # its header has names of others only
        body = next((i for i, t in enumerate(tokens) if t.upper() in ("DECLARE", "BEGIN", "COMPOUND")), len(tokens))
        found, tokens = quoted_unsupported(" ".join(tokens[:body])), tokens[body:]
    reader = _Reader(tokens, kind, columns or {}, given)
    reader.read()
    if len(reader.blocks) != 1:                # the blocks were not understood, so neither was what is visible
        return quoted_unsupported(code)
    return found | reader.found


def table_columns(code: str) -> set[str]:
    """The columns of a CREATE TABLE (``code`` as in outside_names), as Oracle stores them."""
    reader = _Reader(_TOKEN.findall(code), "table", {}, set())
    reader.read()
    return set() if reader.query else reader.columns


def _statement(tokens: list[str], columns: Columns) -> tuple[list[str], str, set[str]]:
    """For a statement that is no object: the tokens to read, the kind, and the columns an unqualified name can be.
    An index's own name and the users of a GRANT or REVOKE stand in a fixed place and name no object."""
    words = [t.upper() for t in tokens]
    if words[:1] == ["CREATE"] and "INDEX" in words[1:3]:
        i = words.index("INDEX") + 2
        if words[i:i + 1] == ["ON"] and words[i + 2:i + 3] == ["("]:
            return tokens[i + 1:], "index", columns.get(_canonical(tokens[i + 1]), set())
    elif words[:2] == ["ALTER", "TABLE"] and len(words) > 3 and words[3] != ".":
        return tokens[2:], "alter", columns.get(_canonical(tokens[2]), set())
    elif words[:1] in (["GRANT"], ["REVOKE"]):
        to = "TO" if words[0] == "GRANT" else "FROM"
        if words.count(to) == 1:
            i = words.index(to)
            users = [t for t in tokens[i + 1:] if t not in (",", ";")]
            if len(users) == len([t for t in tokens[i + 1:] if t == ","]) + 1:
                return tokens[:i], "", set()
    return tokens, "", set()


def _canonical(token: str) -> str:
    return token[1:-1] if token[0] == '"' else token.upper()


class _Reader:
    def __init__(self, tokens: list[str], kind: str, uploaded: Columns, given: set[str]):
        self.tokens, self.kind, self.uploaded, self.given = tokens, kind, uploaded, given
        self.with_names: set[str] = set()      # of WITH queries: such a name is no table
        self.found: set[str] = set()
        self.blocks = [_Block()]
        self.frames = [_Frame()]
        self.header: set[str] | None = set() if kind in ("function", "procedure") else None      # its parameters
        self.statement: set[str] = set()       # names that hold up to the next semicolon
        self.loop: set[str] = set()            # the index of a FOR whose LOOP comes next
        self.start = True                      # at the start of a declaration or statement
        self.later: list[tuple[set[str], str, _Scope, bool, _Scope | None]] = []      # (names, name, where, as a column, up to)
        self.columns: set[str] = set()         # of a CREATE TABLE
        self.query = False                     # a SELECT was read
        self.checked: list[tuple[set[str], str]] = []
        self.declared: dict[int, list[tuple[set[str], str]]] = {}      # by the token from which it is seen

    def declare(self, names: set[str], name: str, i: int, *ends: str) -> None:
        """``name`` counts as the code's own only from the first of the words ``ends`` after ``i`` that is in no bracket.
        Without one it never does."""
        depth = len(self.frames) - 1
        for j in range(i + 1, len(self.tokens)):
            word = self.word(j)
            depth += (word == "(") - (word == ")")
            if depth == 0 and word in ends and self.word(j - 1) != ".":
                self.declared.setdefault(j, []).append((names, name))
                return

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
            for names, name in self.declared.pop(i, ()):
                names.add(name)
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
        for names, name, scope, as_column, end in self.later:
            if not scope.sees(name, as_column, end):
                self.found |= names
        self.later, self.frames, self.statement, self.loop, self.start = [], [_Frame()], set(), set(), True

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
            closed = self.frames.pop()
            if closed.around is not None:
                closed.around.tables |= closed.scope.join.tables
                closed.around.columns |= closed.scope.join.columns
                closed.scope.join = closed.around
                closed.scope.in_on = False
        elif word == ",":
            frame.item, frame.default = "", False
            if frame.clause in ("from", "on"):
                frame.clause, frame.expect, frame.after_table = "from", True, False
                frame.scope.join, frame.scope.in_on = _Join(), False
        elif word == ">>":
            starts = True
        self.start = starts

    def open(self, i: int, frame: _Frame) -> None:
        # A query in FROM sees no sibling, and one in WITH nothing of the query that follows.
        apart = frame.clause in ("from", "with")
        inner = _Frame(_Scope(frame.scope.parent if apart else frame.scope))
        inner.in_on = frame.in_on or frame.clause == "on"
        inner.in_default = frame.default or frame.in_default
        before = self.word(i - 1)
        if frame.expect:                       # a query, or a join in brackets, in the place of a table
            frame.expect, frame.after_table = False, True
            if not self.query_at(i):
                inner.scope, inner.sql, inner.clause, inner.expect = frame.scope, True, "from", True
                inner.around, frame.scope.join = frame.scope.join, _Join()
        elif self.header is not None and len(self.frames) == 1:
            inner.kind = "params"
        elif self.word(i - 2) == "CURSOR" and self.is_name(i - 1) and self.declaring():
            inner.kind = "cursor params"
        elif before == "RECORD" and self.declaring():
            inner.kind = "fields"
        elif i == 0 and self.kind == "table":
            inner.kind = "columns"
        elif self.names_only(i, frame, before):
            inner.kind = "names"
        frame.after_table = frame.after_table and before == ")"
        if self.word(i - 1) != ")" and frame.clause == "from":         # TABLE(...), t PARTITION (...): an alias can follow
            frame.after_table = True
        self.frames.append(inner)

    def query_at(self, i: int) -> bool:
        while self.word(i) == "(":
            i += 1
        return self.word(i) in ("SELECT", "WITH")

    def names_only(self, i: int, frame: _Frame, before: str) -> bool:
        """Whether the bracket at ``i`` is a list of columns: nothing but names and commas, in the one place where a
        view, an INSERT, a SET or a foreign key has such a list, and followed by what must follow it there."""
        j = i + 1
        while self.is_name(j) and self.word(j + 1) == ",":
            j += 2
        if not (self.is_name(j) and self.word(j + 1) == ")"):
            return False
        after, j = self.word(j + 2), j + 2
        if self.kind == "view" and i == 0:
            return after == "AS"
        if before == "SET" and frame.sql:
            return after == "=" and frame.verb in ("UPDATE", "MERGE")
        if frame.sql and (before == "INSERT" or (frame.verb == "INSERT" and frame.after_table)):
            return after in ("VALUES", "SELECT", "WITH") or self.query_at(j)
        return self.kind in ("table", "alter") and self.after_references(i - 1)

    def declaring(self) -> bool:
        return self.blocks[-1].declaring and self.kind in _PLSQL and len(self.frames) == 1 and not self.frames[0].sql

    def after_references(self, i: int) -> bool:
        while self.is_name(i) and self.word(i - 1) == ".":
            i -= 2
        return self.is_name(i) and self.word(i - 1) == "REFERENCES"

    # --- keywords

    def keyword(self, i: int, word: str) -> int:
        before, starts = self.word(i - 1), False
        if word in _STARTS_SQL and not self.frames[-1].sql:
            self.frames[-1] = _Frame(_Scope(self.frames[-1].scope.parent if len(self.frames) == 1 else self.frames[-1].scope),
                                     sql=True, item=self.frames[-1].item or word, in_on=self.frames[-1].in_on)
        frame = self.frames[-1]
        frame.item, frame.after_table, before_clause = frame.item or word, False, frame.clause
        if word == "SELECT":
            if frame.verb == "INSERT":         # the query sees nothing of the INSERT
                frame.scope = _Scope(frame.scope.parent)
            frame.clause, frame.expect, frame.query, self.query = "select", False, True, True
        elif word == "WITH":
            frame.clause, frame.expect = "with", False
        elif word == "LOCK":
            frame.clause = "lock"
        elif word in ("CONSTRAINT", "REFERENCES"):
            frame.default = False
        elif word in ("UNION", "INTERSECT", "MINUS", "EXCEPT"):
            frame.scope, frame.clause = _Scope(frame.scope.parent), ""
        elif word == "FROM":
            if frame.query or frame.verb == "DELETE":
                self.table_next(frame)
        elif word == "JOIN":
            if frame.sql:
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
            starts = True
            if self.blocks[-1].declaring:
                self.blocks[-1].declaring = False
            else:
                self.blocks.append(_Block(declaring=False))
        elif word in ("THEN", "ELSE"):
            starts = not frame.sql
        elif word == "LOOP":
            starts = True
            self.blocks.append(_Block(self.loop, declaring=False))
            self.loop = set()
        elif word == "CASE":
            self.blocks.append(_Block(declaring=False))
        elif word == "END":
            i = self.end(i)
        elif word in ("PROCEDURE", "FUNCTION"):
            if self.blocks[-1].declaring:
                self.header = set()
        if frame.clause != before_clause:
            frame.scope.in_on = frame.clause == "on"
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
            if self.frames[-1].clause == "select":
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
        if frame.clause == "with" and self.word(j) in ("AS", "("):
            self.with_names.add(names[0])
        if frame.expect:                                              # a table: never the code's own
            frame.expect, frame.after_table = False, True
            if frame.verb != "INSERT" or frame.query:                 # an INSERT's table is seen nowhere else
                known = len(names) == 1 and names[0] not in self.with_names and self.word(j) not in ("@", "(")
                frame.scope.add(names[-1], self.uploaded.get(names[0], ()) if known else ())
            self.found |= unsupported
            return j
        if len(names) == 1 and self.own(i, names[0], frame, start, first_of_item):
            return j
        frame.after_table = False
        if self.kind in ("table", "alter") and self.word(i) in ("DEFAULT", "CHECK"):
            frame.default = self.word(i) == "DEFAULT"
        if frame.default or frame.in_default:
            self.found |= unsupported
            return j
        if not unsupported or self.visible(i, j, names, frame):
            return j
        after = self.word(j)
        alone = after not in ("(", "@") and names[-1] not in ("NEXTVAL", "CURRVAL") and frame.clause != "lock"
        in_sql, on = any(f.sql for f in self.frames), frame.in_on or frame.clause == "on"
        if len(names) == 1 and self.kind == "table" and not self.query and alone and self.word(i - 1) in _BEFORE_OPERAND:
            self.checked.append((unsupported, names[0]))
        elif alone and in_sql and (len(names) == 2 or len(names) == 1 and self.word(i - 1) in _BEFORE_COLUMN):
            as_column = len(names) == 1                        # else alias.column, when the alias turns up
            if not (on and frame.scope.on_sees(names[0], as_column)):      # a query inside the ON can still name its table
                self.later.append((unsupported, names[0], frame.scope, as_column, frame.scope.joining() if on else None))
        else:
            self.found |= unsupported
        return j

    def visible(self, i: int, j: int, names: list[str], frame: _Frame) -> bool:
        """Whether a use of a name means something the code declared, or can only be a column or a parameter."""
        before, after = self.word(i - 1), self.word(j)
        if frame.clause == "lock" or before in ("@", "REFERENCES", "TABLE") or after == "@" or names[-1] in ("NEXTVAL", "CURRVAL"):
            return False
        if before == ":":
            return self.kind == "trigger" and names[0] in ("NEW", "OLD") and len(names) == 2
        if len(names) == 2 and after == "%" and self.word(j + 1) == "TYPE" and names[1] in self.uploaded.get(names[0], ()):
            return True
        if self.kind in ("alter", "index"):
            return (len(names) == 1 and names[0] in self.given and not self.query and after != "("
                    and before in _BEFORE_COLUMN)
        if names[0] in self.statement or any(names[0] in block.names for block in self.blocks):
            return True
        if before == "COLUMN" and self.word(i - 3) == "COMMENT":
            return len(names) > 1 and all(is_supported(f'"{n}"') for n in names[:-1])
        return len(names) == 1 and ((after == "=>" and before in ("(", ",")) or (
            frame.sql and frame.clause == "order" and before in ("BY", ",") and after != "(" and names[0] in frame.titles))

    def own(self, i: int, name: str, frame: _Frame, start: bool, first_of_item: bool) -> bool:
        """Whether the name at ``i`` is declared here, or stands where only a column, an alias or a label can."""
        before, after = self.word(i - 1), self.word(i + 1)
        declaring = self.declaring()
        if before in ("PROCEDURE", "FUNCTION") and self.header is not None and declaring:
            self.declare(self.blocks[-1].names, name, i, "IS", "AS", ";")
            return True
        if declaring and before in ("CURSOR", "TYPE", "SUBTYPE") and self.word(i - 2) in ("", ";", "IS", "AS", "DECLARE"):
            self.declare(self.blocks[-1].names, name, i, ";")
            return True
        if declaring and start and self.is_name(i + 1) and self.header is None:
            self.declare(self.blocks[-1].names, name, i, ";")
            return True
        if before in ("FOR", "FORALL") and after == "IN" and self.at_statement(i - 1):
            if before == "FOR":
                self.loop.add(name)
            else:
                self.declare(self.statement, name, i, "INSERT", "UPDATE", "DELETE", "MERGE", "EXECUTE")
            return True
        if first_of_item and frame.kind in ("params", "cursor params", "columns", "fields"):
            if frame.kind == "params":
                self.header.add(name)
            elif frame.kind == "cursor params":
                self.declare(self.statement, name, i, "IS", "AS")
            elif frame.kind == "columns":
                self.columns.add(name)
            return True
        if frame.kind == "names" and before in ("(", ",") and after in (",", ")"):
            return True
        if before == "<<" and after == ">>":
            return True
        if before in ("EXIT", "CONTINUE", "GOTO") and self.kind in _PLSQL and not frame.sql:
            return True
        if before == "CONSTRAINT" and self.kind in ("table", "alter"):
            return True
        if frame.sql and frame.clause == "set" and frame.verb in ("UPDATE", "MERGE") and before in ("SET", ",") and after == "=":
            return True
        if frame.sql and frame.after_table and after not in ("(", "@") and (self.is_name(i - 1) or before == ")"):
            if frame.verb != "INSERT" or frame.query:
                frame.scope.add(name)
            return True
        if frame.sql and frame.clause == "select" and after in _AFTER_ALIAS and before not in _OPERATORS and (
                before == "AS" or before == ")" or before[:1] == "'" or before[:1].isdigit() or self.is_name(i - 1)):
            frame.titles.add(name)
            return True
        return False

    def at_statement(self, i: int) -> bool:
        """Whether a statement of PL/SQL starts at ``i``."""
        return self.kind in _PLSQL and len(self.frames) == 1 and not self.frames[0].sql and self.word(i - 1) in (
            ";", "BEGIN", "THEN", "ELSE", "LOOP", ">>")
