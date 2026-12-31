"""A call from outside a package to one of its routines without the package name.

``q(1)`` outside package p never means p.q in Oracle: without a standalone routine, a local one or a synonym of that
name it is PLS-00201. The rules converter took the name as known, because the upload has a routine q, and converted
the call; an object that is invalid in Oracle could then pass on a target that holds a function q, or untested.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from app.migration.allow_list import ALLOWED_FUNCTIONS, ORACLE_RESERVED, SYNTAX_WORDS

_ID = r'(?:"[^"]+"|[A-Za-z_][\w$#]*)'
_ROUTINE = re.compile(rf"\b(?:FUNCTION|PROCEDURE)\s*({_ID})\s*(\()?", re.I)
#: What follows a declared name: its type. "(q IS NOT NULL" and ", q FROM (SELECT" declare nothing.
_TYPE = (r"(?:CONSTANT\s+)?(?:IN\s+OUT\s+|IN\s+(?!\()|OUT\s+)?(?:NOCOPY\s+)?"
         r"(?!(?:FROM|INTO|BULK|AND|OR|NOT|IS|IN|LIKE|BETWEEN|THEN|LOOP|ELSE|WHEN|END|ASC|DESC|NULLS|AS|WHERE|ORDER|GROUP|"
         r"HAVING|UNION|MINUS|INTERSECT|FOR|ON|MOD|ESCAPE|USING|RETURNING|OVER|MEMBER|MULTISET)\b)"
         r"[A-Za-z_][\w$#.]*(?:\s*%\s*(?:ROW)?TYPE)?\s*(?:\(|;|:=|,|\)|DEFAULT\b|NOT\b)")
_SQL = re.compile(r"\b(?:SELECT|INSERT|UPDATE|DELETE|MERGE)\b", re.I)
_DECLARATIONS = [re.compile(pattern, re.I) for pattern in (
    rf"\b(?:FUNCTION|PROCEDURE|CURSOR|TYPE|SUBTYPE)\s*({_ID})", rf"\bFOR\s+({_ID})\s+IN\b", rf"<<\s*({_ID})\s*>>",
    rf"(?:[;(,]|\b(?:IS|AS|DECLARE)\b)\s*({_ID})\s+(?={_TYPE})",
    rf"(?:\bWITH\b|,)\s*({_ID})\s*(?=(?:\([^()]*\)\s*)?AS\s*\()")]
#: [qualifier.]name, not the end of a longer dotted name.
_USE = re.compile(rf'(?<![\w$#"])(?:(?<!\.)({_ID})\s*\.\s*)?({_ID})')
#: The head of a view or trigger: its own name, column list and the columns it fires on are no calls.
_HEAD = re.compile(r"^\s*CREATE\b[^;]*?\b(?:VIEW\b[^;]*?\bAS\b(?=\s*(?:\(|SELECT\b|WITH\b))"
                   r"|TRIGGER\b[^;]*?(?=\b(?:DECLARE|BEGIN|CALL|COMPOUND)\b|\bWHEN\s*\())", re.I | re.S)
_STARTS = frozenset({"", ";", "BEGIN", "THEN", "ELSE", "LOOP", ">", "DECLARE", "CALL"})
#: Words after which a name is not a use of a value: a declaration, a label, a table, a closing name.
_NOT_USES = frozenset({"FUNCTION", "PROCEDURE", "END", "CURSOR", "TYPE", "SUBTYPE", "PACKAGE", "BODY", "TRIGGER", "VIEW",
                       "GOTO", "EXIT", "CONTINUE", "TABLE", "UPDATE", "JOIN", "CONSTRAINT", "SAVEPOINT", "TO", "INTO"})
_KEYWORDS = ORACLE_RESERVED | SYNTAX_WORDS | {"RETURN", "DIV", "MOD", "ESCAPE", "TRUE", "FALSE"}
_NEXT = re.compile(r"\s*(=>|:=|\.\.|.|$)", re.S)
_VALUES = frozenset({"NULL", "SYSDATE", "ROWNUM", "LEVEL", "USER", "UID", "ROWID", "END", "TRUE", "FALSE", "AS"})


@dataclass(frozen=True)
class MemberCall:
    member: str
    package: str
    written: str
    start: int


def _name(written: str) -> str:
    """Lower case, as object ids and package symbols keep names."""
    return written[1:-1].lower() if written.startswith('"') else written.lower()


def _spelling(name: str) -> str:
    return rf'(?:(?<![\w$#"]){re.escape(name)}(?![\w$#"])|"{re.escape(name)}")'


def no_argument_routines(masked: str) -> frozenset[str]:
    """The routines of a package (strings and comments masked) that a call without brackets can mean: no parameters,
    or a default for each."""
    found = set()
    for match in _ROUTINE.finditer(masked):
        if match.group(2) is None:
            found.add(_name(match.group(1)))
            continue
        depth, start, parts = 1, match.end(), []
        for i in range(match.end(), len(masked)):
            depth += (masked[i] == "(") - (masked[i] == ")")
            if depth == 0 or masked[i] == "," and depth == 1:
                parts.append(masked[start:i])
                start = i + 1
            if depth == 0:
                break
        if all(re.search(r":=|\bDEFAULT\b", part, re.I) for part in parts):
            found.add(_name(match.group(1)))
    return frozenset(found)


def member_calls(masked: str, members: Mapping[str, str], bare: frozenset[str] | set[str], columns: set[str],
                 schema: str) -> Iterator[MemberCall]:
    """Each use in ``masked`` of a routine that only a package has, by its bare name or as schema.name.

    ``members``: routine name -> its package, lower case, for the packages the code is not part of and without the
    names of standalone routines. ``bare``: those that a call without brackets can mean. ``columns``: the
    columns of the uploaded tables; in SQL a column wins over a function."""
    text = _HEAD.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), masked, count=1)
    declared = _declared(text)
    for match in _USE.finditer(text):
        qualifier, member = match.group(1), _name(match.group(2))
        if member not in members or member in declared or member.upper() in ALLOWED_FUNCTIONS:
            continue
        if qualifier is not None and _name(qualifier) != schema:
            continue
        if _calls(text, match, _spelling(member), member in bare, member in columns):
            yield MemberCall(member, members[member], " ".join(match.group(0).split()), match.start())


def _declared(text: str) -> set[str]:
    """The names the code declares itself: routines, variables, parameters, cursors, types, labels, loop indexes
    and WITH queries, lower case."""
    return {_name(m.group(1)) for pattern in _DECLARATIONS for m in pattern.finditer(text)}


def _calls(text: str, match: re.Match, name: str, bare: bool, column: bool) -> bool:
    end = match.start()
    while end > 0 and text[end - 1].isspace():
        end -= 1
    start = end
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "_$#"):
        start -= 1
    word = start < end
    previous = text[start:end].upper() if word else text[max(0, end - 1):end]
    after = _NEXT.match(text, match.end()).group(1)
    if previous in (":", "%", "@") or previous == "." and text[end - 2:end] != ".." or after in (
            ".", "%", "@", "=>", ":="):
        return False                                  # part of another name, a named argument, a target
    if previous in _NOT_USES:
        return False
    if after == "(":
        return True                                   # q(1)
    if previous in _STARTS and after == ";":
        return True                                   # q; as a statement
    if not bare or previous == "FROM" or _is_alias(previous, word):
        return False
    end = text.find(";", match.end())
    statement = text[text.rfind(";", 0, match.start()) + 1:end if end >= 0 else len(text)]
    if _SQL.search(statement):                        # there a column or an alias of that name wins
        return not column and not any(
            _is_alias(used.group(1).upper(), used.group(1)[-1] not in "\"')")
            for used in re.finditer(rf"([\w$#]+|[\"')])\s+{name}(?!\s*[.(])", statement, re.I))
    return True


def _is_alias(previous: str, word: bool) -> bool:
    """Whether a name after ``previous`` is an alias: amount q, SUM(x) q, 'a' q, NULL q, ... AS q."""
    return previous not in _KEYWORDS or previous in _VALUES if word else previous in ('"', "'", ")")
