"""Every statement of an uploaded file, whether or not the parser reads it (defect 6, 29 Dec).

The parser looks for the CREATE statements it knows and used to pass over the rest without a word. This
module lists what the file holds, on its own rules, so that oracle_parser can compare the two and readiness
can name whatever was not read. It decides nothing about what a statement means.

A statement ends where Oracle's own tools end it: SQL at a semicolon or a line with only ``/``, a PL/SQL unit
at a line with only ``/``. Two endings are taken although the tools need more, because the text after them is
certainly a new statement: a line that starts with CREATE, and in a PL/SQL unit a line after a semicolon that
starts with ALTER, GRANT and the like (reserved words, which start no PL/SQL statement), with INSERT and the
like outside every BEGIN ... END, or with anything once a routine's last block is closed (``_Blocks``). A SQL*Plus
command is one line, and only where a statement could start.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

#: Commands that show, format or end something and change no object. SET ROLE and SET CONSTRAINTS are SQL.
_HARMLESS = re.compile(
    r"(?:REM(?:ARK)?|PRO(?:MPT)?|SHO(?:W)?|SPO(?:OL)?|WHENEVER|EXIT|QUIT|COL(?:UMN)?|CL(?:EAR)?|TTI(?:TLE)?|BTI(?:TLE)?"
    r"|BRE(?:AK)?|COMP(?:UTE)?|PAU(?:SE)?|TIMI(?:NG)?|DESC(?:RIBE)?|SET(?!\s+(?:ROLE|CONSTRAINTS?|TRANSACTION)\b))"
    r"(?![\w$#])", re.IGNORECASE)
#: Commands that run something, or change what the text after them means.
_COMMAND = re.compile(
    r"(?P<word>@@?|!|(?:START|STA|DEFINE|DEF|UNDEFINE|UNDEF|ACCEPT|ACC|EXECUTE|EXEC|CONNECT|CONN|HOST|HO|VARIABLE|VAR|PRINT"
    r"|RUN|GET|COPY|PASSWORD|DISCONNECT|DISC|SAVE|STORE|EDIT|ED)(?![\w$#]))", re.IGNORECASE)
_REST_OF_COMMAND = re.compile(r"(?:[^\n]*-[ \t]*\n)*[^\n]*")
_GAP = re.compile(r"(?:\s+|--[^\n]*|/\*.*?\*/|;|/(?=[ \t\r]*(?:\n|\Z)))*", re.DOTALL)
_HARMLESS_SQL = re.compile(r"(?:COMMIT|ROLLBACK|SAVEPOINT|SET\s+TRANSACTION)(?![\w$#])", re.IGNORECASE)

_Q_CLOSE = {"[": "]", "{": "}", "(": ")", "<": ">"}
_TOKEN = re.compile(
    r"--[^\n]*"
    r"|/\*.*?(?:\*/|\Z)"
    r"|(?<![\w$#])[nN]?[qQ]'(?P<q>[^\s])"
    r"|'(?:''|[^'])*(?:'|\Z)"
    r"|\"[^\"]*(?:\"|\Z)"
    r"|(?P<slash>(?<=\n)[ \t]*/(?=[ \t\r]*(?:\n|\Z)))"
    r"|(?P<create>(?<=\n)[ \t]*CREATE(?=\s))"
    r"|(?P<end>;)", re.DOTALL | re.IGNORECASE)

_MODIFIERS = r"(?:OR\s+REPLACE\s+)?(?:(?:EDITIONABLE|NONEDITIONABLE)\s+)?"
_PLSQL = re.compile(
    rf"\s*(?:CREATE\s+{_MODIFIERS}(?:PACKAGE|FUNCTION|PROCEDURE|TRIGGER|TYPE\s+BODY|TYPE|LIBRARY)(?![\w$#])"
    rf"|CREATE\s+{_MODIFIERS}(?:AND\s+(?:RESOLVE|COMPILE)\s+)?(?:NOFORCE\s+)?JAVA(?![\w$#])"
    r"|DECLARE(?![\w$#])|BEGIN(?![\w$#])|<<)", re.IGNORECASE)
#: WITH FUNCTION in a query holds PL/SQL, so the tools end the query at a slash too.
_WITH_PLSQL = re.compile(r"(?<![\w$#])WITH\s+(?:FUNCTION|PROCEDURE)\s", re.IGNORECASE)
_NEW_STATEMENT = re.compile(
    r"\s*?\n[ \t]*(?:(?:ALTER|DROP|GRANT|REVOKE|TRUNCATE)\s+[\w\"]|COMMENT\s+ON\s)", re.IGNORECASE)
#: The same between two blocks, where PL/SQL allows declarations only.
_OUTSIDE_BLOCKS = re.compile(
    r"\s*?\n[ \t]*(?:(?:INSERT|UPDATE|DELETE|MERGE|SELECT|LOCK|DECLARE|COMMIT|ROLLBACK|SAVEPOINT)(?![\w$#])|<<|@)",
    re.IGNORECASE)
_ANYTHING = re.compile(r"\s*?\n\s*\S")
_HOLDS_ROUTINES = re.compile(rf"\s*CREATE\s+{_MODIFIERS}(?:PACKAGE|TYPE|LIBRARY|JAVA|AND|NOFORCE)(?![\w$#])", re.IGNORECASE)
_BLOCK_WORD = re.compile(
    r"\"[^\"]*\"|(?<![\w$#.])(?:(?P<skip>END\s+(?:IF|LOOP))|(?P<close>END(?:\s+CASE)?)|(?P<open>BEGIN|CASE)"
    r"|(?P<routine>FUNCTION|PROCEDURE)|(?P<compound>COMPOUND\s+TRIGGER))(?![\w$#])", re.IGNORECASE)
_BODY = re.compile(r"(?<![\w$#])(?:IS|AS)(?![\w$#])", re.IGNORECASE)
_LISTS_PRIVILEGES = re.compile(r"\s*(?:GRANT|REVOKE|AUDIT|NOAUDIT)(?![\w$#])", re.IGNORECASE)


@dataclass(frozen=True)
class SourceStatement:
    """``line`` and ``end``: its first and last line with code. ``code``: its text with every comment blank and
    each string's characters as x, offsets and lines unchanged. ``command``: the SQL*Plus word, if it is one.
    ``unclosed``: a string, quoted name or comment in it runs to the end of the file."""

    line: int
    end: int
    code: str
    command: str | None = None
    unclosed: bool = False


def _blank(text: str, keep: str = " ") -> str:
    return re.sub(r"[^\n]", keep, text)


def scan(text: str) -> tuple[list[SourceStatement], str]:
    """The statements, and ``text`` with the SQL*Plus commands blank (no line moves)."""
    found: list[SourceStatement] = []
    kept: list[str] = []
    line, counted = 1, 0                      # the line at offset ``counted``

    def line_at(offset: int) -> int:
        nonlocal line, counted
        line, counted = line + text.count("\n", counted, offset), offset
        return line

    at, size = 0, len(text)
    while True:
        start = _GAP.match(text, at).end()
        kept.append(text[at:start])
        if start >= size:
            return found, "".join(kept)
        harmless, command = _HARMLESS.match(text, start), _COMMAND.match(text, start)
        if harmless or command:
            at = _REST_OF_COMMAND.match(text, start).end()
            kept.append(_blank(text[start:at]))
            if command:
                first = line_at(start)
                found.append(SourceStatement(first, first, text[start:at], command.group("word").upper()))
            continue
        at, code, unclosed = _one(text, start)
        kept.append(text[start:at] if code.strip() else code)     # a comment that never ends is no code either
        if not _HARMLESS_SQL.match(code):
            first = line_at(start)
            found.append(SourceStatement(first, first + code.rstrip().count("\n"), code, unclosed=unclosed))


def source_statements(text: str) -> Iterator[SourceStatement]:
    return iter(scan(text)[0])


class _Blocks:
    """Where a PL/SQL unit stands, read one semicolon at a time. ``finished``: it closed as many outermost
    blocks as it holds routines (one declared ahead, ``FUNCTION g RETURN NUMBER;``, has no block)."""

    def __init__(self, head: str):
        self.depth = self.closed = 0
        self.routines = 0 if re.match(rf"\s*CREATE\s+{_MODIFIERS}(?:FUNCTION|PROCEDURE)\b", head, re.IGNORECASE) else 1
        self.many = bool(_HOLDS_ROUTINES.match(head))      # a package's own BEGIN may follow its routines

    def read(self, code: str) -> None:
        body = max((m.start() for m in _BODY.finditer(code)), default=-1)
        for word in _BLOCK_WORD.finditer(code):
            if word.group("open"):
                self.depth += 1
            elif word.group("close"):
                self.closed += self.depth == 1
                self.depth = max(self.depth - 1, 0)
            elif word.group("routine"):
                self.routines += body >= word.end()
            elif word.group("compound"):
                self.many = True

    def next_is_new(self, after: str) -> bool:
        if _NEW_STATEMENT.match(after):
            return True
        if self.depth:
            return False
        return bool((not self.many and self.closed >= self.routines and _ANYTHING.match(after))
                    or _OUTSIDE_BLOCKS.match(after))


def _one(text: str, start: int) -> tuple[int, str, bool]:
    """(end offset, masked code, unclosed) of the statement that starts at ``start``."""
    out: list[str] = []
    at, plsql, unclosed, size = start, None, False, len(text)
    blocks: _Blocks | None = None
    read = 0                                # the pieces of ``out`` that ``blocks`` has read
    while token := _TOKEN.search(text, at):
        out.append(text[at:token.start()])
        written, end = token.group(), token.end()
        if token.group("slash") and token.start() > start:
            return token.start(), "".join(out), unclosed
        if token.group("create"):
            if token.start() > start and not _LISTS_PRIVILEGES.match(text, start):
                return token.start(), "".join(out), unclosed
            out.append(written)
        elif token.group("end"):
            out.append(written)
            if plsql is None:
                head = "".join(out)
                blocks = _Blocks(head) if _PLSQL.match(head) else None
                plsql = blocks is not None or bool(_WITH_PLSQL.search(head))
            if not plsql:
                return end, "".join(out), unclosed
            after = _GAP_ONLY.match(text, end).end()
            following = _line_break_before(text, end, after) + text[after:after + 200]
            if blocks:
                blocks.read("".join(out[read:]))
                read = len(out)
            if blocks.next_is_new(following) if blocks else _NEW_STATEMENT.match(following):
                if not _SLASH_LINE.match(following):
                    return end, "".join(out), unclosed
        elif token.group("q"):
            close = _Q_CLOSE.get(token.group("q"), token.group("q")) + "'"
            stop = text.find(close, end)
            unclosed |= stop < 0
            end = size if stop < 0 else stop + 2
            out.append("'" + _blank(text[token.start() + 1:end - 1], "x") + "'")
        elif written[0] == "'":
            closed = len(written) > 1 and written[-1] == "'"
            unclosed |= not closed
            out.append("'" + _blank(written[1:-1] if closed else written[1:], "x") + ("'" if closed else ""))
        elif written[0] == '"':
            unclosed |= len(written) < 2 or written[-1] != '"'
            out.append(written)
        else:
            unclosed |= written.startswith("/*") and (len(written) < 4 or not written.endswith("*/"))
            out.append(_blank(written))
        at = end
    out.append(text[at:])
    return size, "".join(out), unclosed


_SLASH_LINE = re.compile(r"\s*/[ \t\r]*(?:\n|\Z)")
_GAP_ONLY = re.compile(r"(?:\s+|--[^\n]*|/\*.*?\*/)*", re.DOTALL)


def _line_break_before(text: str, start: int, end: int) -> str:
    return "\n" if "\n" in text[start:end] else ""


# ---------------------------------------------------------------- what a statement is, in words

_NAME = r'(?:"[^"]+"|[\w$#]+)'
_PATH = rf"{_NAME}(?:\s*\.\s*{_NAME})*"
_CREATED = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?(?P<kind>(?:PUBLIC\s+DATABASE\s+LINK|(?:SHARED\s+)?DATABASE\s+LINK"
    r"|MATERIALIZED\s+VIEW\s+LOG|MATERIALIZED\s+VIEW|MATERIALIZED\s+ZONEMAP|(?:GLOBAL|PRIVATE)\s+TEMPORARY\s+TABLE"
    r"|(?:SHARDED|DUPLICATED|IMMUTABLE|BLOCKCHAIN|IMMUTABLE\s+BLOCKCHAIN)\s+TABLE|(?:UNIQUE|BITMAP|MULTIVALUE)\s+INDEX"
    r"|PUBLIC\s+SYNONYM|EDITIONING\s+VIEW|TYPE\s+BODY|PACKAGE\s+BODY)(?![\w$#])|(?:(?:NON)?EDITIONABLE\s+)?[\w$#]+)",
    re.IGNORECASE)
_TWO_WORDS = re.compile(r"(?:ALTER|DROP|TRUNCATE|COMMENT\s+ON|SET)\s+(?:PUBLIC\s+|MATERIALIZED\s+|DATABASE\s+(?=LINK)"
                        r"|(?:PACKAGE|TYPE)\s+(?=BODY\b))?[\w$#]+", re.IGNORECASE)
_TARGETS = [re.compile(p, re.IGNORECASE) for p in (
    rf"(?:ALTER|DROP|TRUNCATE)\s+(?:TABLE|VIEW|SEQUENCE|TRIGGER|FUNCTION|PROCEDURE|PACKAGE(?:\s+BODY)?)\s+(?:IF\s+EXISTS\s+)?({_PATH})",
    rf"COMMENT\s+ON\s+[\w$#]+\s+({_PATH})",
    rf"(?:INSERT\s+INTO|MERGE\s+INTO|DELETE\s+FROM|DELETE(?!\s+FROM\b)|UPDATE|LOCK\s+TABLE)\s*({_PATH})",
    rf"CREATE\s+(?:OR\s+REPLACE\s+)?(?:PUBLIC\s+)?SYNONYM\s+{_PATH}\s+FOR\s+({_PATH})",
    rf"CREATE\s+(?:\w+\s+)?INDEX\s+{_PATH}\s+ON\s*({_PATH})",
    rf"CREATE\s+MATERIALIZED\s+VIEW\s+LOG\s+ON\s*({_PATH})",
    rf"(?:GRANT|REVOKE)\s[^;]*?\sON\s*({_PATH})",
)]
#: Where the part of a statement that can hold a password or a row of data starts.
_PRIVATE = re.compile(r"(?<![\w$#])(?:IDENTIFIED|VALUES|PASSWORD|USING\s*'|SET(?=\s+[\w$#\"]+\s*=)|SELECT|WHERE)(?![\w$#])",
                      re.IGNORECASE)
_ROWS = frozenset({"INSERT", "UPDATE", "DELETE", "MERGE"})


def described(statement: SourceStatement) -> tuple[str, tuple[str, ...], str]:
    """(what it is, the name it is about, its first line without strings, rows or passwords)."""
    if statement.command:
        return statement.command, (), statement.command
    code = statement.code.strip()
    if not code:                      # only a comment that never ends leaves nothing
        return "unclosed comment", (), "/*"
    if _PLSQL.match(code) and not re.match(r"CREATE\s", code, re.IGNORECASE):
        return "anonymous block", (), " ".join(code.splitlines()[0].split())[:200]
    if created := _CREATED.match(code):
        what = "CREATE " + created.group("kind")
    elif two := _TWO_WORDS.match(code):
        what = two.group()
    else:
        what = re.match(r"[\w$#]+|.", code).group()
    what = " ".join(what.upper().split())
    target = next((m.group(1) for p in _TARGETS if (m := p.match(code))), None)
    names = tuple(re.findall(_NAME, target)) if target else ()
    if what == "COMMENT ON COLUMN":
        names = names[:-1]
    first = code.splitlines()[0]
    if what in _ROWS or "IDENTIFIED" in code.upper():
        private = _PRIVATE.search(first)
        first = first[:private.start()] + "..." if private else first
    first = re.sub(r"'x*'?", lambda m: "'...'" if len(m.group()) > 2 else m.group(), first)
    return what, names, " ".join(first.split())[:200]
