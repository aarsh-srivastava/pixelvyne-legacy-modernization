"""The constraints an upload gives its tables, and nothing left out without a word (D3 PR D: FK-1, FK-8, OC-01, OC-02).

SQLGlot reads the columns. The constraints are read here, from the statement's own text, because SQLGlot loses a
whole table over a state such as NOT NULL ENABLE or USING INDEX, and because half of them stand outside the CREATE TABLE:

* inside it, on a column or on their own, named or not: PRIMARY KEY, UNIQUE, FOREIGN KEY, CHECK, NOT NULL;
* ALTER TABLE ... ADD [CONSTRAINT k] ..., also several or in brackets, and MODIFY (id NOT NULL);
* CREATE UNIQUE INDEX, which refuses a second row like a constraint does; one that a DROP INDEX names later, or in
  another file, also after ALTER INDEX ... RENAME TO, is a problem, because what the upload ends with cannot be told.

An ALTER TABLE that gives a constraint and also does something that is not read is a problem too. SQL*Plus commands
between the statements (REM, PROMPT, SET, ...) are no SQL (``sql_text``).

DEFERRABLE and NOVALIDATE on a foreign key are read, because PostgreSQL has the same (D3 PR E). What cannot be read, or
has a state with no rule (DISABLE; DEFERRABLE on anything else), is a ``problem``: the table needs a
person (table_support). ALTER TABLE statements that say nothing about constraints are not judged here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

_ID = r'(?:"[^"]+"|[\w$#]+)'
_NAME = rf"(?P<name>{_ID}(?:\s*\.\s*{_ID})?)"
_AFTER = r'(?:\s+|(?="))'
_CREATE_TABLE = re.compile(rf"\bCREATE\s+(?:[A-Z]+\s+){{0,3}}?TABLE{_AFTER}(?:IF\s+NOT\s+EXISTS{_AFTER})?{_NAME}\s*(?=\()", re.I)
_ALTER_TABLE = re.compile(rf"\bALTER\s+TABLE{_AFTER}(?:IF\s+EXISTS{_AFTER})?{_NAME}", re.I)
_INDEX = rf"(?P<index>{_ID}(?:\s*\.\s*{_ID})?)"
_UNIQUE_INDEX = re.compile(rf"\bCREATE\s+UNIQUE\s+INDEX{_AFTER}(?:IF\s+NOT\s+EXISTS{_AFTER})?{_INDEX}\s*"
                           rf"\bON{_AFTER}{_NAME}\s*{_ID}?\s*(?=\()",
                           re.I)
_DROP_INDEX = re.compile(rf"\bDROP\s+INDEX{_AFTER}(?:IF\s+EXISTS{_AFTER})?{_INDEX}", re.I)
_RENAME_INDEX = re.compile(rf"\bALTER\s+INDEX{_AFTER}(?:IF\s+EXISTS{_AFTER})?{_INDEX}\s*\bRENAME\s+TO{_AFTER}(?P<new>{_ID})", re.I)
_END = re.compile(r";|^[ \t]*/[ \t]*$", re.M)
_TOKEN = re.compile(r"\"[^\"]*\"|'[^']*'|[\w$#]+|[^\s\w$#]")
#: An ALTER TABLE that names one of these changes a constraint.
_ABOUT_CONSTRAINTS = re.compile(r"\b(?:CONSTRAINTS?|PRIMARY|UNIQUE|FOREIGN|REFERENCES|CHECK|NULL)\b", re.I)
_STATES = frozenset("ENABLE DISABLE VALIDATE NOVALIDATE RELY NORELY NOT DEFERRABLE INITIALLY USING EXCEPTIONS".split())
#: What a further clause of the same ALTER TABLE can start with.
_CLAUSES = frozenset("ADD MODIFY DROP ENABLE DISABLE RENAME".split())
_STARTS = frozenset("CONSTRAINT PRIMARY UNIQUE FOREIGN CHECK REFERENCES".split())


@dataclass(frozen=True, slots=True)
class Token:
    start: int
    end: int
    word: str                              # upper case; "()" for a group in brackets
    inside: tuple["Token", ...] = ()


@dataclass(frozen=True, slots=True)
class Constraint:
    kind: str                              # "primary" | "unique" | "foreign" | "check" | "not_null" | "index"
    columns: tuple[str, ...] = ()          # as written; empty: the column it stands on is filled in by the reader
    target: tuple[str, ...] = ()           # foreign: the referenced name's parts, as written
    ref_columns: tuple[str, ...] = ()
    on_delete: str = "no_action"
    text: str = ""                         # check: the expression
    not_validated: bool = False
    deferrable: bool = False               # foreign only, as the next one
    initially_deferred: bool = False


@dataclass(slots=True)
class Item:
    """One column of a CREATE TABLE: its name as written and its declaration without the constraints."""

    name: str
    text: str


@dataclass(slots=True)
class Statement:
    """A CREATE TABLE, an ALTER TABLE or a CREATE UNIQUE INDEX, with the constraints it gives ``table``."""

    kind: str                              # "table" | "alter" | "index" | "drop" | "rename" (the last two of an index)
    table: tuple[str, ...]                 # the name's parts, as written
    start: int
    end: int
    items: list[Item] = field(default_factory=list)
    constraints: list[Constraint] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    head: str = ""                         # CREATE TABLE name
    tail: str = ""                         # what follows its closing bracket
    index: str = ""                        # the name of the index created, dropped or renamed, as Oracle stores it
    new: str = ""                          # the name ALTER INDEX ... RENAME TO gives it
    dropped: bool = False                  # a DROP INDEX names it
    enables: bool = False                  # an ALTER TABLE that says ENABLE CONSTRAINT k, which also validates k
    unread: list[str] = field(default_factory=list)      # the clauses of an ALTER TABLE that change no constraint

    @property
    def complete(self) -> bool:
        """Whether every clause was read."""
        return not (self.unread or self.problems)

    def drop(self) -> None:
        if not self.dropped:
            self.dropped = True
            self.problems.append(f"its unique index {self.index} is also dropped: PixelVyne cannot tell which of the two comes last")


#: The SQL*Plus commands that can stand between two statements. SET ROLE, CONSTRAINTS and TRANSACTION are SQL.
_COMMAND = re.compile(
    r"(?:(?P<line>REM(?:ARK)?|PRO(?:MPT)?|PAU(?:SE)?|HO(?:ST)?|STA(?:RT)?)|SHO(?:W)?|SPO(?:OL)?|WHENEVER|EXIT|QUIT|COL(?:UMN)?"
    r"|CL(?:EAR)?|TTI(?:TLE)?|BTI(?:TLE)?|BRE(?:AK)?|COMP(?:UTE)?|TIMI(?:NG)?|DESC(?:RIBE)?|DEF(?:INE)?|UNDEF(?:INE)?|ACC(?:EPT)?"
    r"|EXEC(?:UTE)?|CONN(?:ECT)?|DISC(?:ONNECT)?|VAR(?:IABLE)?|PRINT|RUN|GET|COPY|SAVE|STORE|ED(?:IT)?|SET(?!\s+(?:ROLE|CONSTRAINTS?|TRANSACTION)\b))(?![\w$#])"
    r"|(?P<sign>[@!])", re.I)
_TO_SEMICOLON = re.compile(r"""(?:"[^"\n]*"|'[^'\n]*'|[^;\n])*""")
_GAP = re.compile(r"(?:[\s\ufeff]+|--[^\n]*|/\*.*?\*/|;|/(?=[ \t]*(?:\n|\Z)))*", re.S)
_UNIT = re.compile(r"(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?(?:PACKAGE|FUNCTION|PROCEDURE|TRIGGER|TYPE|LIBRARY|JAVA)"
                   r"|DECLARE|BEGIN|<<)(?![\w$#])", re.I)
_SPACE = re.compile(r"\s*")
_SQL_STARTS = re.compile(r"\s*(?:CREATE|ALTER|DROP|COMMENT|GRANT|REVOKE|INSERT|UPDATE|DELETE|MERGE|SELECT|WITH|TRUNCATE|BEGIN|DECLARE"
                         r"|COMMIT|ROLLBACK)(?![\w$#])", re.I)
_LEXEME = re.compile(r"--[^\n]*|/\*.*?(?:\*/|\Z)|(?<![\w$#])[nN]?[qQ]'(?P<q>\S)|'[^']*(?:'|\Z)|\"[^\"]*(?:\"|\Z)"
                     r"|(?P<slash>^[ \t]*/[ \t]*$)|(?P<end>;)", re.S | re.M)


def _statement_end(source: str, at: int) -> int:
    """Where the statement at ``at`` ends: at its semicolon, or at a line with only a slash; a PL/SQL unit only there."""
    unit = _UNIT.match(source, at) is not None
    while token := _LEXEME.search(source, at):
        at = token.end()
        if token.group("q"):
            close = source.find({"[": "]", "{": "}", "(": ")", "<": ">"}.get(token.group("q"), token.group("q")) + "'", at)
            at = len(source) if close < 0 else close + 2
        elif token.group("slash") or token.group("end") and not unit:
            return at
    return len(source)


def sql_text(source: str) -> str:
    """``source`` with every SQL*Plus command between its statements blanked in place: PROMPT don't opens no string, and
    REM ALTER TABLE ... changes nothing. Inside a statement such a word is a name (a column rem)."""
    if "\n" not in source:                                  # a file with the line ends of old Macs
        source = source.replace("\r", "\n")
    source = source.replace("\r\n", " \n")
    out, at = list(source), 0
    while (at := _GAP.match(source, at).end()) < len(source):
        command = _COMMAND.match(source, at)
        if command is None:
            at = _statement_end(source, at)
            continue
        whole_line = command.group("line") or command.group("sign")
        while True:
            end = source.find("\n", at)
            end = len(source) if end < 0 else end
            stop = end if whole_line else _TO_SEMICOLON.match(source, at, end).end()
            out[at:stop] = " " * (stop - at)
            goes_on = stop == end and source[at:end].rstrip().endswith("-")
            at = stop
            if not goes_on or _SQL_STARTS.match(source, end) or _COMMAND.match(source, _SPACE.match(source, end).end()):
                break
            at = min(end + 1, len(source))
            if at == len(source):
                break
    return "".join(out)


def without_comments(source: str) -> str:
    """``source`` with every comment blanked in place, strings kept."""
    from app.migration.features import mask_oracle

    try:
        masked = mask_oracle(source, keep_positions=True)
    except ValueError:
        return source
    return "".join(" " if m == " " and not c.isspace() else c for c, m in zip(source, masked, strict=True))


def _flat(source: str) -> str:
    """Same length: strings and comments blanked, quoted names of name characters only."""
    from app.parsers.oracle_parser import _blank_strings

    masked = _blank_strings(source)
    if len(masked) != len(source):                      # unreadable (an open string): positions are lost
        masked = source
    return re.sub(r'"([^"]+)"', lambda m: '"' + re.sub(r"[^\w$#]", "_", m.group(1)) + '"', masked)


def _tokens(flat: str, start: int, end: int, *, group: bool = False) -> list[Token]:
    """The tokens of ``flat[start:end]``; with ``group``, only up to the end of the first group in brackets."""
    stack: list[tuple[int, list[Token]]] = [(start, [])]
    for match in _TOKEN.finditer(flat, start, end):
        text = match.group(0)
        if text == "(":
            stack.append((match.start(), []))
        elif text == ")":
            if len(stack) == 1:
                break
            opened, inside = stack.pop()
            stack[-1][1].append(Token(opened, match.end(), "()", tuple(inside)))
            if group and len(stack) == 1:
                break
        else:
            stack[-1][1].append(Token(match.start(), match.end(), text.upper()))
    while len(stack) > 1:                               # an open bracket: the rest belongs to it
        opened, inside = stack.pop()
        stack[-1][1].append(Token(opened, end, "()", tuple(inside)))
    return stack[0][1]


def _split(tokens: tuple[Token, ...] | list[Token]) -> list[list[Token]]:
    parts: list[list[Token]] = [[]]
    for token in tokens:
        if token.word == ",":
            parts.append([])
        else:
            parts[-1].append(token)
    return [p for p in parts if p]


def _is_name(token: Token) -> bool:
    return token.word != "()" and re.match(r'["\w$#]', token.word) is not None


class _Reader:
    def __init__(self, source: str):
        self.source, self.flat = source, _flat(source)

    def raw(self, tokens: list[Token] | tuple[Token, ...]) -> str:
        return self.source[tokens[0].start:tokens[-1].end] if tokens else ""

    def shown(self, tokens: list[Token] | tuple[Token, ...]) -> str:
        return " ".join(without_comments(self.raw(tokens)).split())[:120]

    def names(self, group: Token) -> tuple[str, ...] | None:
        """The columns in brackets as written; None when one is not a plain column."""
        parts = _split(group.inside)
        if not parts or any(len(p) != 1 or not _is_name(p[0]) for p in parts):
            return None
        return tuple(self.raw(p) for p in parts)

    # --- one constraint -----------------------------------------------------------------

    def constraint(self, tokens: list[Token], at: int) -> tuple[Constraint, int, list[str]] | None:
        """(the constraint that starts at ``at``, the index after it, its problems); None when none starts there
        or it is not read."""
        words = [t.word for t in tokens]
        first = at
        if words[at] == "CONSTRAINT":
            at += 2
        pair = words[at:at + 2]
        columns: tuple[str, ...] | None = ()
        if pair == ["PRIMARY", "KEY"] or words[at:at + 1] == ["UNIQUE"]:
            kind = "primary" if pair[0] == "PRIMARY" else "unique"
            at += 2 if kind == "primary" else 1
            if words[at:at + 1] == ["()"]:
                columns, at = self.names(tokens[at]), at + 1
            made = Constraint(kind, columns or ())
        elif pair == ["NOT", "NULL"]:
            made, at = Constraint("not_null"), at + 2
        elif pair == ["CHECK", "()"]:
            made, at = Constraint("check", text=without_comments(self.raw(tokens[at + 1:at + 2]))[1:-1].strip()), at + 2
        elif pair == ["FOREIGN", "KEY"] or words[at:at + 1] == ["REFERENCES"]:
            if pair[0] == "FOREIGN":
                if words[at + 2:at + 4] != ["()", "REFERENCES"]:
                    return None
                columns, at = self.names(tokens[at + 2]), at + 3
            at += 1
            if at >= len(tokens) or not _is_name(tokens[at]):
                return None
            target, at = [self.raw(tokens[at:at + 1])], at + 1
            if words[at:at + 1] == ["."] and at + 1 < len(tokens):
                target, at = [*target, self.raw(tokens[at + 1:at + 2])], at + 2
            ref_columns: tuple[str, ...] | None = ()
            if words[at:at + 1] == ["()"]:
                ref_columns, at = self.names(tokens[at]), at + 1
            on_delete = "no_action"
            if words[at:at + 3] == ["ON", "DELETE", "CASCADE"]:
                on_delete, at = "cascade", at + 3
            elif words[at:at + 4] == ["ON", "DELETE", "SET", "NULL"]:
                on_delete, at = "set_null", at + 4
            if ref_columns is None:
                columns = None
            made = Constraint("foreign", columns or (), tuple(target), ref_columns or (), on_delete)
        else:
            return None
        at, problems, state = self._state(tokens, at, made.kind)
        if columns is None:
            problems = ["names something other than columns", *problems]
        text = self.shown(tokens[first:at])
        return replace(made, **state), at, [f"its constraint {text} {why}" for why in problems]

    def _state(self, tokens: list[Token], at: int, kind: str) -> tuple[int, list[str], dict[str, bool]]:
        """Reads the states after a constraint: (the index after them, what has no rule, Constraint's fields for them).
        PostgreSQL has a DEFERRABLE key as Oracle does, but no such CHECK or NOT NULL, and a deferrable primary or unique
        key there cannot be referenced or used by ON CONFLICT."""
        words = [t.word for t in tokens]
        problems, not_validated, deferrable, deferred = [], False, False, False
        said: set[tuple[str, str]] = set()                    # (what a state is about, what it says)
        while at < len(tokens):
            word, following = words[at], words[at + 1] if at + 1 < len(words) else ""
            if word in ("VALIDATE", "NOVALIDATE"):
                said.add(("validate", word))
            elif word == "DEFERRABLE" or (word, following) == ("NOT", "DEFERRABLE"):
                said.add(("deferrable", word))
            elif word == "INITIALLY":
                said.add(("initially", following))
            if word in ("ENABLE", "VALIDATE", "RELY", "NORELY"):
                at += 1
            elif word == "NOT" and following == "DEFERRABLE":
                at += 2
            elif word == "INITIALLY" and following in ("IMMEDIATE", "DEFERRED"):
                deferred, at = following == "DEFERRED", at + 2
            elif word == "DEFERRABLE":
                deferrable, at = True, at + 1
            elif word == "DISABLE":
                problems.append("is DISABLE (not enforced at all), which has no rule yet, because PostgreSQL would enforce it")
                at += 1
            elif word == "NOVALIDATE":
                not_validated = True
                at += 1
            elif word == "USING" and following == "INDEX":        # how Oracle stores it: no difference in what is allowed
                at += 2
                while at < len(tokens) and words[at] not in _STATES | _STARTS | {"ADD", "MODIFY", "DROP", "NULL"}:
                    at += 1
            else:
                break
        if len({about for about, _ in said}) < len(said):
            problems.append("has states that contradict each other")
        if deferrable and kind != "foreign":
            problems.append("is DEFERRABLE, which has a rule for foreign keys only")
        elif deferred and not deferrable:
            problems.append("is INITIALLY DEFERRED without DEFERRABLE, so PixelVyne cannot tell when Oracle checks it")
        return at, problems, {"not_validated": not_validated, "deferrable": deferrable, "initially_deferred": deferred}

    # --- the statements -----------------------------------------------------------------

    def column(self, tokens: list[Token], statement: Statement) -> str:
        """Adds a column's own constraints to ``statement`` and returns its declaration without them."""
        name, kept, at = (self.raw(tokens[:1]),), [], 1
        while at < len(tokens):
            found = (self.constraint(tokens, at) if tokens[at].word in _STARTS or tokens[at].word == "NOT" else None)
            if found is None:
                kept.append(tokens[at])
                at += 1
                continue
            made, at, problems = found
            statement.constraints.append(replace(made, columns=name))
            statement.problems += problems
        text, last = name[0], tokens[0].end
        for token in kept:
            text += " " * (token.start > last or token.start != last) + without_comments(self.source[token.start:token.end])
            last = token.end
        return text

    def item(self, tokens: list[Token], statement: Statement) -> bool:
        """Reads a constraint that stands on its own; False when ``tokens`` is a column."""
        if tokens[0].word not in _STARTS:
            return False
        found = self.constraint(tokens, 0)
        if found is not None and found[0].kind != "check" and not (found[0].columns or found[2]):
            found = None                    # a column called CONSTRAINT or PRIMARY, which Oracle allows
        if found is None or found[1] < len(tokens):
            statement.problems.append(f"its constraint {self.shown(tokens)} is in a form PixelVyne does not read")
        if found is not None:
            statement.constraints.append(found[0])
            statement.problems += found[2]
        return True

    def table(self, match: re.Match) -> Statement:
        group = _tokens(self.flat, match.end(), len(self.flat), group=True)[0]
        end = _END.search(self.flat, group.end)
        end = end.start() if end else len(self.flat)
        made = Statement("table", self.parts(match), match.start(), end,
                         head=without_comments(self.source[match.start():match.end()]),
                         tail=without_comments(self.source[group.end:end]))
        for tokens in _split(group.inside):
            if [t.word for t in tokens[:2]] == ["SUPPLEMENTAL", "LOG"]:      # what Oracle writes to its redo log
                continue
            if not self.item(tokens, made):
                made.items.append(Item(self.raw(tokens[:1]), self.column(tokens, made)))
        return made

    def parts(self, match: re.Match) -> tuple[str, ...]:
        """The table's name as written: from the source, since ``flat`` changes odd quoted names."""
        return tuple(self.source[m.start():m.end()] for m in re.compile(_ID).finditer(self.flat, *match.span("name")))

    def index(self, match: re.Match) -> Statement:
        group = _tokens(self.flat, match.end(), len(self.flat), group=True)[0]
        made = Statement("index", self.parts(match), match.start(), group.end, index=self.index_name(match))
        columns = []
        for part in _split(group.inside):
            if not _is_name(part[0]) or [t.word for t in part[1:]] not in ([], ["ASC"], ["DESC"]):
                made.problems.append(f"its unique index on {self.shown([group])} is not on plain columns, which has no rule yet")
                return made
            columns.append(self.raw(part[:1]))
        made.constraints.append(Constraint("index", tuple(columns)))
        return made

    def index_name(self, match: re.Match, group: str = "index") -> str:
        from app.parsers.oracle_parser import oracle_canonical

        return oracle_canonical([self.source[m.start():m.end()] for m in re.compile(_ID).finditer(self.flat, *match.span(group))][-1])

    def dropped_index(self, match: re.Match) -> Statement:
        return Statement("drop", (), match.start(), match.end(), index=self.index_name(match))

    def renamed_index(self, match: re.Match) -> Statement:
        return Statement("rename", (), match.start(), match.end(), index=self.index_name(match), new=self.index_name(match, "new"))

    def alter(self, match: re.Match) -> Statement:
        end = _END.search(self.flat, match.end())
        made = Statement("alter", self.parts(match), match.start(), end.start() if end else len(self.flat))
        tokens = _tokens(self.flat, match.end(), made.end)
        at = 0
        while at < len(tokens):
            word = tokens[at].word
            following = tokens[at + 1] if at + 1 < len(tokens) else None
            if word == "ADD" and following is not None and following.word == "()":
                for part in _split(following.inside):
                    if not self.item(part, made):
                        self._new_column(part, made)
                at += 2
            elif word == "ADD" and following is not None and following.word in _STARTS:
                found = self.constraint(tokens, at + 1)
                if found is None:
                    self._unread(tokens[at:], made)
                    break
                made.constraints.append(found[0])
                made.problems += found[2]
                at = found[1]
                if at < len(tokens) and tokens[at].word not in _CLAUSES:
                    made.problems.append(f"ALTER TABLE ... {self.shown(tokens[at:])} is in a form PixelVyne does not read")
                    break
            elif word == "ADD":
                self._new_column(tokens[at + 1:], made)
                break
            elif word == "MODIFY" and following is not None:
                parts = _split(following.inside) if following.word == "()" else [tokens[at + 1:]]
                if not all(self._not_null(part, made) for part in parts):
                    self._unread(tokens[at:], made)
                if following.word != "()":
                    break
                at += 2
            elif (after := self._changes_nothing(tokens, at)) is not None:
                made.enables |= tokens[after - 2].word == "CONSTRAINT"
                at = after
            else:
                self._unread(tokens[at:], made)
                break
        if made.constraints or made.problems:            # what else it does would be lost without a word
            made.problems += [f"ALTER TABLE ... {text} is in a form PixelVyne does not read" for text in made.unread]
        return made

    @staticmethod
    def _changes_nothing(tokens: list[Token], at: int) -> int | None:
        """The index after ENABLE CONSTRAINT k (what is declared enforced stays so; for a NOVALIDATE key see
        ``Statement.enables``) or RENAME CONSTRAINT a TO b."""
        words = [t.word for t in tokens]
        if words[at:at + 2] == ["RENAME", "CONSTRAINT"] and words[at + 3:at + 4] == ["TO"] and at + 5 <= len(words):
            return at + 5
        if words[at] != "ENABLE":
            return None
        at += 2 if words[at + 1:at + 2] == ["VALIDATE"] else 1
        if words[at:at + 1] == ["CONSTRAINT"] or words[at:at + 2] in (["PRIMARY", "KEY"], ["UNIQUE", "()"]):
            return at + 2 if at + 2 <= len(words) else None
        return None

    def _new_column(self, tokens: list[Token], made: Statement) -> None:
        """A column added later: its constraints are read, but the column itself is not (yet)."""
        before = len(made.constraints)
        if tokens:
            self.column(tokens, made)
        if tokens and len(made.constraints) > before:
            self._unread(tokens, made)
        else:
            made.unread.append(f"ADD {self.shown(tokens)}")

    def _not_null(self, tokens: list[Token], made: Statement) -> bool:
        if len(tokens) < 3 or not _is_name(tokens[0]):
            return False
        found = self.constraint(tokens, 1)
        if found is None or found[0].kind != "not_null" or found[1] < len(tokens):
            return False
        made.constraints.append(Constraint("not_null", (self.raw(tokens[:1]),), not_validated=found[0].not_validated))
        made.problems += found[2]
        return True

    def _unread(self, tokens: list[Token], made: Statement) -> None:
        if _ABOUT_CONSTRAINTS.search(self.flat[tokens[0].start:tokens[-1].end]):
            made.problems.append(f"ALTER TABLE ... {self.shown(tokens)} changes its constraints in a way PixelVyne does not read")
        else:
            made.unread.append(self.shown(tokens))


def statements(source: str) -> list[Statement]:
    """Every CREATE TABLE with a column list, ALTER TABLE, CREATE UNIQUE INDEX, DROP INDEX and ALTER INDEX ... RENAME of
    ``source``, in order."""
    reader = _Reader(sql_text(source))
    found = [(m.start(), read, m) for pattern, read in ((_CREATE_TABLE, reader.table), (_ALTER_TABLE, reader.alter),
                                                       (_UNIQUE_INDEX, reader.index), (_DROP_INDEX, reader.dropped_index),
                                                       (_RENAME_INDEX, reader.renamed_index))
             for m in pattern.finditer(reader.flat)]
    made = [read(match) for _, read, match in sorted(found, key=lambda f: f[0])]
    dropped: set[str] = set()
    for statement in reversed(made):                      # DROP INDEX i before CREATE UNIQUE INDEX i only makes room for it
        if statement.kind == "drop":
            dropped.add(statement.index)
        elif statement.kind == "rename" and statement.new in dropped:
            dropped.add(statement.index)
        elif statement.kind == "index" and statement.index in dropped:
            statement.drop()
    return made


def upload_statements(sources: Iterable[str]) -> list[list[Statement]]:
    """``statements`` of each source of one upload. The order of its files is not known, so a DROP INDEX counts for
    every other file's index."""
    files = [statements(source) for source in sources]
    places: dict[str, set[int]] = {}
    for number, made in enumerate(files):
        for statement in made:
            if statement.kind == "drop":
                places.setdefault(statement.index, set()).add(number)
    renames = [(number, s) for number, made in enumerate(files) for s in made if s.kind == "rename"]
    more = bool(renames)
    while more:                                           # a chain of names, in any order of the files
        more = False
        for number, rename in renames:
            known, found = places.get(rename.index, set()), places.get(rename.new, set())
            if found and not (found | {number}) <= known:
                places[rename.index], more = known | found | {number}, True
    for number, made in enumerate(files):
        for statement in made:
            if statement.kind == "index" and places.get(statement.index, set()) - {number}:
                statement.drop()
    return files


def definitions(sources: Iterable[str]) -> list[list[tuple[Statement, str]]]:
    """For each source, (statement, its text without comments) for each ALTER TABLE and CREATE UNIQUE INDEX that says
    something about its table's constraints; ENABLE CONSTRAINT only where the upload has a NOVALIDATE one.
    ``Statement.complete`` tells whether every clause of it was read."""
    sources = list(sources)
    if not any(re.search(r"\b(?:ALTER\s|UNIQUE\s)", without_comments(sql_text(s)), re.I) for s in sources):
        return [[] for _ in sources]
    found, files = [], upload_statements(sources)
    unvalidated = any(c.not_validated for made in files for s in made for c in s.constraints)
    for source, made in zip(sources, files, strict=True):
        text = without_comments(sql_text(source))
        found.append([(s, text[s.start:s.end].strip().rstrip(";") + ";" + (f'\nDROP INDEX "{s.index}";' if s.dropped else ""))
                      for s in made if s.kind in ("alter", "index") and (s.constraints or s.problems or s.enables and unvalidated)])
    return found


def tables_meant(statement: Statement, tables: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """Which of ``tables`` ((schema, name) as Oracle stores them) an ALTER TABLE or CREATE UNIQUE INDEX is about. A
    name without a schema is the upload schema's table; when that has none, any other schema's may be meant."""
    from app.parsers.oracle_parser import oracle_canonical
    from app.schema.schema_map import upload_schema

    name = tuple(oracle_canonical(part) for part in statement.table)
    tables = list(tables)
    own = name if len(name) == 2 else (oracle_canonical(upload_schema()), *name)
    if own in tables or len(name) == 2:
        return [own] if own in tables else []
    return [t for t in tables if t[1] == name[0]]
