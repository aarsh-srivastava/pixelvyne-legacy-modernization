"""Names in an object's code that nothing explains (the GPT's limit 3 for #94, 1 Jan).

Oracle calls a function without arguments without brackets too: in ``v := run_it;`` the name can be a function that is not in
the upload, and nobody knows what it does, SQL that is built when it runs included. PostgreSQL looks the name up only when
the line runs, so an object whose tests never reach that line would pass. ``unknown_names`` finds a name that stands where a
value or a call stands and is none of these:

* declared in the code: a variable, parameter, cursor, type, label, loop variable, alias, or something of its own package;
* a column of an uploaded table or view (any of them: which table is meant is not worked out), or the
  name of an uploaded object or schema;
* a word of the language: reserved words, built-ins without arguments, data types, predefined exceptions.

It is pattern matching. A function that is called like any uploaded column, or like something the code declares elsewhere, is not found.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping

from app.migration.allow_list import ORACLE_RESERVED

_TOKEN = re.compile(r"""'[^']*'|"[^"]*"|[A-Za-z_][\w$#]*|\d[\w.]*?(?=\.\.)|\d[\w.]*|<<|>>|:=|=>|\.\.|<>|!=|\^=|<=|>=|\|\||\*\*|\S""")
_NAME = re.compile(r'(?:[A-Za-z_][\w$#]*|"[^"]*")\Z')

#: After one of these stands a value (or a whole statement, see _STATEMENT).
_VALUE_AFTER = frozenset((
    ":= ( , = < > <= >= <> != ^= + - * / ** || .. => RETURN SELECT DISTINCT UNIQUE THEN ELSE AND OR NOT WHEN IF ELSIF WHILE "
    "BETWEEN LIKE IN DEFAULT BY WHERE ON HAVING CASE PRIOR ESCAPE LIMIT OFFSET RETURNING MOD REVERSE ALL VALUES WITH FIRST NEXT ZONE "
    "CONNECT_BY_ROOT").split())
_STATEMENT = frozenset("; BEGIN THEN ELSE LOOP >>".split())
#: What can follow a value. Another word makes the name a keyword of a longer form (ROWS BETWEEN UNBOUNDED PRECEDING).
_ENDS_VALUE = frozenset((
    "; , ) + - * / ** || = < > <= >= <> != ^= .. AND OR THEN LOOP FROM INTO IS IN NOT BETWEEN LIKE WHERE GROUP ORDER HAVING END "
    "WHEN ELSE AS ASC DESC NULLS BULK UNION MINUS INTERSECT FETCH CONNECT START RETURNING RETURN ESCAPE JOIN LEFT RIGHT FULL "
    "INNER CROSS NATURAL FOR USING WITH MOD AT OFFSET LIMIT ROW ROWS PERCENT MEMBER").split()) | {""}
#: Values of the language that are written without brackets.
_VALUES = frozenset((
    "TRUE FALSE NULL SQLCODE SQLERRM SYSDATE SYSTIMESTAMP CURRENT_DATE CURRENT_TIMESTAMP LOCALTIMESTAMP SESSIONTIMEZONE DBTIMEZONE "
    "ROWNUM ROWID LEVEL USER UID NEXTVAL CURRVAL OBJECT_VALUE OBJECT_ID ORA_ROWSCN CONNECT_BY_ISLEAF CONNECT_BY_ISCYCLE COLUMN_VALUE "
    "INSERTING UPDATING DELETING ORA_INVOKING_USER ORA_INVOKING_USERID").split())
#: Other words that are no name of an upload where a value or a whole statement can stand. A word that Oracle does not reserve
#: and that can stand there only as a name (ERROR, NEXT, KEY) is left out on purpose.
_LANGUAGE = ORACLE_RESERVED | _VALUES | frozenset((
    "CONNECT_BY_ROOT COMMIT ROLLBACK RETURN EXIT CONTINUE RAISE MERGE RETURNING MATCHED RANGE DUAL BULK "
    # data types
    "INT NUMERIC DEC REAL DOUBLE PRECISION SIGNTYPE NATURAL NATURALN POSITIVE POSITIVEN SIMPLE_INTEGER SIMPLE_FLOAT SIMPLE_DOUBLE "
    "PLS_INTEGER BINARY_INTEGER BINARY_FLOAT BINARY_DOUBLE STRING NVARCHAR2 NCHAR CLOB NCLOB BLOB BFILE BOOLEAN TIMESTAMP XMLTYPE "
    "UROWID SYS_REFCURSOR JSON "
    # predefined exceptions
    "OTHERS NO_DATA_FOUND TOO_MANY_ROWS DUP_VAL_ON_INDEX VALUE_ERROR ZERO_DIVIDE INVALID_NUMBER INVALID_CURSOR CURSOR_ALREADY_OPEN "
    "CASE_NOT_FOUND COLLECTION_IS_NULL SUBSCRIPT_BEYOND_COUNT SUBSCRIPT_OUTSIDE_LIMIT ACCESS_INTO_NULL LOGIN_DENIED NOT_LOGGED_ON "
    "PROGRAM_ERROR ROWTYPE_MISMATCH SELF_IS_NULL STORAGE_ERROR SYS_INVALID_ROWID TIMEOUT_ON_RESOURCE NO_DATA_NEEDED").split())
#: EXTRACT(YEAR FROM d), TRIM(BOTH FROM s)
_BEFORE_FROM = frozenset(("YEAR MONTH DAY HOUR MINUTE SECOND TIMEZONE_HOUR TIMEZONE_MINUTE TIMEZONE_REGION TIMEZONE_ABBR "
                          "LEADING TRAILING BOTH").split())
_PARTITION = ("PARTITION", "SUBPARTITION")                  # FROM t PARTITION (p1)

_ID = r'(?:"[^"]+"|[A-Za-z_][\w$#]*)'
#: Each is tried at every position (see _declared), because one match can hold the start of the next.
_DECLARES = [re.compile(rf"(?={p})", re.I) for p in (
    rf"(?:;|\b(?:IS|AS|DECLARE)\b)\s*({_ID})\s+{_ID}",                     # a declaration: a name and its type
    rf"\b(?:TYPE|SUBTYPE|CURSOR|FUNCTION|PROCEDURE|PACKAGE|BODY|TRIGGER|VIEW)\s+({_ID})",
    rf"\b(?:FUNCTION|PROCEDURE|PACKAGE|BODY|TRIGGER|VIEW)\s+{_ID}\s*\.\s*({_ID})",
    rf"\b(?:FOR|FORALL)\s+({_ID})\s+IN\b",
    rf"<<\s*({_ID})\s*>>",
    rf"\bAS\s+({_ID})",
    rf"(?:\bWITH|,)\s*({_ID})\s*(?:\([^()]*\)\s*)?AS\s*\(",
    rf"\)\s*({_ID})",                                                      # the alias of a subquery or an expression
    rf"\bSET\s+({_ID})\s+(?:TO|SELECT|CYCLE)\b",                         # SEARCH and CYCLE of a recursive query
    rf"\b(?:OLD|NEW|PARENT)\s+(?:AS\s+)?({_ID})",                          # REFERENCING
)]
#: What opens a list of names with their types, or of a query's column names.
_LIST = re.compile(
    rf"\b(?:(?:FUNCTION|PROCEDURE|CURSOR|VIEW)\s+(?:{_ID}\s*\.\s*)?{_ID}"
    rf"|RECORD|WITH\s+{_ID}(?=\s*\([^()]*\)\s*AS\b))\s*\(", re.I)


_ALIAS_BEFORE = (",", "FROM", "INTO", "BULK")
_TABLE_AFTER = ("FROM", "JOIN", "UPDATE", "INTO", "USING", "DELETE", "MERGE", ",", "(")


def _fold(name: str) -> str:
    return name.strip('"').lower()


def uploaded_columns(objects: Iterable) -> frozenset[str]:
    """The folded names of the columns of every uploaded table, and the names that an uploaded view gives (its columns too)."""
    from app.contracts import ObjectType
    from app.migration.features import mask_oracle
    from app.migration.prepared_target import oracle_tables_by_schema

    found: set[str] = set()
    for obj in objects:
        if obj.type is ObjectType.TABLE:
            found |= {_fold(c) for table in oracle_tables_by_schema([obj.source_code]).values() for c in table.columns}
        elif obj.type is ObjectType.VIEW:
            try:
                found |= _declared(mask_oracle(obj.source_code))
            except ValueError:              # an unterminated string: the view stops for that, and who uses it with it
                continue
    return frozenset(found)


def _declared(masked: str) -> set[str]:
    """Folded names the code itself declares, wherever it does."""
    tokens = _TOKEN.findall(masked)
    words = [t.upper() for t in tokens] + ["", "", ""]
    found = {_fold(m.group(1)) for pattern in _DECLARES for m in pattern.finditer(masked)}
    for opened in _LIST.finditer(masked):
        depth, first = 1, True
        for m in _TOKEN.finditer(masked, opened.end()):
            depth += {"(": 1, ")": -1}.get(m.group(), 0)
            if not depth:
                break
            if first and _NAME.match(m.group()):
                found.add(_fold(m.group()))
            first = depth == 1 and m.group() == ","
    for at in range(1, len(tokens)):
        before = words[at - 1]
        if before in _TABLE_AFTER and _NAME.match(tokens[at]) and words[at] not in _LANGUAGE:
            end = at + (3 if words[at + 1] == "." else 1)
            if end < len(tokens) and _NAME.match(tokens[end]):
                found.add(_fold(tokens[end]))               # a table's alias
        # the alias of a select item, written without AS
        if words[at + 1] in _ALIAS_BEFORE and _NAME.match(tokens[at]) and (
                before in (")", "END") or before in _VALUES or before[0] in "'0123456789"
                or _NAME.match(tokens[at - 1]) and before not in _LANGUAGE and before not in _VALUE_AFTER):
            found.add(_fold(tokens[at]))
    return found - {w.lower() for w in _LANGUAGE}


def _takes_from(words: list[str], at: int) -> bool:
    """Whether the FROM at ``at`` belongs to EXTRACT(YEAR FROM x) or TRIM(BOTH 'a' FROM x), so that a value follows."""
    return at > 1 and (words[at - 2] == "(" and (words[at - 1] in _BEFORE_FROM or words[at - 1][0] == "'")
                       or words[at - 2] in ("LEADING", "TRAILING", "BOTH"))


def unknown_names(masked: str, known: Collection[str], schemas: Collection[str] = (),
                  objects: Mapping[str, Collection[str] | None] | None = None) -> Iterator[tuple[str, int]]:
    """(name as written, where) for each name in ``masked`` (mask_oracle with positions) that nothing explains.
    ``known``: the folded names of the upload and of the object's package. ``schemas`` and ``objects``: for a name with its schema in
    front, the schemas and what they hold, with the names in it for a package and None for anything else."""
    found = list(_TOKEN.finditer(masked))
    tokens = [m.group() for m in found]
    words = [t.upper() for t in tokens] + ["", "", ""]
    declared = _declared(masked)
    for at, token in enumerate(tokens):
        if not _NAME.match(token):
            continue
        before, end = words[at - 1] if at else "", at + 1
        while words[end] == "." and end + 1 < len(tokens) and _NAME.match(tokens[end + 1]):
            end += 2
        after = words[end]
        if words[at] in _LANGUAGE or end > at + 1 and words[at] in ("NEW", "OLD", "PARENT"):
            continue
        if before == "(" and (after == "FROM" and words[at] in _BEFORE_FROM or at > 1 and words[at - 2] in _PARTITION):
            continue
        alias = end < len(tokens) and _NAME.match(tokens[end]) and after not in _LANGUAGE and words[end + 1] in _ALIAS_BEFORE
        value = (before in _VALUE_AFTER or before == "FROM") and (after in _ENDS_VALUE or alias)
        if not (value or before in _STATEMENT and after == ";") or before == "RETURN" and after in ("IS", "AS"):
            continue                                       # RETURN t IS: the type that a function returns
        if before == "ON" and after in ("FOR", "WHEN"):
            continue                                       # the table of a trigger
        if before == "FROM" and not (after == ")" and _takes_from(words, at - 1)):
            continue                                       # a table
        parts = [_fold(t) for t in tokens[at:end:2]]
        if parts[0] in declared or parts == ["dbms_output", "new_line"]:
            continue
        if len(parts) > 1 and parts[0] in schemas:
            inside = (objects or {}).get(parts[1], ())
            explained = inside is None or parts[1] in (objects or {}) and (len(parts) == 2 or parts[2] in inside)
        else:
            explained = parts[0] in known
        if not explained:
            yield "".join(tokens[at:end]), found[at].start()
