
"""First-pass Oracle SQL/PLSQL object discovery and IR extraction.

This is a lightweight MVP parser. It identifies database objects and extracts
basic metadata using regular expressions. It is not a complete PL/SQL compiler.
"""

from __future__ import annotations

import functools
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Iterable

from app.config import settings
from app.contracts import (
    IRObject,
    MigrationInputError,
    ObjectType,
    Param,
    ParamMode,
    check_unique_object_ids,
    make_object_id,
    make_unresolved_id,
    normalize_identifier,
    parse_object_id,
    TriggerInfo,
)
from app.parsers.statements import SourceStatement, changes_no_object, described, needs_slash, scan
from app.migration.features import mask_oracle
from app.parsers import unsupported_names
from app.parsers.unsupported_names import has_stand_in, object_name
from app.parsers.trigger_state import trigger_history, with_state
from app.upload_schema import upload_schema

DEFAULT_SCHEMA = upload_schema(settings)

# ---------------------------------------------------------------------------
# 1. Object recognition
# ---------------------------------------------------------------------------

CREATE_PATTERN = re.compile(
    r"""
    \bCREATE\s+
    (?:OR\s+REPLACE\s+)?
    (?P<force>(?:NO\s*)?FORCE\s+(?=(?:(?:EDITIONABLE|NONEDITIONABLE)\s+)?VIEW\b))?
    (?:(?:EDITIONABLE|NONEDITIONABLE)\s+)?
    (?P<kind>
        PACKAGE\s+BODY |
        PACKAGE |
        FUNCTION |
        PROCEDURE |
        TRIGGER |
        VIEW |
        TABLE |
        SEQUENCE
    )
    (?:\s+|(?="))                               # TABLE"T": a quoted name needs no space before it
    (?P<guard>IF\s+NOT\s+EXISTS(?:\s+|(?=")))?
    (?:(?P<schema>"[^"]+"|[\w$#]+)\s*\.\s*)?   # CREATE legacy.x: the schema, if written (v11)
    (?P<name>"[^"]+"|[\w$#]+)
    """,
    re.IGNORECASE | re.VERBOSE,
)


def _plain_head(statement: str, match: re.Match) -> str:
    """The statement with its CREATE head written the usual way, so that every later reader finds the name:
    a space before it, and IF NOT EXISTS and a view's FORCE (which change nothing here) blanked. No line moves."""
    start = match.start("schema") if match.group("schema") else match.start("name")
    head = statement[:start]
    for word in ("force", "guard"):
        if written := match.group(word):
            head = head[:match.start(word)] + re.sub(r"[^\n]", " ", written) + head[match.end(word):]
    return head + ("" if head[-1].isspace() else " ") + statement[start:]


PLSQL_TYPES = {"PACKAGE BODY", "PACKAGE", "FUNCTION", "PROCEDURE", "TRIGGER"}

TYPE_MAP = {
    "TABLE": ObjectType.TABLE,
    "VIEW": ObjectType.VIEW,
    "SEQUENCE": ObjectType.SEQUENCE,
    "FUNCTION": ObjectType.FUNCTION,
    "PROCEDURE": ObjectType.PROCEDURE,
    "TRIGGER": ObjectType.TRIGGER,
    "PACKAGE": ObjectType.PACKAGE,
    "PACKAGE BODY": ObjectType.PACKAGE,
}


# ---------------------------------------------------------------------------
# 2. Comment handling
# ---------------------------------------------------------------------------

_Q_CLOSE = {"[": "]", "{": "}", "(": ")", "<": ">"}


def _word_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_$#"


class _Quotes:
    """Finds where quoted text ends, in linear time over the whole text.

    ``never_closed`` remembers the closing marks already searched to the end in vain; ``closers`` maps
    each character to the last index where it stands right before an apostrophe, so a q-quote whose
    closing mark never comes later fails at once, whatever its delimiter (a different, never-closed
    delimiter each time made every q-quote search to the end: quadratic)."""

    def __init__(self, sql: str):
        self.sql = sql
        self.never_closed: set[str] = set()
        self.closers: dict[str, int] | None = None

    def find(self, mark: str, at: int) -> int:
        if mark in self.never_closed:
            return -1
        found = self.sql.find(mark, at)
        if found == -1:
            self.never_closed.add(mark)
        return found

    def _last_before_apostrophe(self, ch: str) -> int:
        if self.closers is None:
            self.closers = {}
            sql, p = self.sql, self.sql.find("'", 1)
            while p != -1:
                self.closers[sql[p - 1]] = p - 1
                p = sql.find("'", p + 1)
        return self.closers.get(ch, -1)

    def end(self, i: int) -> int | None:
        """Where the string or quoted identifier starting at ``i`` ends (the index after it), or None when
        nothing is quoted there. Strings: '...' with '' inside, and q-quoting (q'[...]', Q'{...}',
        nq'<...>', q'!...!'), recognised as features.mask_oracle recognises them. An unterminated quote
        ends where the old pattern ended it (at its last doubled quote, or nowhere), so malformed text
        reads as before."""
        sql = self.sql
        ch = sql[i]
        if ch in "qQ":
            if sql[i + 1:i + 2] == "'" and i + 2 < len(sql) and (
                    i == 0 or not _word_char(sql[i - 1])
                    or (sql[i - 1] in "nN" and (i == 1 or not _word_char(sql[i - 2])))):
                close = _Q_CLOSE.get(sql[i + 2], sql[i + 2])
                if self._last_before_apostrophe(close) >= i + 3:
                    return sql.find(close + "'", i + 3) + 2
            return None          # not q-quoting (or never closed): the quote after it is read on its own
        j, last_pair = i + 1, None
        while True:              # '...' or "...", a doubled mark inside
            j = self.find(ch, j)
            if j == -1:
                return None if last_pair is None else last_pair + 1
            if sql[j + 1:j + 2] == ch:
                last_pair, j = j, j + 2
                continue
            return j + 1


_COMMENT_OR_QUOTE = re.compile(r"['\"qQ]|--|/\*")


def remove_comments(sql: str) -> str:
    """Remove SQL line and block comments without removing quoted text.

    Oracle reads a comment as a separator, so a block comment that touches code on both sides becomes
    one space (``FROM/*x*/emp`` is ``FROM emp``, not ``FROMemp``). A block comment over several lines
    becomes its line breaks, and a line comment ends at its line break, which stays, so every line keeps
    its number. Nothing is added where whitespace, or the start or end of the text, already separates
    the tokens, so such text comes out exactly as before. Strings (also q-quoted) and quoted names are
    kept as written, and ``--`` or ``/*`` inside them is not a comment. An unterminated block comment is
    left as it is, and the text after it is read on, as before.
    """

    out: list[str] = []
    start = i = 0
    n = len(sql)
    glued = False                # whether the text kept so far ends in something other than whitespace
    quotes = _Quotes(sql)

    def keep(piece: str) -> None:
        nonlocal glued
        if piece:
            out.append(piece)
            glued = not piece[-1].isspace()

    while i < n:
        found = _COMMENT_OR_QUOTE.search(sql, i)
        if found is None:
            break
        i = found.start()
        ch = sql[i]
        if ch in "'\"qQ":
            end = quotes.end(i)
            i = end if end is not None else i + 1
            continue
        two = sql[i:i + 2]
        if two == "--":
            end = sql.find("\n", i)
            end = n if end == -1 else end
            keep(sql[start:i])
            start = i = end
            continue
        if two == "/*":
            end = quotes.find("*/", i + 2)
            if end == -1:
                i += 1
                continue
            end += 2
            keep(sql[start:i])
            breaks = sql.count("\n", i, end)
            if breaks:
                keep("\n" * breaks)
            elif glued and end < n and not sql[end].isspace() and sql[end:end + 2] not in ("--", "/*"):
                keep(" ")        # code on both sides: keep them apart (a comment next decides for itself)
            start = i = end
    keep(sql[start:])
    return "".join(out)


# ---------------------------------------------------------------------------
# 3. SQL/PLSQL statement splitting
# ---------------------------------------------------------------------------

def split_statements(sql: str) -> list[str]:
    """Split SQL statements on semicolons and PL/SQL units on slash lines."""

    return [statement for statement, _ in split_statements_with_lines(sql)]


def split_statements_with_lines(sql: str) -> list[tuple[str, int]]:
    """Like split_statements, with the 1-based line each statement starts on."""

    statements: list[tuple[str, int]] = []
    buffer: list[str] = []
    start = 1

    def flush() -> None:
        statement = "\n".join(buffer).strip()
        if statement:
            first = next(i for i, text in enumerate(buffer) if text.strip())
            statements.append((statement, start + first))
        buffer.clear()

    for number, line in enumerate(sql.splitlines(), start=1):
        if not buffer:
            start = number
        if line.strip() == "/":
            flush()
            continue

        buffer.append(line)
        current = "\n".join(buffer).strip()

        # PL/SQL units are terminated by a slash on its own line.
        # Do not split their internal semicolons.
        if re.match(
            r"(?is)^CREATE\s+(?:OR\s+REPLACE\s+)?"
            r"(?:(?:EDITIONABLE|NONEDITIONABLE)\s+)?"
            r"(?:PACKAGE(?:\s+BODY)?|FUNCTION|PROCEDURE|TRIGGER)\b",
            current,
        ):
            continue

        # Ordinary SQL DDL statements end with semicolons.
        if current.endswith(";"):
            flush()

    flush()
    return statements


def joined_words(sql: str) -> frozenset[str]:
    """Every word (lower case) that removing a comment makes out of two: ``d/*c*/ual`` leaves ``dual``.

    Oracle reads two words there, and once the comment is gone nothing tells them from one. A word that is
    not listed stands in the upload as it is. remove_comments itself is asked what it leaves for a
    comment between two words: where that is a line break or a space, nothing is joined."""

    def left(match: re.Match) -> str:
        return match.group(1) or ("\0" if remove_comments(f"a{match.group()}b") == "ab" else " ")

    marked = re.sub(
        r"""('(?:''|[^'])*'|"(?:""|[^"])*")|--[^\n]*|/\*.*?\*/""",
        left, sql, flags=re.DOTALL)
    return frozenset(word.replace("\0", "").lower() for word in re.findall(r"[\w$#]+(?:\0+[\w$#]+)+", marked))


# ---------------------------------------------------------------------------
# 4. General extraction helpers
# ---------------------------------------------------------------------------

def normalize_name(name: str) -> str:
    """Normalize an Oracle identifier using the shared canonical contract."""
    return normalize_identifier(name)

def get_object_kind(match: re.Match) -> str:
    return re.sub(r"\s+", " ", match.group("kind").upper())


def split_top_level_commas(value: str) -> list[str]:
    """Split a parameter list without splitting inside nested parentheses."""

    parts: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None

    for index, char in enumerate(value):
        if quote:
            if char == quote:
                quote = None
            continue

        if char in {"'", '"'}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(value[start:index].strip())
            start = index + 1

    final = value[start:].strip()
    if final:
        parts.append(final)

    return parts


# ---------------------------------------------------------------------------
# 5. Parameter and return type extraction
# ---------------------------------------------------------------------------


def extract_params(source: str, kind: str) -> list[Param]:
    """Extract routine parameters using balanced-parenthesis scanning."""

    if kind not in {"FUNCTION", "PROCEDURE"}:
        return []

    header_match = re.search(
        r"\b" + kind + r"\s+(?:[\w$#\"]+\s*\.\s*)?[\w$#\"]+\s*\(",
        source,
        re.IGNORECASE | re.DOTALL,
    )

    if not header_match:
        return []

    # Locate the opening parenthesis of the parameter list.
    opening_index = source.find("(", header_match.start())
    depth = 0
    quote = None
    closing_index = None
    index = opening_index

    while index < len(source):
        char = source[index]

        if quote == "'":
            if char == "'":
                # Oracle escapes single quotes by doubling them.
                if index + 1 < len(source) and source[index + 1] == "'":
                    index += 2
                    continue
                quote = None

        elif quote == '"':
            if char == '"':
                quote = None

        elif char in {"'", '"'}:
            quote = char

        elif char == "(":
            depth += 1

        elif char == ")":
            depth -= 1

            if depth == 0:
                closing_index = index
                break

        index += 1

    if closing_index is None:
        return []

    parameter_text = source[opening_index + 1:closing_index]
    params: list[Param] = []

    for declaration in split_top_level_commas(parameter_text):
        declaration = declaration.strip()

        if not declaration:
            continue

        param_match = re.match(
            r"""
            (?P<name>"?[\w$#]+"?)
            \s+
            (?:(?P<mode>IN\s+OUT|OUT|IN)\s+)?
            (?P<type>[\w$#]+(?:\s*\.\s*[\w$#]+){0,2}(?:\s*%\s*(?:ROW)?TYPE\b)?(?:\s*\([^)]*\))?)
            (?:\s+(?:DEFAULT|:=)\s+(?P<default>.+))?
            """,
            declaration,
            re.IGNORECASE | re.VERBOSE | re.DOTALL,
        )

        if not param_match:
            continue

        mode_text = re.sub(
            r"\s+",
            " ",
            (param_match.group("mode") or "IN").upper(),
        )

        mode = {
            "IN": ParamMode.IN,
            "OUT": ParamMode.OUT,
            "IN OUT": ParamMode.IN_OUT,
        }[mode_text]

        default_expr = param_match.group("default")

        params.append(
            Param(
                name=normalize_name(param_match.group("name")),
                # As declared: emp.salary%TYPE stays whole (decision 3), so the anchor is in the IR.
                oracle_type=re.sub(r"\s*([.%])\s*", r"\1", param_match.group("type").strip()).upper(),
                mode=mode,
                has_default=default_expr is not None,
                default_expr=default_expr.strip() if default_expr else None,
            )
        )

    return params


def extract_return_type(source: str, kind: str) -> str | None:
    if kind != "FUNCTION":
        return None

    match = re.search(
        r"\bRETURN\s+([\w$#]+(?:\s*\([^)]*\))?)",
        source,
        re.IGNORECASE,
    )

    return match.group(1).strip().upper() if match else None


# ---------------------------------------------------------------------------
# 6. Table reads, writes and Oracle features
# ---------------------------------------------------------------------------



def _blank_strings(source: str) -> str:
    """``source`` with string literals and comments blanked, offsets kept (PR 1, G2).

    Uses the same masker as feature detection, so q-quoted strings (``q'[it's]'``,
    ``nq'{...}'``) are handled too. Unreadable source (an unterminated string) falls back
    to blanking ordinary literals; feature detection routes such an object to review.
    """
    return _blanked(source)[0]


def _blanked(source: str) -> tuple[str, bool]:
    """_blank_strings, and whether the source could be read."""
    try:
        return mask_oracle(source, keep_positions=True), True
    except ValueError:
        return re.sub(r"'(?:''|[^'])*'", "''", source), False


_LIST_TOKEN = re.compile(r'"[^"]*"|[\w$#]+|\S')
_FROM_OR_JOIN = re.compile(r"FROM|JOIN", re.IGNORECASE)
#: Words that end a FROM clause when they follow a table or its alias: after them a comma no longer
#: separates tables (ORDER BY a, b; FOR UPDATE OF a, b; RETURNING a, b INTO x, y; UNION SELECT a, b ...).
_FROM_LIST_END = frozenset({
    "WHERE", "GROUP", "ORDER", "HAVING", "CONNECT", "START", "UNION", "INTERSECT", "MINUS", "EXCEPT",
    "SELECT", "WITH", "FOR", "RETURNING", "RETURN", "INTO", "VALUES", "SET", "THEN", "LOOP", "ELSE",
    "ELSIF", "WHEN", "END", "BEGIN", "MODEL", "FETCH", "OFFSET", "LOG", "WINDOW",
})
#: Words that are never a table where one is expected: a subquery starts (SELECT, WITH), or the text is
#: not a FROM list after all.
_NOT_A_TABLE = frozenset({
    "SELECT", "WITH", "WHERE", "GROUP", "ORDER", "HAVING", "UNION", "INTERSECT", "MINUS", "CONNECT",
    "START", "FOR", "INTO", "VALUES", "SET", "THEN", "ELSE", "END", "BEGIN",
})


class _Frame:
    """What _from_list_tables knows about one open bracket."""

    __slots__ = ("in_list", "expect", "names", "with_open", "defines", "recursive")

    def __init__(self, tentative: bool = False, defines=None, recursive: bool = False):
        self.in_list = tentative       # inside a FROM list
        self.expect = tentative        # a table is expected next
        self.names: list = []          # the WITH names visible until this bracket closes
        self.with_open = False         # between a WITH's queries and its main SELECT: another may follow
        self.defines = defines         # this bracket is the query of that WITH name
        self.recursive = recursive     # ... which has a column list, so it may use itself after UNION ALL


def _is_name(token: str) -> bool:
    """A word, or a closed, non-empty quoted name (not a stray quote)."""
    return _word_char(token[0]) or (token[0] == '"' and len(token) > 2)


def _with_key(token: str) -> tuple[str, str]:
    """A WITH name as Oracle compares it: quoted exact, unquoted folded. An unquoted name with other than
    ASCII letters equals only the same spelling (how it folds is not certain)."""
    if token[0] == '"':
        return ("name", token[1:-1])
    return ("name", token.upper()) if token.isascii() else ("as written", token)


def _with_header(tokens: list[str], k: int) -> tuple[int, bool] | None:
    """For ``name [(columns)] AS (SELECT`` (or WITH, or a bracket) at ``k``: the index of the bracket its
    query opens, and whether it has a column list. None for anything else."""
    n, columns = len(tokens), False
    if k >= n or not _is_name(tokens[k]):
        return None
    k += 1
    if k < n and tokens[k] == "(":
        columns, k = True, k + 1
        while k + 1 < n and _is_name(tokens[k]) and tokens[k + 1] == ",":
            k += 2
        if not (k + 1 < n and _is_name(tokens[k]) and tokens[k + 1] == ")"):
            return None
        k += 2
    if k + 2 < n and tokens[k].upper() == "AS" and tokens[k + 1] == "(" and tokens[k + 2].upper() in (
            "SELECT", "WITH", "("):
        return k + 1, columns
    return None


def _from_list_tables(masked: str) -> list[tuple[int, int]]:
    """The spans of ``masked`` (strings and comments blanked) that name a table in a FROM list, after a
    comma or in a bracketed join included: FROM a, b c, hr.d; FROM (emp e JOIN dept d ON ...) and nested
    brackets; FROM"EMP" and JOIN"Dept". A subquery (a bracket starting with SELECT or WITH) is not a
    table: the FROM inside it is read on its own. TABLE(...), LATERAL (...) and other names followed by a
    bracket are not tables either. A list ends at a bracket closing it, a semicolon or a word of
    _FROM_LIST_END (right before a comma such a word is an alias: FROM a log, b), or USING with no bracket
    (bind values; JOIN b USING (x) goes on).

    A name a WITH clause defines is left out where it is visible: in the queries after it in the same
    WITH and in the main query, up to the closing bracket or semicolon, subqueries included; in its own
    query only after UNION ALL when it has a column list (a recursive query). Anywhere else, qualified
    (hr.w), at a link (w@l), or in a WITH not read for certain, it is a table: a name too many stops an
    object, a missing one hides a dependency.

    One pass over the tokens, with one frame per open bracket: linear in the text."""
    if not _FROM_OR_JOIN.search(masked):
        return []                                # most routines: no list to read, no tokens to make
    matches = list(_LIST_TOKEN.finditer(masked))
    tokens = [m.group() for m in matches]
    spans: list[tuple[int, int]] = []
    visible: dict[tuple[str, str], int] = defaultdict(int)     # WITH name -> how many open frames define it
    stack = [_Frame()]
    body: tuple | None = None                    # (name, recursive) of the WITH query the next bracket opens
    k, n = 0, len(tokens)

    def define(frame: _Frame, key: tuple[str, str]) -> None:
        frame.names.append(key)
        visible[key] += 1

    def close(frame: _Frame) -> None:
        for key in frame.names:
            visible[key] -= 1

    while k < n:
        token, frame = tokens[k], stack[-1]
        header = None                            # the index a WITH name is looked for at, if any
        if token == "(":
            if body is not None:
                stack.append(_Frame(False, *body))
                body = None
            else:
                stack.append(_Frame(frame.expect))   # a table expected: a bracketed join, unless SELECT
                frame.with_open = False
            frame.expect = False
        elif token == ")":
            close(stack.pop())
            if not stack:
                stack.append(_Frame())
            elif frame.defines is not None:
                define(stack[-1], frame.defines)
                stack[-1].with_open = True
        elif token == ";":
            for open_frame in stack:
                close(open_frame)
            stack = [_Frame()]
        elif token == ",":
            frame.expect = frame.in_list
            if frame.with_open:
                header = k + 1
        elif _is_name(token):
            word = token.upper() if token[0] != '"' else ""
            follows = tokens[k + 1] if k + 1 < n else ""
            if word == "SELECT":
                frame.with_open = False
            if word == "UNION" and frame.recursive and follows.upper() == "ALL":
                define(frame, frame.defines)
                frame.recursive = False
            if word in ("FROM", "JOIN"):
                frame.in_list = frame.expect = True
            elif frame.expect:
                frame.expect = False
                if word in _NOT_A_TABLE:
                    frame.in_list = False
                    header = k + 1 if word == "WITH" else None
                else:
                    last = k
                    if follows == "." and k + 2 < n and _is_name(tokens[k + 2]):
                        last = k + 2
                    after = tokens[last + 1] if last + 1 < n else ""
                    is_with_name = last == k and after not in (".", "@") and visible.get(_with_key(token), 0) > 0
                    if after != "(" and not is_with_name:
                        spans.append((matches[k].start(), matches[last].end()))
                    k = last
            elif word in _FROM_LIST_END or word == "USING":
                if follows != "," and not (word == "USING" and follows == "("):
                    frame.in_list = False
                    header = k + 1 if word == "WITH" else None
        else:
            frame.expect = False
        found = _with_header(tokens, header) if header is not None else None
        if found is not None:
            body = (_with_key(tokens[header]), found[1])
            k = found[0]                         # the bracket its query opens
            continue
        k += 1
    return spans


class UnsupportedTableName(MigrationInputError):
    """A table later in a FROM list has an unquoted name no object id can hold (a number, letters outside
    ASCII). Leaving it out would hide a dependency, so the upload is refused. The name itself is not repeated:
    it is text of the file. A quoted one ("My Table") stops only what uses it (unsupported_names.py)."""

    def __init__(self, offset: int, where: str = ""):
        self.offset = offset           # where the name starts, in the text that was read
        super().__init__(f"{where or 'a FROM list'} names a table PixelVyne cannot handle: Not a supported "
                         "identifier (letters, digits, _, $ and # only)")


def extract_table_references(source: str) -> tuple[list[str], list[str]]:
    """Extract table read and write references from Oracle SQL/PLSQL.

    Schema-qualified names are preserved, normalized.
    Example: HR.EMPLOYEES -> hr.employees
    Resolution reads the names as written instead (_raw_table_references), because the
    quoting matters there: "Employees" is not EMPLOYEES (PR 1 v11).
    """

    def extract_object_name(value: str) -> str:
        """Normalize identifiers while preserving schema qualification."""
        return _normalized(split_reference(value))

    return _table_references(source, extract_object_name)


def _table_references(source: str, name_of) -> tuple[list[str], list[str]]:
    """Sorted (reads, writes), each name passed through ``name_of``."""

    reads: set[str] = set()
    writes: set[str] = set()

    # Words inside string literals are not table references: a message such as
    # 'Loaded from staging' must not become a dependency on "staging" (PR 1, G2).
    source, readable = _blanked(source)

    # Support regular and quoted Oracle identifiers.
    identifier = r'(?:"[^"]+"|[\w$#]+)'
    qualified_name = rf'{identifier}(?:\s*\.\s*{identifier})?'

    # SELECT ... FOR UPDATE [NOWAIT | WAIT n | SKIP LOCKED] locks rows; it writes no table, and the
    # word after UPDATE is not a table name (F1: "nowait", "wait", "skip" were read as tables).
    # A compound trigger's "FOR UPDATE ON t" is left alone: UPDATE ON is never a write below.
    dml_source = re.sub(r"\bFOR\s+UPDATE\b(?!\s+ON\b)", "FOR LOCK", source, flags=re.IGNORECASE)

    # Tables referenced by FROM and JOIN.
    read_patterns = [
        re.compile(
            rf"\bFROM\s+({qualified_name})",
            re.IGNORECASE,
        ),
        re.compile(
            rf"\bJOIN\s+({qualified_name})",
            re.IGNORECASE,
        ),
        # The source table of MERGE INTO t [alias] USING source [alias]. A USING (subquery)
        # does not match here; its tables are found by FROM and JOIN. Only after MERGE INTO,
        # so EXECUTE IMMEDIATE ... USING binds and JOIN ... USING (col) are never tables (F1).
        re.compile(
            rf"\bMERGE\s+INTO\s+{qualified_name}(?:\s+(?!USING\b){identifier})?\s+USING\s+({qualified_name})",
            re.IGNORECASE,
        ),
    ]

    # Tables modified by DML or Oracle trigger declarations.
    write_patterns = [


        # Normal UPDATE: UPDATE employees SET ...
        re.compile(
            # Not a trigger's UPDATE OF / UPDATE ON / UPDATE OR (reserved words, never
            # table names; v10 read ON and OR as tables, v11), nor MERGE's
            # WHEN MATCHED THEN UPDATE SET (SET is reserved; F1 read it as a table).
            rf"\bUPDATE\s+(?!(?:OF|ON|OR|SET)\b)({qualified_name})",
            re.IGNORECASE,
        ),

        # INSERT INTO employees
        re.compile(
            rf"\bINSERT\s+INTO\s+({qualified_name})",
            re.IGNORECASE,
        ),

        # DELETE FROM employees
        re.compile(
            rf"\bDELETE\s+FROM\s+({qualified_name})",
            re.IGNORECASE,
        ),

        # MERGE INTO employees
        re.compile(
            rf"\bMERGE\s+INTO\s+({qualified_name})",
            re.IGNORECASE,
        ),
    ]

    for pattern in read_patterns:
        for match in pattern.finditer(source):
            reads.add(name_of(match.group(1)))
    # Every table of a FROM list and of a bracketed join, and a quoted name with no space after FROM or
    # JOIN. Added to what the patterns above find, so nothing they found is lost.
    # Not in unreadable text (an unterminated string): what looks like a list there may be a string's
    # words, and the object goes to review anyway.
    for start, end in _from_list_tables(source) if readable else ():
        try:
            reads.add(name_of(source[start:end]))
        except ValueError:
            raise UnsupportedTableName(start) from None

    for pattern in write_patterns:
        for match in pattern.finditer(dml_source):
            writes.add(name_of(match.group(1)))

    return sorted(reads), sorted(writes)

# ---------------------------------------------------------------------------
# 7. Dependency extraction
# ---------------------------------------------------------------------------

def extract_dependencies(
    source: str,
    known_objects: set[str],
    current_object: str,
) -> list[str]:
    """Find references to other discovered database objects.

    A name of word characters only (every canonical name) occurs, standing alone, exactly when it is
    one of the source's maximal runs of ``[\\w$#]``, so those runs are collected once. Any other name
    keeps its own search. Searching once per (object, name) pair compiled one pattern per name, and
    past the ``re`` cache (512 patterns) every search recompiled: about 1,500 objects took over a
    minute (bench_parser.py).
    """

    source_normalized = source.lower()
    words = set(_WORD_RUN.findall(source_normalized))
    dependencies = []

    for name in known_objects:
        if name == current_object:
            continue

        if _WORD_RUN.fullmatch(name):
            if name in words:
                dependencies.append(name)
        elif re.search(
            rf"(?<![\w$#]){re.escape(name)}(?![\w$#])",
            source_normalized,
        ):
            dependencies.append(name)

    return sorted(dependencies)


#: A maximal run of the characters extract_dependencies' boundaries treat as part of a name.
_WORD_RUN = re.compile(r"[\w$#]+")


_TRIGGER_ID = r'(?:"[^"]+"|[\w$#]+)'
_TRIGGER_EVENT = rf"(?:INSERT|DELETE|UPDATE(?:\s*OF\s*{_TRIGGER_ID}(?:\s*,\s*{_TRIGGER_ID})*)?)"
#: A DML trigger's header, word by word: name, options, timing (FOR: a compound trigger), events, ON, table or
#: view, which may follow NESTED TABLE column OF. Read this way ON needs no space around it (ON"LONE", or
#: ONlone where a comment was removed) and a column onhand is not ON hand. Of two readings the longer name
#: wins, so a word that stands alone is never cut.
_TRIGGER_HEADER = re.compile(
    rf"\A[^';]*?\bTRIGGER\s*{_TRIGGER_ID}(?:\s*\.\s*{_TRIGGER_ID})?"
    r"(?:\s*SHARING\s*=\s*(?:METADATA|NONE)\b)?(?:\s*DEFAULT\s+COLLATION\s+[\w$#]+)?"
    rf"\s*(?P<timing>BEFORE|AFTER|INSTEAD\s*OF|FOR)"
    rf"\s*(?P<events>{_TRIGGER_EVENT}(?:\s*OR\s*{_TRIGGER_EVENT})*)"
    rf"\s*ON\s*(?:NESTED\s*TABLE\s*{_TRIGGER_ID}\s*OF\s*)?(?P<table>{_TRIGGER_ID})(?:\s*\.\s*(?P<second>{_TRIGGER_ID}))?",
    re.IGNORECASE,
)
#: One event of that header, up to the next one or the end.
_ONE_TRIGGER_EVENT = re.compile(rf"({_TRIGGER_EVENT})\s*(?:OR\s*(?={_TRIGGER_EVENT})|$)", re.IGNORECASE)


#: One timing point of a compound trigger: BEFORE STATEMENT IS, AFTER EACH ROW IS, ...
_COMPOUND_SECTION = re.compile(r"\b(BEFORE|AFTER|INSTEAD\s+OF)\s+(STATEMENT|EACH\s+ROW)\s+(?:IS|AS)\b", re.IGNORECASE)


def extract_trigger_metadata(source: str) -> dict | None:
    """Extract the firing conditions from an Oracle CREATE TRIGGER statement.

    Returns the table reference, timing, DML events, UPDATE OF columns,
    and row-level setting. Canonical table resolution happens separately.
    A compound trigger has several timing points: its first one is given, and it is
    row-level when any of them is. It has no conversion rule (features.py: review).
    """

    trigger_match = _TRIGGER_HEADER.search(source) or re.search(
        # any other header (a DDL or system trigger)
        r"\b(?P<timing>BEFORE|AFTER|INSTEAD\s+OF)\b"
        r"(?P<events>.*?)"
        r'\bON(?:\s+|(?="))'
        r'(?P<table>"[^"]+"|[\w$#]+)'
        r'(?:\s*\.\s*(?P<second>"[^"]+"|[\w$#]+))?',
        source,
        re.IGNORECASE | re.DOTALL,
    )

    if not trigger_match:
        return None

    timing, for_each_row = trigger_match.group("timing"), re.search(r"\bFOR\s+EACH\s+ROW\b", source, re.IGNORECASE)
    if timing.upper() == "FOR":
        sections = _COMPOUND_SECTION.findall(_blank_strings(source))
        timing = sections[0][0] if sections else "AFTER"
        for_each_row = any(level.upper() != "STATEMENT" for _, level in sections)
    timing = re.sub(r"\s+", "", timing.lower()).replace("insteadof", "instead_of")

    if timing not in {"before", "after", "instead_of"}:
        return None

    event_clause = trigger_match.group("events")
    if trigger_match.re is _TRIGGER_HEADER:              # spaced as written, whatever the source left out
        event_clause = " OR ".join(re.sub(r"^UPDATE\s*OF\s*", "UPDATE OF ", event, flags=re.IGNORECASE)
                                   for event in _ONE_TRIGGER_EVENT.findall(event_clause))

    events = list(
        dict.fromkeys(
            event.lower()
            for event in re.findall(
                r"\b(INSERT|UPDATE|DELETE)\b",
                event_clause,
                re.IGNORECASE,
            )
        )
    )

    if not events:
        return None

    update_columns = []

    update_match = re.search(
        r"\bUPDATE\s+OF\s+(.+?)"
        r"(?=\s+OR\s+(?:INSERT|UPDATE|DELETE)\b|$)",
        event_clause,
        re.IGNORECASE | re.DOTALL,
    )

    if update_match:
        update_columns = [
            normalize_name(column.strip())
            for column in update_match.group(1).split(",")
            if column.strip()
        ]


    table_reference = _without_spaces(trigger_match.group("table"))

    # Include the optional schema qualification.
    if trigger_match.group("second"):
        table_reference += "." + _without_spaces(trigger_match.group("second"))


    return {
        "table_reference": table_reference,
        "timing": timing,
        "events": events,
        "update_columns": update_columns,
        "for_each_row": bool(for_each_row),
    }


# ---------------------------------------------------------------------------
# 7b. Oracle name resolution (PR 1 v11)
# ---------------------------------------------------------------------------
#
# A reference resolves to an uploaded object only when Oracle would resolve it there:
# unquoted names are stored upper-case and quoted names exactly ("EMPLOYEES" is EMPLOYEES,
# "Employees" is not), and a schema-qualified name resolves only in the upload's schema
# (hr.employees is HR's table, never the upload's). The same rules apply to tables and
# views, sequences, package members and standalone routines, and references.py uses this
# resolver too, so a line is placed on the object the parser linked.

_CHAIN_ID = r'(?:"[^"]+"|[A-Za-z_][\w$#]*)'
#: A dotted name of two or more parts, not starting in the middle of another name.
_DOTTED_CHAIN = re.compile(rf'(?<![\w$#."]){_CHAIN_ID}(?:\s*\.\s*{_CHAIN_ID})+')
_PARTS = re.compile(r'"[^"]+"|[^\s."]+')
_UNQUOTED_FORM = re.compile(r"^[A-Z_][A-Z0-9_$#]*$")
_SEQUENCE_PSEUDOCOLUMNS = {"NEXTVAL", "CURRVAL"}


def oracle_canonical(identifier: str) -> str:
    """The name Oracle stores: unquoted names fold to upper case, quoted names stay exact.

    Matches features._canonical (the G3 allow-list), so both checks compare names alike.
    """
    identifier = identifier.strip()
    if len(identifier) >= 2 and identifier[0] == identifier[-1] == '"':
        return identifier[1:-1]
    return identifier.upper()


def split_reference(reference: str) -> list[str]:
    """The parts of a dotted name as written, quotes kept: 'hr . "Emp"' -> ['hr', '"Emp"']."""
    return _PARTS.findall(reference)


def _normalized(parts: list[str]) -> str:
    """The name as ids have it, with a stand-in for a quoted part no id can hold (unsupported_names.py)."""
    return ".".join(object_name(part) for part in parts)


def _without_spaces(reference: str) -> str:
    """A name as written, without the spaces around its dots: hr . "My Table" -> hr."My Table"."""
    return "".join(m.group() for m in re.finditer(r'"[^"]*"|[^\s"]+', reference))


def name_regex(canonical: str) -> str:
    """A regex for every spelling Oracle reads as ``canonical``.

    The quoted spelling always; the unquoted spelling, in any case, only when the canonical
    name is one an unquoted name can produce (upper case). Compile it without IGNORECASE.
    """
    alternatives = [re.escape(f'"{canonical}"')]
    if _UNQUOTED_FORM.match(canonical):
        alternatives.append(rf"(?i:{re.escape(canonical)})(?![\w$#])")
    return "(?:" + "|".join(alternatives) + ")"


UPLOAD_SCHEMA = oracle_canonical(DEFAULT_SCHEMA)


def _quoted_lookalike(written: str) -> bool:
    """A quoted schema name that is not all upper case ("Legacy"): a different schema from LEGACY."""
    from app.schema.schema_map import quoted_lookalike

    return quoted_lookalike(written)


class NameResolver:
    """Resolves references as written to uploaded object ids, by Oracle's rules.

    ``declared_names`` maps object_id -> the Oracle name as declared (ParseResult.declared_names).
    Without it, every object is taken as declared unquoted (its name upper-cased).
    ``declared_schemas`` maps a schema as it appears in object ids (lower case) to the Oracle
    name as declared (ParseResult.declared_schemas); without it, unquoted (upper-cased).

    An upload may hold several schemas (multi-schema uploads, 16 Dec). An unqualified name is
    looked up in the schema of the object that uses it (``current``, default: the upload schema),
    as Oracle resolves names in stored code by its owner's schema; ``schema.name`` is looked up in
    that schema when the upload has it. Nothing is ever looked up in another schema by its name
    alone.
    """

    def __init__(self, objects: Iterable[IRObject], declared_names: dict[str, str] | None = None,
                 declared_schemas: dict[str, str] | None = None):
        declared_names = declared_names or {}
        declared_schemas = declared_schemas or {}
        objects = list(objects)
        self.schema = UPLOAD_SCHEMA
        self.tables: dict[tuple[str, str], str] = {}
        self.sequences: dict[tuple[str, str], str] = {}
        self.packages: dict[tuple[str, str], str] = {}
        self.package_canonical: dict[tuple[str, str], str] = {}   # (schema, normalized package) -> canonical
        self.routines: dict[tuple[str, str | None, str], list[str]] = defaultdict(list)
        self.schemas: set[str] = {UPLOAD_SCHEMA}
        #: unresolved id -> (why, the reference as written, detail): "quoted_schema" for "Legacy".t (F1),
        #: "schema_or_package" for a name that is both an uploaded schema and a package here,
        #: "other_spelling" for emp when the upload declares "Emp" (detail: the declared spelling).
        self.notes: dict[str, tuple[str, str, str]] = {}
        #: (schema as in ids, name as in ids) -> the object's name as declared, quoted when it must be
        self.spellings: dict[tuple[str, str], str] = {}

        def declared(obj: IRObject) -> str:
            return declared_names.get(obj.object_id) or obj.name.upper()

        for obj in objects:
            schema = self.schema_of(obj, declared_schemas)
            self.schemas.add(schema)
            if obj.type == ObjectType.PACKAGE:
                self.packages[(schema, declared(obj))] = obj.object_id
                self.package_canonical[(schema, obj.name)] = declared(obj)
        for obj in objects:
            name = declared(obj)
            ref = parse_object_id(obj.object_id)
            if obj.type in {ObjectType.TABLE, ObjectType.VIEW, ObjectType.SEQUENCE}:
                self.spellings[(ref.schema, ref.name)] = name if name == name.upper() else f'"{name}"'
        for obj in objects:
            schema = self.schema_of(obj, declared_schemas)
            if obj.type in {ObjectType.TABLE, ObjectType.VIEW}:
                self.tables[(schema, declared(obj))] = obj.object_id
            elif obj.type == ObjectType.SEQUENCE:
                self.sequences[(schema, declared(obj))] = obj.object_id
            elif obj.type in {ObjectType.FUNCTION, ObjectType.PROCEDURE}:
                package = self.package_of(obj.package, schema)
                self.routines[(schema, package, declared(obj))].append(obj.object_id)
        self._declared_schemas = declared_schemas

    @staticmethod
    def schema_of(obj: IRObject, declared_schemas: dict[str, str] | None = None) -> str:
        """The canonical (Oracle) name of the schema an object belongs to."""
        schema = parse_object_id(obj.object_id).schema
        return (declared_schemas or {}).get(schema) or schema.upper()

    def current(self, obj: IRObject) -> str:
        """The schema an object's unqualified names are looked up in: its own."""
        return self.schema_of(obj, self._declared_schemas)

    def package_of(self, package: str | None, schema: str | None = None) -> str | None:
        """The canonical name of a package, from an IRObject's (normalized) package field."""
        if package is None:
            return None
        return self.package_canonical.get((schema or self.schema, package), package.upper())

    def _in_schema(self, parts: list[str], size: int, current: str) -> tuple[str, list[str]] | None:
        """(schema, canonical name parts without it) for a reference to an uploaded schema: the
        schema written, or ``current`` for an unqualified name; None for another schema (or a
        reference with too many parts)."""
        canonical = [oracle_canonical(p) for p in parts]
        if len(canonical) == size + 1:
            return (canonical[0], canonical[1:]) if canonical[0] in self.schemas else None
        return (current, canonical) if len(canonical) == size else None

    def _unresolved(self, parts: list[str], current: str | None = None) -> str:
        found = make_unresolved_id(_normalized(parts), default_schema=normalize_name(current or self.schema))
        written = ".".join(p.strip() for p in parts)
        if len(parts) >= 2 and _quoted_lookalike(parts[0]):
            # "Legacy".t: an id folds it to legacy.t, the look-alike of an uploaded schema's table. Kept
            # beside the id, so readiness names the real problem instead of "in no uploaded file" (F1).
            self.notes[found] = ("quoted_schema", written, "")
        elif len(parts) <= 2:
            # emp where the upload declares "Emp" (or "Emp" where it declares EMP): one id, two objects to
            # Oracle. Say which spelling the upload has instead of "in no uploaded file".
            schema = object_name(parts[0]) if len(parts) == 2 else normalize_name(current or self.schema)
            declared = self.spellings.get((schema, object_name(parts[-1])))
            if declared is not None:
                self.notes[found] = ("other_spelling", written, declared)
        return found

    def table(self, reference: str, current: str | None = None) -> str:
        """A table or view reference ([schema.]name): its object_id, or an unresolved id."""
        current = current or self.schema
        parts = split_reference(reference)
        found = self._in_schema(parts, 1, current)
        if found and (found[0], found[1][0]) in self.tables:
            return self.tables[(found[0], found[1][0])]
        return self._unresolved(parts, current)

    def sequence(self, parts: list[str], current: str | None = None) -> str:
        """A sequence ([schema.]name, without .NEXTVAL): its object_id, or an unresolved id."""
        current = current or self.schema
        found = self._in_schema(parts, 1, current)
        if found and (found[0], found[1][0]) in self.sequences:
            return self.sequences[(found[0], found[1][0])]
        return self._unresolved(parts, current)

    def routine(self, name: str, package: str | None, schema: str | None = None) -> str | None:
        """A routine by canonical name and canonical package (None: standalone), if unique."""
        candidates = self.routines.get((schema or self.schema, package, name), [])
        return candidates[0] if len(candidates) == 1 else None

    def dotted(self, parts: list[str], current: str | None = None) -> str | None:
        """A dotted name that is not a sequence pseudocolumn (see sequence()).

        * [schema.]pkg.member...: the member's id, or the package's for a constant or state;
        * schema.routine and schema.pkg: that routine or package, in that uploaded schema;
        * other_schema.pkg.member, where pkg is an uploaded package's name: another schema's
          package, kept unresolved (external) rather than linked to the upload's package;
        * anything else (alias.column, record.field, an unknown package): not a reference
          this resolver can place, so None, as before.
        """
        current = current or self.schema
        canonical = [oracle_canonical(p) for p in parts]
        if len(canonical) >= 2 and canonical[0] in self.schemas and (current, canonical[0]) in self.packages:
            # HR.f where HR is both an uploaded schema and a package of this schema: which one Oracle
            # takes is not verified here, so neither is guessed (kept unresolved, readiness asks a person).
            found = make_unresolved_id(_normalized(parts[:3]), default_schema=normalize_name(current))
            self.notes[found] = ("schema_or_package", ".".join(p.strip() for p in parts), "")
            return found
        if len(canonical) >= 2 and canonical[0] in self.schemas:
            schema, rest = canonical[0], canonical[1:]
            if (schema, rest[0]) in self.packages:
                return self._member(rest, schema)
            if len(rest) == 1:
                return self.routine(rest[0], None, schema)
            return None
        if (current, canonical[0]) in self.packages:
            return self._member(canonical, current)
        if len(canonical) >= 3 and any(name == canonical[1] for _, name in self.packages):
            return self._unresolved(parts[:3], current)
        return None

    def _member(self, canonical: list[str], schema: str) -> str:
        package_id = self.packages[(schema, canonical[0])]
        if len(canonical) == 1:
            return package_id
        return self.routine(canonical[1], canonical[0], schema) or package_id

    def resolve(self, reference: str, kind: str, current_package: str | None = None,
                current: str | None = None) -> str | None:
        """What ``reference`` (as written, without .NEXTVAL or the call's parenthesis) points
        to, read as an object of ``kind`` (an ObjectType value), from code in schema ``current``
        (default: the upload schema). None: it is not one."""
        current = current or self.schema
        parts = split_reference(reference)
        if not parts:
            return None
        if kind in {"table", "view"}:
            return self.table(reference, current)
        if kind == "sequence":
            return self.sequence(parts, current)
        if len(parts) == 1:
            name = oracle_canonical(parts[0])
            if kind == "package":
                return self.packages.get((current, name))
            package = self.package_of(current_package, current)
            return (package and self.routine(name, package, current)) or self.routine(name, None, current)
        return self.dotted(parts, current)


def _raw_table_references(source: str) -> list[str]:
    """Table and view references as written (quotes kept), for resolution."""
    reads, writes = _table_references(source, _without_spaces)
    return [*reads, *writes]


def _foreign_key_references(source: str) -> list[str]:
    """Tables a CREATE TABLE's foreign keys reference, as written. One that no object id can hold ("MY DEPT",
    "MY-DEPT") is left out, never read as a similar name: table_support.unclear_keys reports it."""
    from app.migration.table_reach import keys_of, nameable

    return [key.target for key in keys_of(source) if all(map(nameable, split_reference(key.target)))]


def _closing_bracket(source: str, start: int) -> int:
    """Where the bracket opened at ``start`` closes; the last one of all when that cannot be told."""
    masked = _blank_strings(source)
    depth = 0
    for match in re.compile(r"[()]").finditer(masked if len(masked) == len(source) else "", max(start, 0)):
        depth += 1 if match.group(0) == "(" else -1
        if depth == 0:
            return match.start()
    return source.rfind(")")


def _column_block(table_source: str) -> str:
    """The text between a CREATE TABLE's outer brackets, one column or constraint per line."""
    start = table_source.find("(")
    end = _closing_bracket(table_source, start)
    if start < 0 or end <= start:
        return ""
    inner, depth, out = table_source[start + 1:end], 0, []
    for ch in inner:
        depth += ch == "("
        depth -= ch == ")"
        out.append("\n" if ch == "," and depth == 0 else ch)
    return "".join(out)


@functools.lru_cache(maxsize=4096)
def _name_patterns(name: str) -> tuple[re.Pattern, ...]:
    """The compiled patterns the bare-call checks use for ``name``: compiled once per name, not once per
    routine and name (160 parameterless functions took 18 s, almost all of it compiling; 24 Dec).
    In order: declared local, loop index, column alias, use as an expression, ``name;``."""
    pattern = name_regex(name)
    return (
        re.compile(rf"(?<![\w$#.\"]){pattern}\s+(?:CONSTANT\s+)?(?:IN\s+OUT\s+|IN\s+|OUT\s+)?"
                   rf"[A-Za-z_][\w$#.]*(?:%(?:ROW)?TYPE)?\s*(?:\(|;|:=|,|\)|\bDEFAULT\b|\bNOT\b)", re.I),
        re.compile(rf"\bFOR\s+{pattern}\s+IN\b", re.I),
        re.compile(rf"\bAS\s+{pattern}(?![\w$#\"])", re.I),
        re.compile(rf"(?<![\w$#.\"]){pattern}(?![\w$#\"])(?!\s*(?:\(|\.|:=|=>))", re.I),
        re.compile(rf"(?<![\w$#.\"]){pattern}\s*;"),
        re.compile(rf"(?<![\w$#.\"]){pattern}\s*\("),
        re.compile(rf"(?<![\w$#.\"]){pattern}\s*(?:\(|;)"),
    )


def _hidden(code: str, name: str) -> bool:
    """Whether a parameter, variable or loop index of ``code`` is called ``name``: in Oracle it hides a
    function of that name, so ``name`` and ``name;`` there mean the local, not a call. Column aliases
    hide it only in their own statement (_aliased_here)."""
    declared, loop_index = _name_patterns(name)[:2]
    return bool(declared.search(code) or loop_index.search(code))


def _aliased_here(code: str, at: int, name: str) -> bool:
    """Whether the statement around position ``at`` gives a column the alias ``name`` (SELECT 1 AS cnt
    ... ORDER BY cnt): there ``name`` is that column, as the translator decides per statement."""
    start, end = code.rfind(";", 0, at) + 1, code.find(";", at)
    statement = code[start:end if end >= 0 else len(code)]
    return bool(_name_patterns(name)[2].search(statement))


_STATEMENT_START_WORDS = frozenset({"BEGIN", "THEN", "ELSE", "LOOP", "DECLARE"})
_HEADER_WORDS = frozenset({"FUNCTION", "PROCEDURE", "END", "AS", "IS"})


def _previous_token(code: str, at: int) -> str:
    """What stands right before position ``at``, past any whitespace: "" at the start, the character if it
    is not a word character, else the word (\\w, as a regex \\b sees it). Looks back only that far, where
    a search of ``code[:at]`` would rescan the whole prefix for every match (24 Dec)."""
    i = at
    while i > 0 and code[i - 1].isspace():
        i -= 1
    if i == 0:
        return ""
    if not (code[i - 1].isalnum() or code[i - 1] == "_"):
        return code[i - 1]
    j = i
    while j > 0 and (code[j - 1].isalnum() or code[j - 1] == "_"):
        j -= 1
    return code[j:i]


def _called_with_semicolon(code: str, name: str) -> bool:
    """``name;``: as a statement it can only be a procedure call; inside an expression (``v := name;``)
    it is a call only when no local of that name hides the function."""
    hidden = None
    for match in _name_patterns(name)[4].finditer(code):
        before = _previous_token(code, match.start())
        if before in ("", ";") or before.upper() in _STATEMENT_START_WORDS:
            return True
        if hidden is None:
            hidden = _hidden(code, name)
        if not hidden and not _aliased_here(code, match.start(), name):
            return True
    return False


_VIEW_HEAD = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NO)?FORCE\s+)?(?:EDITIONABLE\s+)?VIEW\s+"
    r"(?:[\w$#\"]+\s*\.\s*)?[\w$#\"]+\s*(\([^)]*\))?\s+AS\s+(.*?)[\s;/]*$", re.I | re.S)


def uploaded_column_names(objects: Iterable[IRObject]) -> set[str]:
    """Lower-case names of every column of the uploaded tables and views. In SQL such a column wins over a
    function of the same name (Oracle resolves the column first), so a parameterless function with one
    of these names is never taken for a call without brackets (F2: a view's own columns count too, for
    code that reads the view)."""
    import sqlglot

    from app.migration.table_constraints import statements

    names: set[str] = set()
    for obj in objects:
        if obj.type == ObjectType.TABLE:
            names |= {c.lower() for c in re.findall(r"^\s*\(?\s*([A-Za-z_][\w$#]*)\s+[A-Za-z]",
                                                    _column_block(obj.source_code), re.M)}
            if re.search(r"\bALTER\b", obj.source_code, re.I):                        # the columns added later
                names |= {c.item.name.strip('"').lower() for s in statements(obj.source_code) for c in s.changes}
        elif obj.type == ObjectType.VIEW:
            match = _VIEW_HEAD.match(obj.source_code)
            if not match:
                continue
            if match.group(1):
                names |= {c.strip().strip('"').lower() for c in match.group(1)[1:-1].split(",") if c.strip()}
                continue
            try:
                names |= {c.lower() for c in sqlglot.parse_one(match.group(2), read="oracle").named_selects}
            except Exception:  # noqa: BLE001 - an unparsable view adds no names; its own conversion reports it
                continue
    return names


def _called_bare(code: str, name: str) -> bool:
    """Whether ``code`` (strings and comments blanked) uses function ``name`` without brackets, as an
    expression: not as a declaration, an assignment target, a named argument, a qualifier or a label,
    and not where a local of the same name hides it (``_hidden``)."""
    if _hidden(code, name):
        return False
    use = _name_patterns(name)[3]
    return any(_previous_token(code, m.start()).upper() not in _HEADER_WORDS
               and not _aliased_here(code, m.start(), name)
               for m in use.finditer(code))


_SYNONYM = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(PUBLIC\s+)?SYNONYM\s+((?:\"?[\w$#]+\"?\s*\.\s*)?\"?[\w$#]+\"?)"
    r"\s+FOR\s+([^\s;]+)", re.I)


def _declared_synonyms(sources: dict[str, str], schemas: set[str]) -> dict[str, str]:
    """{unresolved id a reference to it gets: what it is a synonym for} for each CREATE SYNONYM in the
    upload. Synonyms are not followed (not supported): a reference to one stays unresolved, and readiness
    says it is a synonym instead of "in no uploaded file". A PUBLIC synonym counts in every schema."""
    found: dict[str, str] = {}
    for text in sources.values():
        try:
            masked = mask_oracle(text)
        except ValueError:
            continue
        for match in _SYNONYM.finditer(masked):
            name, target = match.group(2), text[match.start(3):match.end(3)]
            parts = split_reference(name)
            owners = schemas if match.group(1) or len(parts) == 1 else {normalize_name(parts[0])}
            for owner in owners:
                try:
                    found[make_unresolved_id(_normalized(parts[-1:]), default_schema=owner)] = target
                except ValueError:
                    continue
    return found


#: In a table's oracle_features: an ALTER TABLE of the upload changes it, so its CREATE TABLE does not say for
#: certain which columns, types and keys it has.
ALTERED_TABLE = "ALTERED_BY_UPLOAD"
_WRITTEN_NAME = r'(?:(?:"[^"]+"|[\w$#]+)\s*\.\s*)?("[^"]+"|[\w$#]+)'
_ALTER_TABLE = re.compile(r"\bALTER\s*TABLE\b\s*(?:IF\s+EXISTS\b\s*)?", re.I)
#: A whole name: in SQL given as text, one that the literal ends in ('ALTER TABLE em' || 'p') may go on.
_WHOLE_NAME = re.compile(_WRITTEN_NAME + r"(?![\w$#])\s*(?![\s'.])", re.I)
_RENAME = re.compile(rf"\bRENAME\s+(?:{_WRITTEN_NAME}\s+)?TO\s+{_WRITTEN_NAME}", re.I)
#: SQL text that goes on in another string: what it changes cannot be read.
_CUT_TEXT = re.compile(r"\b(?:ALTER|RENAME)\s*[^\w\s;]?'(?!')", re.I)


def _altered_tables(sources: dict[str, str]) -> set[str] | None:
    """The names, in lower case and in any schema, of the tables an ALTER TABLE or a RENAME changes, also in SQL
    given as text. None: one of them cannot be read, so it may be any table."""
    found: set[str] = set()
    for text in sources.values():
        readings = [remove_comments(text)]
        try:
            readings.append(mask_oracle(text))          # a comment here is a space: ALTER/*c*/TABLE
        except ValueError:
            pass
        if _CUT_TEXT.search(readings[0]):
            return None
        for reading in readings:
            for match in _ALTER_TABLE.finditer(reading):
                name = _WHOLE_NAME.match(reading, match.end())
                if name is None:
                    return None
                found.add(name.group(1).strip('"').lower())
            found |= {name.strip('"').lower() for match in _RENAME.finditer(reading) for name in match.groups() if name}
    return found


def resolve_object_dependencies(
    objects: list[IRObject],
    declared_names: dict[str, str] | None = None,
    declared_schemas: dict[str, str] | None = None,
    synonyms: dict[str, str] | None = None,
) -> dict[str, dict[str, tuple[str, str, str]]]:
    """Resolve extracted SQL references to canonical object IDs.

    Mutates each IRObject.depends_on after all objects have been discovered.
    Unknown references are retained as unresolved IDs. ``declared_names`` is
    ParseResult.declared_names; see NameResolver for the rules. ``synonyms``: unresolved
    id -> what the upload's CREATE SYNONYM names it for (synonyms are not followed).
    Returns, per object, the unresolved references that need a note in readiness
    (ParseResult.reference_notes): {unresolved id: (why, as written)}.
    """

    resolver = NameResolver(objects, declared_names, declared_schemas)
    notes: dict[str, dict[str, tuple[str, str, str]]] = {}   # object_id -> {unresolved id: (why, as written, detail)}
    synonyms = synonyms or {}
    # Functions without parameters, which Oracle code may call without brackets; one whose name is also
    # a column of an uploaded table is left out (in SQL the column wins), as the translator does.
    column_names = uploaded_column_names(objects)
    bare_callable = {o.object_id for o in objects
                     if o.type == ObjectType.FUNCTION and o.package is None and not o.params
                     and o.name.lower() not in column_names}

    for obj in objects:
        dependencies: set[str] = set()
        current = resolver.current(obj)
        # Every scan below reads the code with strings and comments blanked (q-quotes too),
        # so a name inside a message never becomes a dependency (PR 1, G2).
        code = _blank_strings(obj.source_code)

        # 1. Table reads and writes, including foreign-key references, as written: the
        # quoting and the schema decide what they resolve to (v11). reads_tables and
        # writes_tables entries not found in the source (an IRObject built by hand) are
        # resolved as unquoted names.
        references = _raw_table_references(obj.source_code)
        if obj.type == ObjectType.TABLE:
            references += _foreign_key_references(obj.source_code)
        seen = {_normalized(split_reference(r)) for r in references}
        references += [r for r in [*obj.reads_tables, *obj.writes_tables] if r not in seen]
        for reference in references:
            dependency = resolver.table(reference, current)
            if dependency != obj.object_id:
                dependencies.add(dependency)

        # 2 and 3. Dotted names: sequence pseudocolumns ([schema.]seq.NEXTVAL / CURRVAL) and
        # package-qualified references ([schema.]pkg.member, other_schema.pkg.member).
        for match in _DOTTED_CHAIN.finditer(code):
            parts = split_reference(match.group(0))
            if oracle_canonical(parts[-1]) in _SEQUENCE_PSEUDOCOLUMNS:
                if len(parts) > 3:
                    continue
                dependency = resolver.sequence(parts[:-1], current)
            else:
                dependency = resolver.dotted(parts, current)
            if dependency and dependency != obj.object_id:
                dependencies.add(dependency)

        code_lower, ascii_code = code.lower(), code.isascii()

        # 4. Unqualified routine calls inside the same package, with or without arguments
        # (flush(1) or flush;), as in 4b. A qualified other_pkg.flush( is not this package's
        # member; step 3 handles qualified names (PR 1, G2). Names match by Oracle's rules:
        # "FLUSH"( is flush(, "Flush"( is not (v11).
        current_package = resolver.package_of(obj.package, current)

        if current_package:
            for (schema, package_name, routine_name), candidates in resolver.routines.items():
                if schema != current or package_name != current_package:
                    continue
                if _name_patterns(routine_name)[6].search(code):
                    dependency = resolver.routine(routine_name, current_package, current)
                    if dependency and dependency != obj.object_id:
                        dependencies.add(dependency)

        # 4b. Calls to standalone (non-package) functions and procedures, with or
        # without arguments: calc_bonus(102) or log_run;. (PR 1, G2 and G10 groundwork.)
        for (schema, package_name, routine_name), candidates in resolver.routines.items():
            if schema != current or package_name is not None or len(candidates) != 1:
                continue
            if candidates[0] == obj.object_id:
                continue
            if ascii_code and routine_name.isascii() and routine_name.lower() not in code_lower:
                continue    # in ASCII text every spelling of the name holds its letters: no call possible
                            # (the checks below cost a regex each; non-ASCII text: (?i) also folds ı, ſ...)
            if _name_patterns(routine_name)[5].search(code):
                dependencies.add(candidates[0])
            elif _called_with_semicolon(code, routine_name):
                dependencies.add(candidates[0])   # log_run; (a call statement) or v := f; (unless a local hides it)
            elif candidates[0] in bare_callable and _called_bare(code, routine_name):
                dependencies.add(candidates[0])   # RETURN fin_total + hr_total: Oracle calls f without brackets

        # 5. Trigger attachment is a dependency, not a body write.
        if obj.type == ObjectType.TRIGGER:
            metadata = extract_trigger_metadata(obj.source_code)

            if metadata:
                dependency = resolver.table(metadata["table_reference"], current)

                if dependency != obj.object_id:
                    dependencies.add(dependency)

                # TriggerInfo must reference a discovered table or view.
                # Missing targets remain unresolved dependencies.
                if not dependency.startswith("unresolved:"):
                    obj.trigger = TriggerInfo(
                        table=dependency,
                        timing=metadata["timing"],
                        events=metadata["events"],
                        update_columns=metadata["update_columns"],
                        for_each_row=metadata["for_each_row"],
                    )
        # Store the resolved canonical dependencies on the IR object.
        obj.depends_on = sorted(dependencies)
        found = {d: resolver.notes[d] for d in dependencies if d in resolver.notes}
        found |= {d: ("synonym", synonyms[d], "") for d in dependencies if d in synonyms and d not in found}
        if found:
            notes[obj.object_id] = found
    return notes


ORACLE_FEATURE_PATTERNS = {
    "NVL": r"\bNVL\s*\(",
    "DECODE": r"\bDECODE\s*\(",
    "ROWNUM": r"\bROWNUM\b",
    "SYSDATE": r"\bSYSDATE\b",
    "CONNECT_BY": r"\bCONNECT\s+BY\b",
    "START_WITH": r"\bSTART\s+WITH\b",
    "SYS_CONNECT_BY_PATH": r"\bSYS_CONNECT_BY_PATH\s*\(",
    "SEQUENCE_NEXTVAL": r"\b[\w$#]+\.NEXTVAL\b",
    "SEQUENCE_CURRVAL": r"\b[\w$#]+\.CURRVAL\b",
    "DUAL": r"\bFROM\s+DUAL\b",
    "PRAGMA": r"\bPRAGMA\b",
    "EXCEPTION": r"\bEXCEPTION\b",
    "BULK_COLLECT": r"\bBULK\s+COLLECT\b",
    "FORALL": r"\bFORALL\b",
    "AUTONOMOUS_TRANSACTION": r"\bAUTONOMOUS_TRANSACTION\b",
}


def extract_oracle_features(source: str) -> list[str]:
    """Identify Oracle-specific SQL and PL/SQL constructs."""

    features = []

    for feature, pattern in ORACLE_FEATURE_PATTERNS.items():
        if re.search(pattern, source, re.IGNORECASE):
            features.append(feature)

    return sorted(features)

class PackageBodyError(ValueError):
    """A package body in which PixelVyne cannot tell where a routine ends.

    Leaving the routine out would hide it, and guessing its end would cut or join code, so the
    upload is refused, naming the package, the routine and the place."""

    def __init__(self, routine: str, start: int, problem: str):
        self.routine, self.start, self.problem = routine, start, problem
        super().__init__(f"cannot tell where {routine} ends: {problem}")


_PACKAGE_BODY = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:EDITIONABLE|NONEDITIONABLE)\s+)?PACKAGE\s+BODY\b", re.IGNORECASE)
_BODY_TOKEN = re.compile(r'"[^"]*"|[\w$#]+|=>|:=|<<|>>|\.\.|\{\{|[^\w\s]')
#: Conditional compilation: the directives go, the code of every branch stays.
_DIRECTIVE = re.compile(r"\$(?:IF|ELSIF)(?![\w$#]).{0,500}?\$THEN(?![\w$#])|\$ERROR(?![\w$#]).{0,500}?\$END(?![\w$#])"
                        r"|\$(?:ELSE|END)(?![\w$#])", re.I | re.S)
_ROUTINE = ("FUNCTION", "PROCEDURE")
_MAX_NESTED_ROUTINES = 50


#: CREATE at the start of a statement. PL/SQL has no such statement, so inside a unit a "/" is missing.
_CREATE_STATEMENT = re.compile(
    r"(?:^[ \t]*|;\s*)(CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:EDITIONABLE|NONEDITIONABLE)\s+)?"
    r"(?:PACKAGE\s+(BODY\s+)?)?((?:\"[^\"]*\"|[\w$#]+)(?:\s*\.\s*(?:\"[^\"]*\"|[\w$#]+))?))", re.I | re.M)


def _hidden_create(statement: str, earlier: set[bool]) -> int | None:
    """Offset of a CREATE hidden in a function, procedure or package statement, or None. Its object would
    be lost. One package specification and one body with the same name may share a statement.

    ``earlier`` collects what the package has so far (False: specification, True: body), over all its
    statements: a second one is hidden too."""
    try:
        masked = mask_oracle(statement, keep_positions=True)
    except ValueError:
        masked = statement
    seen: set[tuple] = set()
    for create in _CREATE_STATEMENT.finditer(masked):
        package = re.search(r"\sPACKAGE\s", create.group(1), re.I)
        name = tuple(oracle_canonical(part) for part in split_reference(create.group(3)))
        unit = (bool(create.group(2)), name) if package else None
        if seen and (unit is None or unit in seen or not any(other[1] == name for other in seen if other)):
            return create.start(1)
        if unit is not None:
            if unit[0] in earlier:
                return create.start(1)
            earlier.add(unit[0])
        seen.add(unit or ("other", create.start(1)))
    return None


class _BodyReader:
    """Reads the structure of one package body, comments and strings masked: which routines it
    implements and where each one ends. One pass over the words; layout does not matter.

    Every word up to the package's own END is accounted for. Anything that does not fit raises
    PackageBodyError, so a routine is never lost, cut short or joined with the next one silently."""

    def __init__(self, masked: str):
        self._check_branches(masked)
        masked = _DIRECTIVE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), masked)
        self.tokens = list(_BODY_TOKEN.finditer(masked))
        self.words = [m.group() if m.group().startswith('"') else m.group().upper() for m in self.tokens]
        left = next((m for m, w in zip(self.tokens, self.words) if w in ("$IF", "$ELSIF", "$THEN", "$ERROR")), None)
        if left:
            raise PackageBodyError("a routine", left.start(), "a $IF or $ERROR directive cannot be read")

    @staticmethod
    def _check_branches(masked: str) -> None:
        """Every $IF branch must close what it opens: only one branch is compiled, but all are read."""
        levels: list[list[str]] = []                                 # blocks open in each enclosing branch
        position = 0
        for directive in _DIRECTIVE.finditer(masked):
            kind = directive.group().split()[0].upper()
            if levels:
                words = [w.upper() for w in _BODY_TOKEN.findall(masked[position:directive.start()])]
                k, open_blocks = 0, levels[-1]
                while k < len(words):
                    if words[k] in ("BEGIN", "CASE", "IF", "LOOP") and (
                            _BodyReader._opens(words, k) or k == len(words) - 1):    # LOOP may end the text
                        open_blocks.append(words[k])
                    elif words[k] == "END" and words[k - 1:k] != ["."]:
                        closed = open_blocks.pop() if open_blocks else ""
                        if not closed:
                            break
                        k += closed != "BEGIN" and words[k + 1:k + 2] == [closed]
                    k += 1
                if k < len(words) or open_blocks and not kind.startswith("$IF"):
                    raise PackageBodyError("a routine", directive.start(),
                                           "a $IF branch does not close the blocks it opens")
            if kind.startswith("$IF"):
                levels.append([])
            elif kind.startswith("$END") and levels:
                levels.pop()
            position = directive.end()

    def word(self, i: int) -> str:
        return self.words[i] if 0 <= i < len(self.words) else ""

    def fail(self, routine: int, problem: str):
        named = self.word(routine) in _ROUTINE and routine + 1 < len(self.tokens)
        raise PackageBodyError(f"{self.words[routine].lower()} {self.tokens[routine + 1].group()}" if named
                               else "a routine", self.tokens[min(routine, len(self.tokens) - 1)].start(), problem)

    def after_semicolon(self, i: int) -> int:
        """The first word after a declaration's semicolon (one inside brackets does not count)."""
        first, depth = i, 0
        while i < len(self.words):
            word = self.words[i]
            depth += (word == "(") - (word == ")")
            if word == "{{":
                self.fail(first, "it holds code in another language")
            if word in _ROUTINE and i > first and re.match(r'["\w]', self.word(i + 1)):
                self.fail(i, "it is declared inside another declaration")
            i += 1
            if word == ";" and depth <= 0:
                return i
        self.fail(first, "a declaration before it has no semicolon")

    def is_call_specification(self, i: int) -> bool:
        """AS LANGUAGE JAVA|C ..., AS EXTERNAL ... or AS MLE ...; not a variable of that name."""
        word, following = self.word(i), self.word(i + 1)
        return (word == "LANGUAGE" and following in ("JAVA", "C", "JAVASCRIPT", "PYTHON")
                or word == "EXTERNAL" and following in ("LANGUAGE", "NAME", "LIBRARY", "AGENT", "WITH", "PARAMETERS", ";")
                or word == "MLE" and following in ("MODULE", "LANGUAGE", "SIGNATURE"))

    def routine(self, first: int, nested: int = 0) -> tuple[int, bool]:
        """(index after the routine's last semicolon, implemented?) for the one starting at ``first``.
        A forward declaration (no IS, AS or USING) is not an implementation."""
        if nested > _MAX_NESTED_ROUTINES:
            self.fail(first, f"routines are nested more than {_MAX_NESTED_ROUTINES} deep")
        i, depth, elsewhere = first + 2, 0, False
        while depth > 0 or self.word(i) not in ("IS", "AS", ";"):
            if i >= len(self.words):
                self.fail(first, "its heading never ends")
            depth += (self.words[i] == "(") - (self.words[i] == ")")
            elsewhere |= self.words[i] == "USING"                    # PIPELINED | AGGREGATE USING a type
            i += 1
        if self.words[i] == ";":
            return i + 1, elsewhere
        i += 1
        if self.is_call_specification(i):                            # no block of its own
            return self.after_semicolon(i), True
        while self.word(i) != "BEGIN":                               # declarations, local routines included
            if i >= len(self.words) or self.words[i] == "END":
                self.fail(first, "it has no BEGIN")
            i = self.routine(i, nested + 1)[0] if self.words[i] in _ROUTINE else self.after_semicolon(i)
        return self.block_end(first, i, self.tokens[first + 1].group()), True

    def opens(self, i: int) -> bool:
        return self._opens(self.words, i)

    @staticmethod
    def _opens(words: list[str], i: int) -> bool:
        """Does this word open something that an END closes? LOOP is also a legal name."""
        word, before, after = words[i], words[i - 1] if i else "", words[i + 1] if i + 1 < len(words) else ""
        if before in (".", "%") or after == "=>":
            return False
        if word == "LOOP":
            return before not in (",", "(", "EXIT", "CONTINUE", "IF") and (after == "<<" or bool(re.match(r'["\w]', after)))
        return word in ("BEGIN", "CASE", "IF")

    def block_end(self, first: int, i: int, name: str) -> int:
        """Index after the semicolon of the block whose BEGIN is word ``i``, closed by END [name]."""
        open_blocks: list[str] = []
        while i < len(self.words):
            if self.opens(i):
                open_blocks.append(self.words[i])
            elif self.words[i] == "END" and self.word(i - 1) != ".":
                closed = open_blocks.pop()
                if not open_blocks:
                    break
                if self.word(i + 1) == closed and closed != "BEGIN":
                    i += 1                                           # END IF, END LOOP, END CASE
                elif closed in ("IF", "LOOP"):                       # CASE may also end an expression
                    self.fail(first, f"its {closed} is closed by another kind of END")
            i += 1
        else:
            self.fail(first, "its BEGIN has no matching END")
        return self.closing_name(first, i + 1, name)

    def closing_name(self, first: int, i: int, name: str) -> int:
        if self.word(i) != ";":
            if oracle_canonical(self.tokens[i].group() if i < len(self.tokens) else "") != oracle_canonical(name):
                self.fail(first, "the END that closes it is followed by something other than its name")
            i += 1
        if self.word(i) != ";":
            self.fail(first, "the END that closes it has no semicolon")
        return i + 1

    def members(self) -> list[tuple[int, int]]:
        """(first, last) token of every routine the body implements, in order."""
        i = 0
        while i < len(self.words) and self.words[i] not in ("IS", "AS"):
            i += 1
        name, last = self.tokens[i - 1].group() if i else "", i
        i += 1
        found = []
        while self.word(i) not in ("BEGIN", "END", ""):              # initialisation, or the end
            last = i
            if self.words[i] in _ROUTINE and i + 1 < len(self.words):
                i, implemented = self.routine(last)
                if implemented:
                    found.append((last, i - 1))
            else:
                i = self.after_semicolon(i)
        if self.word(i) == "BEGIN":
            i = self.block_end(last, i, name)
        elif self.word(i) == "END":
            i = self.closing_name(last, i + 1, name)
        else:
            self.fail(last, "the package body has no END")
        while self.word(i) not in ("", "/", "CREATE") and self.words[i] not in _ROUTINE:     # GRANT, COMMIT ...
            i += 1
        if self.word(i) in _ROUTINE:
            self.fail(last, "a routine follows the END that closes the package body")
        return found


def extract_package_members(
    source: str,
) -> list[dict]:
    """Extract implemented functions and procedures from a package body.

    Each returned member contains its kind, name and complete source block.
    Package specifications are intentionally not used: implementations in
    the body are the source of truth for member IR objects.

    A routine ends at the END that closes its block, named or not, on any line. One declared
    inside another routine is part of that routine, not a member. Raises PackageBodyError when
    the structure of the body cannot be read: a routine is never left out silently.
    """
    try:
        masked = mask_oracle(source, keep_positions=True)
    except ValueError:
        masked = source                     # an unclosed string or comment: read as written
    body_match = _PACKAGE_BODY.search(masked)
    if not body_match:
        return []
    offset = body_match.start()
    source = source[offset:]
    try:
        reader = _BodyReader(masked[offset:])
        spans = reader.members()
    except PackageBodyError as exc:
        raise PackageBodyError(exc.routine, offset + exc.start, exc.problem) from None

    members = []
    for first, last in spans:
        start = reader.tokens[first].start()
        line_start = source.rfind("\n", 0, start) + 1
        if not source[line_start:start].strip(" \t"):
            start = line_start              # the indentation belongs to the member
        token = reader.tokens[first + 1].group()
        members.append(
            {
                "kind": reader.words[first],
                "name": normalize_name(token),
                "declared": oracle_canonical(token),
                "source": source[start:reader.tokens[last].end()],
                # Offset of the member in the source passed in (for line numbers).
                "start": offset + start,
            }
        )
    return members

# ---------------------------------------------------------------------------
# 8. Main parser
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SourceLocation:
    """Where an object's definition starts: file and 1-based line."""

    file: str
    line: int


@dataclass(frozen=True)
class DuplicateDefinition:
    """One object defined more than once (G1)."""

    object_id: str
    places: tuple[SourceLocation, ...]   # sorted by file, then line
    identical: bool                      # every definition has the same text


class DuplicateDefinitionError(ValueError):
    """The upload defines the same object more than once.

    Which definition is meant cannot be guessed safely, so nothing is parsed.
    Every duplicate is listed, sorted, so the message is the same whatever the
    upload order. One package spec plus one package body is not a duplicate.
    """

    def __init__(self, duplicates: list[DuplicateDefinition]):
        self.duplicates = sorted(duplicates, key=lambda d: d.object_id)
        lines = ["Duplicate definitions: each object must be defined once."]
        for dup in self.duplicates:
            places = "; ".join(f"{p.file} line {p.line}" for p in dup.places)
            same = " (identical)" if dup.identical else ""
            lines.append(f"  {dup.object_id} is defined in {len(dup.places)} places: {places}{same}")
        lines.append("Remove the extra definitions and run again.")
        super().__init__("\n".join(lines))


@dataclass(frozen=True)
class SchemaSpelling:
    schema: str                    # as declared: HR (unquoted) or "Hr" (quoted)
    place: SourceLocation | None   # its first CREATE; None for the upload schema itself (ORACLE_USER)

    def __str__(self) -> str:
        if self.place is None:
            return f"{self.schema} (the upload schema)"
        return f"{self.schema} ({self.place.file} line {self.place.line})"


class AmbiguousSchemaError(ValueError):
    """The upload names one schema in ways PixelVyne cannot tell apart (multi-schema uploads, 16 Dec).

    Object ids fold a schema name to lower case, so HR and "Hr" (or LEGACY and "legacy"), which are
    different schemas to Oracle, would become one schema here, and their objects could be mixed up.
    PixelVyne refuses the upload instead of guessing which is which. A schema name that cannot be an
    object id at all ("my schema") is refused the same way.
    """

    def __init__(self, groups: dict[str, list[SchemaSpelling]], unusable: list[SchemaSpelling]):
        self.groups, self.unusable = groups, unusable
        lines = ["Schemas PixelVyne cannot tell apart:"]
        for folded, spellings in sorted(groups.items()):
            lines.append(f"  {'; '.join(map(str, spellings))} all become schema {folded}")
        for spelling in unusable:
            lines.append(f"  {spelling} is not a schema name PixelVyne supports")
        lines.append("Upload them separately, or use one spelling per schema.")
        super().__init__("\n".join(lines))


@dataclass(frozen=True)
class ParseResult:
    """The parser's output: IR objects plus where each one starts.

    ``declared_names`` maps object_id -> the Oracle name as declared (EMPLOYEES for an
    unquoted employees, Employees for "Employees"); object ids are lower-case by contract,
    so this is where the quoting survives (PR 1 v11). See NameResolver.
    """

    objects: list[IRObject]
    locations: dict[str, SourceLocation] = field(default_factory=dict)  # object_id -> start
    declared_names: dict[str, str] = field(default_factory=dict)
    #: schema as in object ids -> as declared (HR for unquoted hr; "Hr" -> Hr). Several per upload.
    declared_schemas: dict[str, str] = field(default_factory=dict)
    #: object_id -> {unresolved id: (why, as written, detail)}: references an id cannot describe, so readiness
    #: says what they really are. why = "quoted_schema" ("Legacy".t, F1), "schema_or_package" (a name that
    #: is both), "synonym" (a CREATE SYNONYM of the upload, not followed; detail empty, written = its target),
    #: or "other_spelling" (emp where the upload declares "Emp"; detail = the declared spelling).
    reference_notes: dict[str, dict[str, tuple[str, str, str]]] = field(default_factory=dict)
    #: triggers the upload disables and enables again (OC-35): readiness says that this is assumed to have run.
    reenabled_triggers: frozenset[str] = frozenset()
    #: joined_words of every file: the words that are two words in the upload.
    joined_words: frozenset[str] = frozenset()
    #: what the files hold and the parser did not read, in file order.
    unread: tuple[UnreadStatement, ...] = ()


@dataclass(frozen=True)
class UnreadStatement:
    """A statement of the upload that became no object, or did so only ``partly``. ``what``: its kind in words
    (ALTER TABLE); ``names``: the name it is about, as written; ``text``: its first line without strings, rows
    or passwords; ``lines``: where it starts, several for the grants, comments and rows of one table;
    ``dash``: a SQL*Plus command that ends
    in a dash, with a statement or comment on the next line, which is read; ``skipped``: the same with other text,
    which is not read; ``code``: all of it, as SourceStatement.code. It can hold a password: never show it."""

    file: str
    lines: tuple[int, ...]
    what: str
    names: tuple[str, ...]
    text: str
    partly: bool = False
    dash: bool = False
    skipped: bool = False
    code: str = field(default="", repr=False)


#: Listed once for each table, with every line: an upload can hold thousands.
_COUNTED = re.compile(r"(?:INSERT|UPDATE|DELETE|MERGE|SELECT|GRANT|REVOKE|CALL|EXECUTE|EXEC|COMMENT ON .*)\Z")


def _unread_statements(filename: str, statements: list[SourceStatement],
                       read: dict[tuple[int, str, str], int]) -> tuple[list[UnreadStatement], list[str], list[dict]]:
    """(the statements that are no object of the parser, why the upload must be refused, package halves).

    ``read``: (line, kind, name) of each CREATE it found -> the last line it took for that object. Refused is what
    leaves open where a statement ends, or would lose an object: a warning beside a result that passes is not
    enough there. A package's specification and body may share a statement; the second is a half."""
    found: dict[object, UnreadStatement] = {}
    refused: list[str] = []
    halves: list[dict] = []
    second: SourceStatement | None = None                    # the last statement, if it is the second half
    for number, statement in enumerate(statements):
        match = CREATE_PATTERN.match(statement.code.lstrip()) if statement.command is None else None
        if match and statement.behind and statement.behind is not second and _other_half(statement.behind, match):
            second = statement
            halves.append({"kind": get_object_kind(match), "name": match.group("name"), "schema": match.group("schema"),
                           "line": statement.line})
            continue
        place = f"{filename} line {statement.line}: "
        if statement.behind and not _harmless_after_package(statement):
            what, before = "another CREATE" if match else described(statement)[0], _unit_name(statement.behind)
            missing = 'a "/" on a line of its own' if needs_slash(statement.behind) else 'a ";"'
            refused.append(f"{place}{what} follows {before} without {missing} between them, so "
                           + ("an object would be lost" if match else f"it is not clear where {before} ends"))
            continue
        if statement.unclosed:
            refused.append(f"{place}{described(statement)[0]}: a string, quoted name or comment in it is never closed, "
                           "so it is not clear what the rest of the file holds")
            continue
        # taken out, so that a second CREATE of the same name on the line is not covered by the first
        end = read.pop((statement.line, get_object_kind(match), oracle_canonical(match.group("name"))), None) if match else None
        partly = end is not None and end < statement.end
        if end is not None and not partly:
            continue
        # not if the parser took it under another name: a comment behind the name joins it to the next word (#60)
        if match and end is None and not any(at[:2] == (statement.line, get_object_kind(match)) for at in read):
            refused.append(f"{place}PixelVyne cannot read {_unit_name(statement)} as a statement of its own, so an object "
                           "would be lost. Start each statement on a new line, with no comment in its first words")
            continue
        what, names, text = described(statement)
        if match:                                                    # an object read only in part: its own name
            names = tuple(n for n in (match.group("schema"), match.group("name")) if n)
        key = (what, names) if _COUNTED.match(what) and not (statement.dash or statement.skipped) else number
        if key in found:
            found[key] = replace(found[key], lines=(*found[key].lines, statement.line))
        else:
            found[key] = UnreadStatement(filename, (statement.line,), what, names, text, partly, statement.dash,
                                         statement.skipped, statement.code)
    return list(found.values()), refused, halves


def _harmless_after_package(statement: SourceStatement) -> bool:
    """A grant, COMMIT or SHOW ERRORS behind a package: it can be no part of the package and changes no object, so
    a warning is enough. What follows it is still checked against the package."""
    before = CREATE_PATTERN.match(statement.behind.code.lstrip())
    return bool(before and get_object_kind(before).startswith("PACKAGE") and changes_no_object(statement))


def _unit_name(statement: SourceStatement) -> str:
    """``function f``, or the kind of a statement PixelVyne does not read."""
    match = CREATE_PATTERN.match(statement.code.lstrip())
    return f"{get_object_kind(match).lower()} {oracle_canonical(match.group('name')).lower()}" if match else described(statement)[0]


def _other_half(statement: SourceStatement, match: re.Match) -> bool:
    """Is one the specification and the other the body of the same package?"""
    before = CREATE_PATTERN.match(statement.code.lstrip())
    if not before or {get_object_kind(before), get_object_kind(match)} != {"PACKAGE", "PACKAGE BODY"}:
        return False
    return [oracle_canonical(m.group("name")) for m in (before, match)].count(oracle_canonical(match.group("name"))) == 2 \
        and _schema_of(before.group("schema")) == _schema_of(match.group("schema"))


def _schema_of(written: str | None) -> str:
    return UPLOAD_SCHEMA if written is None else oracle_canonical(written)


def _line_at(text: str, index: int, first_line: int) -> int:
    return first_line + text.count("\n", 0, index)


def _find_duplicates(discovered: list[dict]) -> list[DuplicateDefinition]:
    """Definitions sharing (type, name, spec-or-body), across files or within one."""
    groups: dict[tuple[str, str, str, str], list[dict]] = defaultdict(list)
    for item in discovered:
        groups[(TYPE_MAP[item["kind"]].value, item["schema_id"], item["name"], item["kind"])].append(item)
    duplicates = []
    for (object_type, schema, name, _), items in groups.items():
        if len(items) < 2:
            continue
        texts = {re.sub(r"\s+", " ", item["source"]).strip() for item in items}
        duplicates.append(
            DuplicateDefinition(
                object_id=make_object_id(object_type, name, schema=schema),
                places=tuple(sorted((SourceLocation(i["filename"], i["line"]) for i in items),
                                    key=lambda p: (p.file, p.line))),
                identical=len(texts) == 1,
            )
        )
    return duplicates


def parse_sources(sources: dict[str, str]) -> list[IRObject]:
    """Parse multiple Oracle source files into a list of IR objects."""

    return parse_sources_detailed(sources).objects


def parse_sources_detailed(sources: dict[str, str]) -> ParseResult:
    """parse_sources, plus each object's starting file and line.

    An upload may hold several schemas: each object keeps the schema its CREATE names (the upload
    schema when it names none). Raises AmbiguousSchemaError when two spellings of a schema fold to
    one (HR and "Hr"), and DuplicateDefinitionError when an object is defined more than once in
    one schema (legacy.employees and hr.employees are two objects). Raises MigrationInputError when it is not clear
    where a statement ends, or an object would be lost for that reason (_unread_statements).
    """

    discovered: list[dict] = []
    loose: list[tuple[str, str]] = []                # (place, text) of each statement that is no object
    for filename, content in sources.items():
        if has_stand_in(content):
            raise MigrationInputError(f"{filename}: names like unsupported_name_... are PixelVyne's own")
    spellings: dict[str, SchemaSpelling] = {}       # canonical schema -> first CREATE naming it
    unusable: list[SchemaSpelling] = []
    unread: list[UnreadStatement] = []
    refused: list[str] = []
    halves: list[dict] = []

    # First pass: discover object declarations.
    for filename, content in sources.items():
        statements, content = scan(content)      # without the SQL*Plus commands, which are no SQL
        cleaned = remove_comments(content)
        read: dict[tuple[int, str, str], int] = {}

        for statement, first_line in split_statements_with_lines(cleaned):
            match = CREATE_PATTERN.search(statement)
            if not match:
                loose.append((f"{filename} line {first_line}", statement))
                continue

            kind = get_object_kind(match)
            # A table, view or sequence can have a name no id can hold; a routine, trigger or package cannot.
            named = object_name if kind in {"TABLE", "VIEW", "SEQUENCE"} else normalize_name
            name = named(match.group("name"))
            line = _line_at(statement, match.start(), first_line)
            if match.group("guard") and kind.startswith("PACKAGE"):
                # stricter than for the other kinds until a package made this way was compared with Oracle
                refused.append(f"{filename} line {line}: PixelVyne cannot read CREATE {kind} IF NOT EXISTS yet. Remove "
                               "IF NOT EXISTS from the statement and upload the file again")

            written = match.group("schema")
            canonical = oracle_canonical(written) if written is not None else UPLOAD_SCHEMA
            spelling = SchemaSpelling(written.strip() if written is not None else DEFAULT_SCHEMA.upper(),
                                      SourceLocation(filename, line))
            try:
                schema_id = normalize_name(written) if written is not None else DEFAULT_SCHEMA
            except ValueError:
                unusable.append(spelling)
                continue
            spellings.setdefault(canonical, spelling)
            read[line, kind, oracle_canonical(match.group("name"))] = first_line + statement.count("\n")

            discovered.append(
                {
                    "schema": canonical,
                    "schema_id": schema_id,
                    "name": name,
                    "declared": oracle_canonical(match.group("name")),
                    "kind": kind,
                    "source": _plain_head(statement, match).strip(),
                    "filename": filename,
                    "line": line,
                }
            )

        listed, unclear, second = _unread_statements(filename, statements, read)
        unread += listed
        refused += unclear
        halves += [{"kind": h["kind"], "schema_id": normalize_name(h["schema"] or DEFAULT_SCHEMA), "name": normalize_name(h["name"]),
                    "source": "", "filename": filename, "line": h["line"]} for h in second]

    folded: dict[str, list[SchemaSpelling]] = defaultdict(list)
    for canonical, spelling in spellings.items():
        folded[normalize_name(f'"{canonical}"')].append(spelling)
    if UPLOAD_SCHEMA not in spellings and DEFAULT_SCHEMA in folded:
        # "legacy".t with no unqualified object: still not the upload schema LEGACY, whose name it takes
        folded[DEFAULT_SCHEMA].insert(0, SchemaSpelling(UPLOAD_SCHEMA, None))
    ambiguous = {k: sorted(v, key=lambda s: (s.place is not None, s.place.file if s.place else "",
                                             s.place.line if s.place else 0))
                 for k, v in folded.items() if len(v) > 1}
    if ambiguous or unusable:
        raise AmbiguousSchemaError(ambiguous, unusable)
    declared_schemas = {normalize_name(f'"{canonical}"'): canonical for canonical in spellings}

    duplicates = _find_duplicates(discovered)
    if duplicates:
        raise DuplicateDefinitionError(duplicates)
    refused += [f"{twice.places[-1].file} line {twice.places[-1].line}: another CREATE defines {twice.object_id} a "
                "second time" for twice in _find_duplicates(discovered + halves)]

    known_objects = {item["name"] for item in discovered}

    # Merge package specification and package body into one IR object.
    merged: dict[tuple[str, str], dict] = {}

    for item in discovered:
        name = item["name"]
        kind = item["kind"]
        object_type = TYPE_MAP[kind]
        key = (object_type.value, item["schema_id"], name)

        if key not in merged:
            merged[key] = {
                **item,
                "kind": kind,
                "source_parts": [item["source"]],
                "part_places": [(item["filename"], item["line"])],
                "filename": item["filename"],
            }
        else:
            merged[key]["source_parts"].append(item["source"])
            merged[key]["part_places"].append((item["filename"], item["line"]))

    created = {key: tuple(item["source_parts"]) for key, item in merged.items()}        # before the ALTER TABLEs join them
    unread = _without(unread, _add_constraints(sources, merged))

    objects: list[IRObject] = []
    units: list[unsupported_names.Unit] = []
    locations: dict[str, SourceLocation] = {}
    declared_names: dict[str, str] = {}

    # Second pass: extract metadata and construct IR.
    for key, item in merged.items():
        name = item["name"]
        kind = item["kind"]
        object_type = TYPE_MAP[kind]
        source = "\n\n".join(item["source_parts"])

        try:
            reads, writes = extract_table_references(source)
        except UnsupportedTableName as exc:      # the members of a package are inside its source
            place = _member_location(item, exc.offset)
            object_id = make_object_id(object_type.value, name, schema=item["schema_id"])
            raise UnsupportedTableName(
                exc.offset, f"{place.file} line {place.line}: a FROM list in {object_id}") from None

        # For CREATE TABLE foreign keys, capture referenced tables too, schema kept
        # (REFERENCES hr.departments is hr.departments, not hr; v11).
        if kind == "TABLE":
            reads += [_normalized(split_reference(r)) for r in _foreign_key_references(source)]

        reads = sorted(set(reads))
        writes = sorted(set(writes))

        dependencies = extract_dependencies(
            source=source,
            known_objects=known_objects,
            current_object=name,
        )

        # A package body may refer to its package specification.
        # That is the same logical IR object, so remove self-dependency.
        dependencies = [dep for dep in dependencies if dep != name]

        object_id = make_object_id(
            object_type.value,
            name,
            schema=item["schema_id"],
        )
        locations[object_id] = SourceLocation(item["filename"], item["line"])
        declared_names[object_id] = item["declared"]
        unit_members = []
        objects.append(
            IRObject(
                object_id=object_id,
                name=name,
                type=object_type,
                package=None,
                params=extract_params(source, kind),
                return_type=extract_return_type(source, kind),
                reads_tables=reads,
                writes_tables=writes,
                depends_on=dependencies,
                business_rules=[],
                source_code=source,
                source_file=item["filename"],
                oracle_features=extract_oracle_features(source),
            )
        )
        if kind in {"PACKAGE", "PACKAGE BODY", "FUNCTION", "PROCEDURE"}:
            earlier: set[bool] = set()
            for part, (filename, first_line) in zip(item["source_parts"], item["part_places"], strict=True):
                hidden = _hidden_create(part, earlier)
                if hidden is not None:
                    raise MigrationInputError(
                        f"{filename} line {_line_at(part, hidden, first_line)}: another CREATE follows {kind.lower()} {name} "
                        'without a "/" on a line of its own between them, or defines it a second time, so an object would '
                        "be lost. Nothing was migrated.")
            # Extract implemented functions and procedures from package bodies.
        if kind in {"PACKAGE", "PACKAGE BODY"}:
            try:
                members = extract_package_members(source)
            except PackageBodyError as exc:
                place = _member_location(item, exc.start)
                raise MigrationInputError(f"{place.file} line {place.line}: PixelVyne cannot tell where {exc.routine} "
                                          f"ends in package {name}: {exc.problem}. Nothing was migrated.") from None
            for member in members:
                member_kind = member["kind"]
                member_name = member["name"]
                member_source = member["source"]

                member_type = TYPE_MAP[member_kind]
                member_reads, member_writes = extract_table_references(
                    member_source
                )

                member_id = make_object_id(
                    member_type.value,
                    member_name,
                    schema=item["schema_id"],
                    package=name,
                )
                unit_members.append((member_id, member["declared"], member["start"], member_source))
                member_place = _member_location(item, member["start"])
                if member_id not in locations:
                    locations[member_id] = member_place
                    declared_names[member_id] = member["declared"]
                objects.append(
                    IRObject(
                        object_id=member_id,
                        name=member_name,
                        type=member_type,
                        package=name,
                        params=extract_params(member_source, member_kind),
                        return_type=extract_return_type(
                            member_source, member_kind
                        ),
                        reads_tables=member_reads,
                        writes_tables=member_writes,
                        depends_on=[],
                        business_rules=[],
                        source_code=member_source,
                        source_file=item["filename"],
                        oracle_features=extract_oracle_features(
                            member_source
                        ),
                    )
                )
        units.append(unsupported_names.Unit(object_id, object_type.value, item["declared"],
                                            "\n\n".join(created[key]), created[key], tuple(unit_members)))

    check_unique_object_ids(
        (obj.object_id, f"{obj.name} in {obj.source_file}")
        for obj in objects
    )

    if refused:                    # last, so that what can be said more exactly is said first
        more = f"; and {len(refused) - 5} more" if len(refused) > 5 else ""
        raise MigrationInputError("; ".join(refused[:5]) + more + ". Nothing was migrated.")

    synonyms = _declared_synonyms(sources, {DEFAULT_SCHEMA, *declared_schemas})
    altered = _altered_tables(sources)
    for obj in objects:
        if obj.type == ObjectType.TABLE and (altered is None or obj.name in altered):
            obj.oracle_features = sorted({*obj.oracle_features, ALTERED_TABLE})
    reference_notes = resolve_object_dependencies(objects, declared_names, declared_schemas, synonyms)
    _stop_unsupported_names(objects, units, loose)

    # ENABLE / DISABLE statements (OC-35)
    states, reenabled = trigger_history(sources, [o.object_id for o in objects if o.type is ObjectType.TRIGGER])
    for obj in objects:
        if obj.type is ObjectType.TRIGGER:
            obj.source_code = with_state(obj.source_code, f'"{declared_names[obj.object_id]}"',
                                         states[obj.object_id])

    return ParseResult(
        objects=sorted(objects, key=lambda obj: (obj.type.value, obj.object_id)),
        locations=locations,
        declared_names=declared_names,
        declared_schemas=declared_schemas,
        reference_notes=reference_notes,
        reenabled_triggers=reenabled,
        joined_words=frozenset().union(*map(joined_words, sources.values())),
        unread=tuple(unread),
    )


def _stop_unsupported_names(objects: list[IRObject], units: list[unsupported_names.Unit],
                            loose: list[tuple[str, str]]) -> None:
    """When an object uses or declares a name no object id can hold, give every object that uses or reaches it the
    name's marker as a dependency: features sends those to a person."""
    used = {part for obj in objects for name in (obj.name, *obj.reads_tables, *obj.writes_tables, *obj.depends_on)
            if has_stand_in(name) for part in re.split(r"[.:]", name) if has_stand_in(part)}
    texts = [text for unit in units for text in unit.parts] + [text for _, text in loose]
    written = {text[1:-1] for source in texts for text in re.findall(r'"[^"]+"', source)
               if not unsupported_names.is_supported(text)}
    if not used and not written:
        return
    names = {name for name in written if unsupported_names.stand_in(name) in used}
    names |= unsupported_names.used_names(units, loose, create=CREATE_PATTERN, schema=DEFAULT_SCHEMA)
    if not names and not used:
        return
    if not {unsupported_names.stand_in(name) for name in names} >= used:
        raise unsupported_names.UnclearNameUse("the upload uses a name PixelVyne cannot handle (letters, digits, _, $ "
                                               "and # only), and it was not found again in the text")
    blocked = unsupported_names.find_blocked(units, loose, names, create=CREATE_PATTERN)
    for obj in objects:
        kept = {d for d in obj.depends_on if not (d.startswith("unresolved:") and has_stand_in(d))}
        markers = {unsupported_names.marker(name, DEFAULT_SCHEMA) for name in blocked.get(obj.object_id, ())}
        if not markers and (len(kept) < len(obj.depends_on) or has_stand_in(" ".join([obj.name, *kept]))):
            raise unsupported_names.UnclearNameUse(f"{obj.object_id} uses a name PixelVyne cannot handle (letters, "
                                                   "digits, _, $ and # only) in a way that was not found again")
        obj.depends_on = sorted(kept | markers)


def _add_constraints(sources: dict[str, str], merged: dict[tuple[str, str, str], dict]) -> list[tuple[str, int, str]]:
    """Adds each ALTER TABLE that gives an uploaded table a column or constraint, and each CREATE UNIQUE INDEX, to the table's
    own source, wherever in the upload it stands: they define the table as much as its CREATE TABLE does.

    Returns (file, line, first word) of what was read in full: every clause, for an uploaded table. A DROP INDEX is
    read when it names such a table's index: the table's own check judges it."""
    from app.migration.table_constraints import definitions, tables_meant, upload_statements

    tables = {(item["schema"], item["declared"]): item for item in merged.values() if item["kind"] == "TABLE"}
    if not tables:
        return []
    whole, indexes = [], set()
    for (filename, content), found in zip(sources.items(), definitions(sources.values()), strict=True):
        for statement, text in found:
            places = tables_meant(statement, tables)
            if places and statement.index:
                indexes.add(statement.index)
            if places and statement.complete:
                whole.append((filename, _line_at(content, statement.start, 1), statement.kind))
            for place in places:
                parts = tables[place]["source_parts"]
                if not parts[0].endswith(";"):
                    parts[0] += ";"
                parts.append(text)
                tables[place]["part_places"].append((filename, _line_at(content, statement.start, 1)))
    for (filename, content), made in zip(sources.items(), upload_statements(sources.values()), strict=True):
        whole += [(filename, _line_at(content, s.start, 1), s.kind) for s in made if s.kind == "drop" and s.index in indexes]
    return whole


def _without(unread: list[UnreadStatement], whole: list[tuple[str, int, str]]) -> list[UnreadStatement]:
    """``unread`` without the statements that _add_constraints read in full. Of several of one kind on a line, all or none."""
    kinds = {"ALTER TABLE": "alter", "CREATE UNIQUE INDEX": "index", "DROP INDEX": "drop"}
    places = [(u.file, u.lines[0], kinds.get(u.what)) for u in unread]
    return [u for u, place in zip(unread, places, strict=True) if u.partly or whole.count(place) < places.count(place)]


def _member_location(item: dict, start: int) -> SourceLocation:
    """File and line of a package member, from its offset in the merged package source."""
    offset = 0
    for part, (filename, first_line) in zip(item["source_parts"], item["part_places"], strict=True):
        end = offset + len(part)
        if start < end:
            return SourceLocation(filename, _line_at(part, start - offset, first_line))
        offset = end + 2  # the "\n\n" between parts
    raise ValueError("member offset outside the package source")  # pragma: no cover


def parse_file(filename: str, content: str) -> list[IRObject]:
    """Convenience wrapper for parsing a single SQL file."""

    return parse_sources({filename: content})


def summarize_objects(objects: Iterable[IRObject]) -> dict[str, int]:
    """Return the number of discovered objects grouped by type."""

    summary: dict[str, int] = defaultdict(int)

    for obj in objects:
        summary[obj.type.value] += 1

    return dict(sorted(summary.items()))
