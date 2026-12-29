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

``scan`` also gives the text without the SQL*Plus commands, for the parser. It takes a line out only where a file, a
slash or the semicolon of a SQL statement leaves no doubt that a new statement starts. Where only ``_Blocks`` says
that a PL/SQL unit is over, a command stays in the text and is listed: a declaration can look like one (``col``).

What follows a PL/SQL unit without a slash between them, or other SQL without a semicolon, says so (``behind``): to
Oracle's tools it is all one statement, and where the first one ends is only worked out here. oracle_parser refuses
such an upload.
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
#: These take the rest of the line as it is; after any other a semicolon ends the command.
_TAKES_THE_LINE = re.compile(r"REM|PRO|PAU|HO|!|@|STA", re.IGNORECASE)
_TO_SEMICOLON = re.compile(r"""(?:"[^"\n]*"|'[^'\n]*'|[^;\n])*""")
#: The start of a line that is a statement of its own, not the rest of a command.
_STATEMENT = re.compile(
    r"\s*(?:(?:CREATE|ALTER|DROP|TRUNCATE|COMMENT|GRANT|REVOKE|INSERT|UPDATE|DELETE|MERGE|SELECT|WITH|LOCK|CALL|BEGIN"
    r"|DECLARE|COMMIT|ROLLBACK|SAVEPOINT|RENAME|PURGE|ANALYZE|AUDIT|NOAUDIT|EXPLAIN|FLASHBACK|SET|EXEC(?:UTE)?|DEF(?:INE)?|CONN(?:ECT)?|START)"
    r"(?![\w$#])|@|<<)", re.IGNORECASE)
#: What the rest of a SHOW, SET or COLUMN command starts with: an option, a string, a number or a sign.
_OPTION = re.compile(
    r"\s*(?:(?:HEA(?:DING)?|FOR(?:MAT)?|JUS(?:TIFY)?|LIKE|NEW_V(?:ALUE)?|OLD_V(?:ALUE)?|NOPRI(?:NT)?|PRI(?:NT)?|NUL(?:L)?"
    r"|WRA(?:PPED)?|WOR(?:D_WRAPPED)?|TRU(?:NCATED)?|ALIAS|ENTMAP|FOLD_A(?:FTER)?|FOLD_B(?:EFORE)?|LE(?:FT)?|CE(?:NTER)?"
    r"|R(?:IGHT)?|SKIP|S|TAB|COL|BOLD|ON|OFF|OF|OUT|APPEND|REPLACE|PAGES(?:IZE)?|LIN(?:ESIZE)?|LONG|ECHO|FEED(?:BACK)?|VER(?:IFY)?"
    r"|TRIMS(?:POOL)?|SERVEROUT(?:PUT)?|MARKUP|HTML|HEAD|BODY|TABLE|SPOOL|PREFORMAT)(?![\w$#])|[^\w\s;/@!<\"])", re.IGNORECASE)
_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_GAP = re.compile(r"(?:[\s\ufeff]+|--[^\n]*|/\*.*?\*/|;|/(?=[ \t\r]*(?:\n|\Z)))*", re.DOTALL)
#: The end of a transaction, a line of its own or up to its semicolon.
_HARMLESS_SQL = re.compile(
    r"(?:COMMIT(?:[ \t]+WORK)?(?:[ \t]+(?:COMMENT[ \t]*'[^'\n]*'|WRITE(?:[ \t]+(?:WAIT|NOWAIT|IMMEDIATE|BATCH))*))?"
    r"|ROLLBACK(?:[ \t]+WORK)?(?:[ \t]+TO(?:[ \t]+SAVEPOINT)?[ \t]+[\w$#\"]+)?|SAVEPOINT[ \t]+[\w$#\"]+"
    r"|SET[ \t]+TRANSACTION[ \t][^;\n]*)[ \t\r]*(?:;|(?=--|/\*|\n|\Z))", re.IGNORECASE)

_Q_CLOSE = {"[": "]", "{": "}", "(": ")", "<": ">"}
_TOKEN = re.compile(
    r"--[^\n]*"
    r"|/\*.*?(?:\*/|\Z)"
    r"|(?<![\w$#])[nN]?[qQ]'(?P<q>[^\s])"
    r"|'(?:''|[^'])*(?:'|\Z)"
    r"|\"[^\"]*(?:\"|\Z)"
    r"|(?P<slash>(?<=\n)[ \t]*/(?=[ \t\r]*(?:\n|\Z)))"
    r"|(?P<create>(?<=\n)[ \t]*CREATE(?=\s)(?!\s+(?:ON\s|OR\s+(?!REPLACE\s))))"     # not AFTER CREATE ON SCHEMA
    r"|(?P<next>(?<=\n)[ \t]*(?:(?:ALTER|DROP|TRUNCATE)\s+(?:TABLE|VIEW|SEQUENCE|INDEX|TRIGGER|FUNCTION|PROCEDURE|PACKAGE|TYPE"
    r"|SYNONYM|USER|ROLE)\s+[\w\"]|ALTER\s+SESSION\s|(?:GRANT|REVOKE)\s+[\w\"]|COMMENT\s+ON\s|(?:INSERT|MERGE)\s+INTO\s"
    r"|DELETE\s+FROM\s|(?:COMMIT|ROLLBACK)\s*;"
    r"|(?P<bare>(?:BEGIN|DECLARE)\s|EXEC(?:UTE)?\s+[\w\"]|@)))"         # starts a statement, whatever SQL stands before it
    r"|(?P<may>(?<=\n)[ \t]*(?=(?:SELECT|WITH|UPDATE|DELETE|INSERT|RENAME|CALL|LOCK|PURGE|ANALYZE|AUDIT|NOAUDIT|EXPLAIN"
    r"|FLASHBACK|SAVEPOINT|COMMIT|ROLLBACK|TRUNCATE|ALTER|DROP|(?:DIS)?ASSOCIATE|SET|REM(?:ARK)?|PRO(?:MPT)?|SHO(?:W)?|SPO(?:OL)?"
    r"|WHENEVER|EXIT|QUIT|COL(?:UMN)?|CL(?:EAR)?|TTI(?:TLE)?|BTI(?:TLE)?|BRE(?:AK)?|COMP(?:UTE)?|PAU(?:SE)?|TIMI(?:NG)?"
    r"|DESC(?:RIBE)?|DEF(?:INE)?|UNDEF(?:INE)?|ACC(?:EPT)?|HO(?:ST)?|VAR(?:IABLE)?|PRINT|DISC(?:ONNECT)?|STA(?:RT)?"
    r"|CONN(?:ECT)?)(?![\w$#])|!(?!=)))"                               # may start a statement: _Sql.may_end_before says
    r"|(?P<end>;)", re.DOTALL | re.IGNORECASE)

# What stands at the start of a line, outside every bracket, behind SQL that no semicolon ended. Each pattern leaves out
# what the word means inside a statement: MERGE ... UPDATE SET, FOR UPDATE OF, ON DELETE CASCADE, ALTER TABLE ... RENAME
# TO, STORE IN, START WITH, CONNECT BY, ON COMMIT DELETE ROWS, WITH CHECK OPTION, ANALYZE ... COMPUTE STATISTICS.
_QUERY = re.compile(r"\s*(?:SELECT\s(?!\s*ON\s)|WITH\s+(?:(?:FUNCTION|PROCEDURE)\s|(?:\"[^\"]+\"|[\w$#]+)\s*(?:\([^()]*\)\s*)?AS\s*\())",
                    re.IGNORECASE)
_STARTS = re.compile(
    r"\s*(?:UPDATE\s+(?!(?:SET|OF|ON|AS|WAIT|NOWAIT|SKIP|(?:(?:GLOBAL|LOCAL)\s+)?INDEXES|BLOCK\s+REFERENCES)(?![\w$#]))[\w\"(]"
    r"|DELETE\s+(?!(?:FROM|WHERE|ON|CASCADE|SET|ROWS|STATISTICS|SYSTEM)(?![\w$#]))[\w\"(]|INSERT\s+(?:ALL|FIRST)\s"
    r"|RENAME\s+(?!(?:TO|GLOBAL_NAME)\s)(?:\"[^\"]+\"|[\w$#]+)\s+TO\s"
    r"|CALL\s+(?!(?:IN|NOT)(?![\w$#]))[\w$#\".@]+\s*\(|LOCK\s+TABLE\s|PURGE\s+(?:TABLE|INDEX|TABLESPACE|RECYCLEBIN|DBA_RECYCLEBIN)(?![\w$#])"
    r"|ANALYZE\s+(?:TABLE|INDEX|CLUSTER)\s|(?:NO)?AUDIT\s+\w|EXPLAIN\s+PLAN\s|FLASHBACK\s+(?:TABLE|DATABASE|PLUGGABLE)\s"
    r"|SAVEPOINT\s+[\w\"]|(?:COMMIT|ROLLBACK)(?:\s+WORK|\s+TO\s+[\w\"]+)*[ \t\r]*(?:\n|\Z)|TRUNCATE\s+CLUSTER\s"
    r"|(?:DIS)?ASSOCIATE\s+STATISTICS\s"
    r"|(?:ALTER|DROP)\s+(?:MATERIALIZED|PUBLIC|DATABASE|PLUGGABLE|SYSTEM|TABLESPACE|DIRECTORY|CONTEXT|PROFILE|CLUSTER|LIBRARY"
    r"|OPERATOR|INDEXTYPE|DIMENSION|JAVA)\s+[\w\"]"
    r"|SET\s+(?:TRANSACTION|ROLE|CONSTRAINTS?)\s"
    r"|SET\s+(?:APPI|ARRAY|AUTO|BLO|CMDS|COLSEP|CON(?:CAT)?\s|COPYC|DEF|ECHO|EDITF|EMB|ESC|EXITC|FEED|FLU|HEA|LIN|LOBOF|LONG"
    r"|MARK|NEWP|NUM|PAGES|PAU|SERVEROUT|SQL|SUF|TAB\s|TERM|TI(?:ME)?\s|TIMI|TRIM|UND|VER|WRA|XQUERY)\w*[ \t]+[^\s=]"
    r"|COL(?:UMN)?[ \t]+\S+[ \t]+(?:FOR(?:MAT)?|HEA(?:DING)?|JUS(?:TIFY)?|NEW_V\w*|OLD_V\w*|NOPRI(?:NT)?|PRI(?:NT)?|WRA\w*"
    r"|WOR\w*|TRU\w*|ON|OFF|CLE(?:AR)?|ALIAS|LIKE|NUL(?:L)?)(?![\w$#])"
    r"|COMP(?:UTE)?[ \t]+(?![^\n]*STATISTICS)\S|STA(?:RT)?(?!\s+WITH\s)[ \t]+\S|CONN(?:ECT)?(?!\s+(?:BY|TO)\s)[ \t]+\S|!)", re.IGNORECASE)
#: SQL*Plus words that are no part of a CREATE TABLE, SEQUENCE or INDEX; in a query they can be an alias.
_PLUS = re.compile(
    r"\s*(?:REM(?:ARK)?|PRO(?:MPT)?|SHO(?:W)?|SPO(?:OL)?|WHENEVER(?!\s+(?:NOT\s+)?SUCCESSFUL)|EXIT|QUIT|COL|CL(?:EAR)?|TTI(?:TLE)?|BTI(?:TLE)?|BRE(?:AK)?"
    r"|PAU(?:SE)?|TIMI(?:NG)?|DESC(?:RIBE)?|DEF(?:INE)?|UNDEF(?:INE)?|ACC(?:EPT)?|HO(?:ST)?|VAR(?:IABLE)?|PRINT|DISC(?:ONNECT)?)"
    r"(?![\w$#])(?P<rest>[^\n]*)", re.IGNORECASE)
_AFTER_ALIAS = re.compile(
    r"\s*(?:\Z|[,;.)(=<>|+*/-]|(?:FROM|WHERE|ON|JOIN|INNER|LEFT|RIGHT|FULL|CROSS|NATURAL|OUTER|GROUP|ORDER|HAVING|CONNECT|START"
    r"|UNION|MINUS|INTERSECT|EXCEPT|FETCH|OFFSET|SET|USING|WITH|NULLS|FOR|MODEL|WINDOW|AS|PIVOT|UNPIVOT|WHEN|VALUES|SELECT|IS|IN"
    r"|NOT|AND|OR|LIKE|BETWEEN)(?![\w$#]))", re.IGNORECASE)
#: The statement so far cannot end here: the word on the next line belongs to it.
_GOES_ON = re.compile(
    r"(?:[,(=<>|+*/.-]|(?<![\w$#])(?:AS|ON|BY|FROM|WHERE|AND|OR|NOT|SELECT|DISTINCT|UNIQUE|SET|INTO|FOR|IN|IS|LIKE|BETWEEN|JOIN"
    r"|USING|WHEN|THEN|ELSE|HAVING|UNION|ALL|MINUS|INTERSECT|EXCEPT|TO|ADD|MODIFY|COLUMN|DROP|RENAME|TABLE|VIEW))\Z",
    re.IGNORECASE)
_WANTS_QUERY = re.compile(r"(?<![\w$#])(?:AS|UNION|ALL|MINUS|INTERSECT|EXCEPT|FOR|DISTINCT)\Z", re.IGNORECASE)
_WITH_QUERY = re.compile(
    r"\s*(?!(?:ROWID|OBJECT|SEQUENCE)(?![\w$#]))(?:(?:FUNCTION|PROCEDURE)\s|(?:\"[^\"]+\"|[\w$#]+)\s*(?:\(|AS(?![\w$#])))", re.IGNORECASE)
_DEPTH = re.compile(r"[()]|(?<![\w$#\"])(?:SELECT|WITH|VALUES)(?![\w$#\"])", re.IGNORECASE)
_DML = re.compile(r"\s*(?:(?P<insert>INSERT(?:\s+INTO)?)|UPDATE|DELETE|MERGE|SELECT|WITH|\()", re.IGNORECASE)

_MODIFIERS = r"(?:OR\s+REPLACE\s+)?(?:(?:EDITIONABLE|NONEDITIONABLE)\s+)?"
_PLSQL = re.compile(
    rf"\s*(?:CREATE\s+{_MODIFIERS}(?:PACKAGE|FUNCTION|PROCEDURE|TRIGGER|TYPE\s+BODY|TYPE|LIBRARY)(?![\w$#])"
    rf"|CREATE\s+{_MODIFIERS}(?:AND\s+(?:RESOLVE|COMPILE)\s+)?(?:NOFORCE\s+)?JAVA(?![\w$#])"
    r"|DECLARE(?![\w$#])|BEGIN(?![\w$#])|<<)", re.IGNORECASE)
#: A type specification holds no PL/SQL outside its brackets.
_TYPE = re.compile(rf"\s*CREATE\s+{_MODIFIERS}TYPE(?!\s+BODY\s)(?![\w$#])", re.IGNORECASE)
#: WITH FUNCTION in a query holds PL/SQL, so the tools end the query at a slash too.
_WITH_PLSQL = re.compile(r"(?<![\w$#])WITH\s+(?:FUNCTION|PROCEDURE)\s", re.IGNORECASE)
_NEW_STATEMENT = re.compile(
    r"\s*?\n[ \t]*(?:(?:ALTER|DROP|GRANT|REVOKE|TRUNCATE)\s+[\w\"]|COMMENT\s+ON\s)", re.IGNORECASE)
#: The same between two blocks, where PL/SQL allows declarations only.
_OUTSIDE_BLOCKS = re.compile(
    r"\s*?\n[ \t]*(?:(?:INSERT|UPDATE|DELETE|MERGE|SELECT|LOCK|DECLARE|COMMIT|ROLLBACK|SAVEPOINT)(?![\w$#])|<<|@)",
    re.IGNORECASE)
_HOLDS_ROUTINES = re.compile(rf"\s*CREATE\s+{_MODIFIERS}(?:PACKAGE|TYPE)(?![\w$#])", re.IGNORECASE)
_BLOCK_WORD = re.compile(
    r"\"[^\"]*\"|(?<![\w$#.])(?:(?P<skip>END\s+(?:IF|LOOP))|(?P<close>END(?:\s+CASE)?)|(?P<open>BEGIN|CASE)"
    r"|(?P<routine>FUNCTION|PROCEDURE)|(?P<compound>COMPOUND\s+TRIGGER))(?![\w$#])", re.IGNORECASE)
_BODY = re.compile(r"(?<![\w$#])(?:IS|AS)(?![\w$#])", re.IGNORECASE)
#: These may hold the words a statement starts with: privileges up to the TO or FROM that ends their list, AUDIT
#: SELECT, INSERT ON t, EXPLAIN PLAN FOR INSERT INTO, and ALTER USER u GRANT CONNECT.
_HOLDS_STATEMENTS = re.compile(
    r"(?:(?P<list>GRANT|REVOKE)|(?P<some>(?:NO)?AUDIT|EXPLAIN)|(?P<user>ALTER\s+USER))(?![\w$#])", re.IGNORECASE)
_HELD = {"list": re.compile(""), "some": re.compile(r"(?:,|(?<![\w$#])(?:FOR|AUDIT|ANY))\Z", re.IGNORECASE)}
_PROXY = re.compile(r"\s*(?:GRANT|REVOKE)\s+CONNECT\s", re.IGNORECASE)
_LIST_ENDS = re.compile(r"\s(?:TO|FROM)\s", re.IGNORECASE)


@dataclass(frozen=True)
class SourceStatement:
    """``line`` and ``end``: its first and last line with code. ``code``: its text with every comment blank and
    each string's characters as x, offsets and lines unchanged. ``command``: the SQL*Plus word, if it is one.
    ``unclosed``: a string, quoted name or comment in it runs to the end of the file. ``dash``: it ends in a dash
    and a statement or comment follows, which SQL*Plus takes for the rest of the command, and this module does not.
    ``skipped``: it ends in a dash, and text after it was taken for the rest of the command, as SQL*Plus does. ``behind``: the
    statement before it that nothing ended: a PL/SQL unit without its slash, or SQL without its semicolon."""

    line: int
    end: int
    code: str
    command: str | None = None
    unclosed: bool = False
    dash: bool = False
    skipped: bool = False
    behind: SourceStatement | None = None


def _blank(text: str, keep: str = " ") -> str:
    return re.sub(r"[^\n]", keep, text)


def scan(text: str) -> tuple[list[SourceStatement], str]:
    """The statements, and ``text`` with the SQL*Plus commands blank (no line moves)."""
    if "\n" not in text:                      # a file with the line ends of old Macs: no offset moves
        text = text.replace("\r", "\n")
    found: list[SourceStatement] = []
    unit: SourceStatement | None = None       # the last statement that nothing has ended yet
    kept: list[str] = []
    line, counted = 1, 0                      # the line at offset ``counted``

    def line_at(offset: int) -> int:
        nonlocal line, counted
        line, counted = line + text.count("\n", counted, offset), offset
        return line

    at, size, sure = 0, len(text), True       # sure: nothing but a new statement can start here
    while True:
        start = _GAP.match(text, at).end()
        kept.append(text[at:start])
        if "/" in _COMMENTS.sub("", text[at:start]):
            sure, unit = True, None
        if start >= size:
            return found, "".join(kept)
        first = line_at(start)
        if command := _HARMLESS.match(text, start) or _COMMAND.match(text, start):
            word = command.group().upper()
            at, dash, skipped = _command_end(text, start, word)
            kept.append(_blank(text[start:at]) if sure else text[start:at])
            if "word" in command.groupdict() or dash or skipped or not sure:
                first = line_at(at) if dash else first
                found.append(SourceStatement(first, first, text[start:at], word, dash=dash, skipped=skipped, behind=unit))
            continue
        if sure and (ended := _HARMLESS_SQL.match(text, start)):
            at = ended.end()
            kept.append(_blank(text[start:at]))
            continue
        at, code, unclosed, guessed = _one(text, start)
        sure = sure and not guessed
        kept.append(text[start:at] if code.strip() else code)     # a comment that never ends is no code either
        found.append(SourceStatement(first, first + code.rstrip().count("\n"), code, unclosed=unclosed, behind=unit))
        if guessed or _PLSQL.match(code) or not code.rstrip().endswith(";"):
            unit = found[-1]


def _command_end(text: str, start: int, word: str) -> tuple[int, bool, bool]:
    """(where the SQL*Plus command ends, ``dash``, ``skipped``). A line after a dash is left to be read unless it
    can only be the rest of the command, and any text taken for that rest is reported unless it is a known option."""
    at, to_line_end, skipped = start, bool(_TAKES_THE_LINE.match(word)), False
    while True:
        end = text.find("\n", at)
        end = len(text) if end < 0 else end
        if not to_line_end:
            stop = _TO_SEMICOLON.match(text, at, end).end()
            if stop < end:
                return stop, False, skipped
        if end == len(text) or not text[at:end].rstrip().endswith("-"):
            return end, False, skipped
        at = end + 1
        after = text.find("\n", at)
        following = text[at:len(text) if after < 0 else after].strip()
        if following in ("", "/", ";") or following.startswith("--") or _HARMLESS.match(following):
            return end, False, skipped                              # SQL*Plus loses nothing that matters here
        if following.startswith("/*"):                              # the comment may run on: never cut it in two
            code = _COMMENTS.sub("", following).strip()
            return end, bool(code), skipped
        if _STATEMENT.match(following) or _COMMAND.match(following):
            return end, True, skipped
        skipped |= bool(re.search(r"\w", following)) and (to_line_end or not _OPTION.match(following))


def needs_slash(statement: SourceStatement) -> bool:
    return bool(_PLSQL.match(statement.code) or _WITH_PLSQL.search(statement.code))


def changes_no_object(statement: SourceStatement) -> bool:
    return bool(re.match(r"(?:GRANT|REVOKE|COMMIT|ROLLBACK)(?![\w$#])", statement.code, re.IGNORECASE)
                or statement.command and _HARMLESS.match(statement.code) and not statement.dash and not statement.skipped)


def source_statements(text: str) -> Iterator[SourceStatement]:
    return iter(scan(text)[0])


class _Blocks:
    """Where a PL/SQL unit stands, read one semicolon at a time. It is over when it closed as many outermost
    BEGIN blocks as it holds routines (one declared ahead, ``FUNCTION g RETURN NUMBER;``, has no block; a
    package's own BEGIN counts as one), or, a package or compound trigger, at an END that closes no block."""

    def __init__(self, head: str):
        self.depth = self.closed = 0
        self.begin = self.sections = False
        self.ended = bool(_TYPE.match(head))              # a type specification is over at its first semicolon
        self.routines = 0 if re.match(rf"\s*CREATE\s+{_MODIFIERS}(?:FUNCTION|PROCEDURE)\b", head, re.IGNORECASE) else 1
        self.holds = bool(_HOLDS_ROUTINES.match(head))

    def read(self, code: str) -> None:
        body = max((m.start() for m in _BODY.finditer(code)), default=-1)
        for word in _BLOCK_WORD.finditer(code):
            if word.group("open"):
                self.depth += 1
                if self.depth == 1:
                    self.begin = word.group("open").upper() == "BEGIN"
            elif word.group("close"):
                self.closed += self.depth == 1 and self.begin      # the END of a CASE in a declaration ends no block
                self.ended |= self.depth == 0 and (self.holds or self.sections)
                self.depth = max(self.depth - 1, 0)
            elif word.group("routine"):
                self.routines += body >= word.end()
            elif word.group("compound"):
                self.sections = True

    def next_is_new(self, after: str) -> bool:
        if _NEW_STATEMENT.match(after):
            return True
        if self.depth:
            return False
        over = self.ended or (self.closed >= self.routines and not self.sections)
        return bool(after.strip() if over else _OUTSIDE_BLOCKS.match(after))


class _Sql:
    """What the words so far say about a word that could start a statement, before the first semicolon."""

    def __init__(self, text: str, start: int, out: list[str]):
        self.out, self.read, self.depth, self.unit = out, 0, 0, None
        first = _HOLDS_STATEMENTS.match(text, start)
        self.holds = first.lastgroup if first else None
        head = _DML.match(text, start)
        explains = self.holds == "some"
        self.query = bool(head) or explains                             # a query or DML: a name can be an alias
        self.insert = head.group("insert") if head else "EXPLAIN" if explains else None     # an INSERT that has no query yet
        self.tail = ""                                                  # its last characters
        self.behind_with: str | None = None                             # what follows a WITH that has no SELECT yet

    def _take(self) -> None:
        """Read what was added since the last call."""
        new, self.read = "".join(self.out[self.read:]), len(self.out)
        at = 0
        for word in _DEPTH.finditer(new):
            kind = word.group().upper()
            if kind in "()":
                self.depth += 1 if kind == "(" else -1
            elif self.depth > 0:
                continue
            elif kind == "WITH":
                self.behind_with, at = "", word.end()
            elif kind == "SELECT":
                self.query, self.insert, self.behind_with = True, None, None
            elif self.insert and self.insert.upper().endswith("INTO"):       # INSERT ALL ... VALUES still has a query
                self.insert = None
        if self.behind_with is not None and len(self.behind_with) < 40:
            self.behind_with += new[at:at + 200]
        self.tail = (self.tail + new).rstrip()[-40:]
        if self.unit is None:
            self.unit = bool(_PLSQL.match(new) and not _TYPE.match(new))
        self.unit |= bool(_WITH_PLSQL.search(new))
        if self.holds == "list" and _LIST_ENDS.search(new):
            self.holds = None

    def _holds(self, text: str, start: int) -> bool:
        """Whether the statement so far takes the word at ``start`` as one of its own."""
        if self.holds == "user":
            return bool(_PROXY.match(text, start))
        return bool(self.holds and _HELD[self.holds].search(self.tail))

    def ends_before(self, token: re.Match, text: str) -> bool:
        """Whether a CREATE or a ``next`` word starts a new statement."""
        self._take()
        if self._holds(text, token.start()):
            return False
        if token.group("create"):
            return True
        return not (self.unit or token.group("bare") and self.depth > 0)

    def may_end_before(self, text: str, start: int) -> bool:
        """The same for a word that can also be a part of the statement so far."""
        self._take()
        if self.unit or self.depth > 0 or self._holds(text, start):
            return False
        if _QUERY.match(text, start):
            return not (self.insert or _WANTS_QUERY.search(self.tail)
                        or _WITH_QUERY.match(self.behind_with or ""))
        if _GOES_ON.search(self.tail):
            return False
        plus = _PLUS.match(text, start)
        return bool(_STARTS.match(text, start) or plus and not (self.query and _AFTER_ALIAS.match(plus.group("rest"))))


def _one(text: str, start: int) -> tuple[int, str, bool, bool]:
    """(end offset, masked code, unclosed, guessed) of the statement that starts at ``start``. ``guessed``: a
    PL/SQL unit that no slash and no CREATE ends."""
    out: list[str] = []
    at, plsql, unclosed, size = start, None, False, len(text)
    blocks: _Blocks | None = None
    sql = _Sql(text, start, out)
    read = 0                                # the pieces of ``out`` that ``blocks`` has read
    while token := _TOKEN.search(text, at):
        out.append(text[at:token.start()])
        written, end = token.group(), token.end()
        if token.group("slash") and token.start() > start:
            return token.start(), "".join(out), unclosed, False
        if token.group("create"):
            if token.start() > start and (plsql or sql.ends_before(token, text)):
                return token.start(), "".join(out), unclosed, False
            out.append(written)
        elif token.group("next") or token.group("may") is not None:
            if token.start() > start and not plsql and (
                    sql.ends_before(token, text) if token.group("next") else sql.may_end_before(text, token.start())):
                return token.start(), "".join(out), unclosed, True
            end = token.start() + len(written) - len(written.lstrip())     # no more than its indentation
            end = _WORD.match(text, end).end()     # an @ is one character
            out.append(text[token.start():end])
        elif token.group("end"):
            out.append(written)
            if plsql is None:
                head = "".join(out)
                blocks = _Blocks(head) if _PLSQL.match(head) else None
                plsql = blocks is not None or bool(_WITH_PLSQL.search(head))
            if not plsql:
                return end, "".join(out), unclosed, False
            after = _GAP_ONLY.match(text, end).end()
            following = _line_break_before(text, end, after) + text[after:after + 200]
            if blocks:
                blocks.read("".join(out[read:]))
                read = len(out)
            if blocks.next_is_new(following) if blocks else _NEW_STATEMENT.match(following):
                if not _SLASH_LINE.match(following):
                    return end, "".join(out), unclosed, True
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
    return size, "".join(out), unclosed, False


_WORD = re.compile(r"\w+|@|!")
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
_TO_NAME, _FROM_NAME = r'(?:\s+|(?="))', r'(?:\s+|(?<="))'             # a quoted name needs no space around it
_TARGETS = [re.compile(p, re.IGNORECASE) for p in (
    rf"(?:ALTER|DROP|TRUNCATE)\s+(?:TABLE|VIEW|SEQUENCE|TRIGGER|FUNCTION|PROCEDURE|PACKAGE(?:\s+BODY)?){_TO_NAME}"
    rf"(?:IF\s+EXISTS{_TO_NAME})?({_PATH})",
    rf"RENAME{_TO_NAME}({_PATH}){_FROM_NAME}TO(?![\w$#])",
    rf"COMMENT\s+ON\s+[\w$#]+\s+({_PATH})",
    rf"(?:INSERT\s+INTO|MERGE\s+INTO|DELETE\s+FROM|DELETE(?!\s+FROM\b)|UPDATE|LOCK\s+TABLE)\s*({_PATH})",
    rf"CREATE\s+(?:OR\s+REPLACE\s+)?(?:PUBLIC\s+)?SYNONYM\s+{_PATH}\s+FOR\s+({_PATH})",
    rf"CREATE\s+(?:\w+\s+)?INDEX{_TO_NAME}(?:IF\s+NOT\s+EXISTS{_TO_NAME})?{_PATH}{_FROM_NAME}ON{_TO_NAME}({_PATH})",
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
