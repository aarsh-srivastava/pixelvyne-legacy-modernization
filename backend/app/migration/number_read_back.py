"""Code that reads a sequence's number back from a table: a sign-off, never a plain pass (the GPT's limit 1 for #94, 1 Jan).

``SELECT id INTO v FROM a`` gives a number that a sequence once put into ``a.id``. From there it is a value like any other,
and it can reach a table where a copied row already has it, which no check of the sequence or of one table shows
(``sequence_flow`` stops the code that keeps the number before it is stored). Such code is common and mostly harmless, so it is not
stopped: the object, and what depends on it, ends ``passed_needs_review`` at best.

``read_back`` finds a column that a sequence fills (``sequence_flow.generated_columns``) where its value is taken:

* in the select list of a query, also ``*``: SELECT INTO, a cursor (of a package too), a FOR loop, INSERT ... SELECT, a subquery;
* in what UPDATE ... SET or MERGE writes, and in RETURNING;
* as ``:OLD.id`` in a trigger.

A column that is only compared (WHERE, ON, HAVING, IF, EXISTS, IN), sorted, grouped or counted is not taken. A view stores
nothing, so it gets no sign-off itself, but whoever takes the number from the view does. Not followed: a number that a second table got
from the first one. It is pattern matching, so a name that could be another table's column of the same statement counts.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from app.contracts.statuses import SIGN_OFF

_TOKEN = re.compile(r"[A-Za-z_][\w$#]*|:=|=>|<>|!=|\^=|<=|>=|\|\||[^\s]")
_NAME = re.compile(r"[A-Za-z_][\w$#]*\Z")
#: The clause each word starts. Values are taken in "select", "set", "values" and "returning"; other code is "code".
_CLAUSE = {"SELECT": "select", "FROM": "from", "JOIN": "from", "USING": "from", "WHERE": "test", "ON": "test", "HAVING": "test",
           "CONNECT": "test", "START": "test", "GROUP": "order", "ORDER": "order", "PARTITION": "order", "INTO": "into",
           "SET": "set", "VALUES": "values", "RETURNING": "returning", "IF": "test", "ELSIF": "test", "WHILE": "test",
           "UNION": "code", "MINUS": "code", "INTERSECT": "code", "FETCH": "code", "BEGIN": "code", "LOOP": "code", "OPEN": "code"}
_TAKEN = {"select", "set", "values", "returning"}
_TESTS = {"=", "<", ">", "<=", ">=", "<>", "!=", "^=", "IN", "EXISTS", "ANY", "ALL", "SOME", "BETWEEN", "LIKE"}
_END_OF_SOURCE = set(_CLAUSE) | {"LEFT", "RIGHT", "FULL", "INNER", "OUTER", "CROSS", "NATURAL", "WHEN", "FOR", "MODEL", "AS", "LOOP"}
_OLD_AS = re.compile(r"\bREFERENCING\s(?:(?!\sFOR\s|;).)*?\bOLD\s+(?:AS\s+)?([\w$#]+)", re.I | re.S)
_CURSOR = re.compile(r"\bCURSOR\s+([\w$#]+)\s*(?:\([^;]*?\)\s*)?(?:RETURN\s+[\w$#.%]+\s+)?IS\b([^;]*);", re.I)
_VIEW_COLUMNS = re.compile(r"\bVIEW\s+[\w$#.]+\s*\(", re.I)

_SELECT = re.compile(r"(?<![\w$#])SELECT(?![\w$#])", re.I)
#: What ends the list of tables of a query or statement. JOIN and ON do not, and neither does a CASE in an
#: ON clause: another table can follow a comma.
_ENDS_TABLES = {"SELECT", "WHERE", "GROUP", "HAVING", "ORDER", "CONNECT", "START", "SET", "VALUES", "RETURNING", "UNION", "MINUS",
                "INTERSECT", "FETCH", "LOOP", "BEGIN", "MODEL", "FOR", "INTO"}
#: Between a table and its alias: FROM a PARTITION (p1) x, FROM a SAMPLE BLOCK (10) SEED (1) x
_TABLE_PART = {"PARTITION", "SUBPARTITION", "SAMPLE", "BLOCK", "SEED"}


def read_back(objects: Iterable) -> dict[str, str]:
    """{routine or trigger id: the columns whose numbers it reads back, in words}."""
    from app.contracts import ObjectType
    from app.migration.sequence_flow import generated_columns
    from app.validation.generic import _code
    from app.validation.table_names import key_of_object

    objects, code = list(objects), {}
    for obj in objects:
        try:
            code[obj.object_id] = _code(obj)
        except ValueError:                       # an unterminated string: the object stops for that already
            continue
    numbers: dict[str, set[str]] = {table: set(columns) for table, columns in generated_columns(objects).items()}
    if not any(numbers.values()):
        return {}
    views = [o for o in objects if o.type is ObjectType.VIEW and o.object_id in code]
    for _ in views:                              # a view can read a view
        before = {k: set(v) for k, v in numbers.items()}
        for view in views:
            text = code[view.object_id]
            shown = {name for _, name in _taken(text, numbers)}
            if shown and (_VIEW_COLUMNS.search(text) or len(_SELECT.findall(text)) > 1):
                shown = {"*"}                    # named by position, by another UNION branch or by an outer query: any column of it
            if shown:
                numbers.setdefault(key_of_object(view.object_id), set()).update(shown)
        if numbers == before:
            break
    cursors: dict[tuple[str, str], set[str]] = {}           # (package, cursor) -> what it reads
    for obj in objects:
        if obj.type is ObjectType.PACKAGE and obj.object_id in code:
            for name, query in _CURSOR.findall(code[obj.object_id]):
                if found := {column for column, _ in _taken(query, numbers)}:
                    cursors[obj.name.lower(), name.lower()] = found
    result = {}
    for obj in objects:
        text = code.get(obj.object_id)
        if text is None or obj.type in (ObjectType.TABLE, ObjectType.SEQUENCE, ObjectType.VIEW, ObjectType.PACKAGE):
            continue
        found = {column for column, _ in _taken(text, numbers)}
        if obj.type is ObjectType.TRIGGER and obj.trigger is not None:
            found |= _old_values(text, key_of_object(obj.trigger.table), numbers)
        own = {name.lower() for name, _ in _CURSOR.findall(text)}
        for (package, name), columns in cursors.items():
            inside = (obj.package or "").lower() == package and name not in own
            before = rf"(?:\b{re.escape(package)}\s*\.\s*{'|(?<![.])' if inside else ''})"
            if re.search(rf"(?<![\w$#]){before}{re.escape(name)}(?![\w$#])", text, re.I):
                found |= columns
        if found:
            result[obj.object_id] = ", ".join(sorted(found))
    return result


def _old_values(text: str, table: str, numbers: Mapping[str, set[str]]) -> set[str]:
    """The number columns whose old value a trigger on ``table`` takes, not only compares."""
    renamed = _OLD_AS.search(text)
    name = re.escape(renamed.group(1) if renamed else "OLD")
    columns = numbers.get(table, set())
    return {f"{table}.{column}" for column in columns
            for use in re.finditer(rf":\s*{name}\s*\.\s*{re.escape(column)}(?![\w$#])", text, re.I)
            if not _only_compared(text, use.start(), use.end())}


def _only_compared(text: str, start: int, end: int) -> bool:
    """Whether the value at ``start:end`` stands in a condition: the clause before it says so."""
    statement = text[text.rfind(";", 0, start) + 1:start]
    words = [w.upper() for w in re.findall(r"[\w$#]+", statement)]
    last = next((w for w in reversed(words) if w in _CLAUSE or w in ("WHEN", "THEN", "ELSE")), "")
    return ":=" not in statement[statement.upper().rfind(last) if last else 0:] and (
        last == "WHEN" or _CLAUSE.get(last) == "test")


def _sources(tokens: list[str]) -> dict[str, str]:
    """{alias or table name: the key of its table} for the tables a statement reads or changes, not what it inserts into."""
    from app.validation.table_names import key_of_reference

    found: dict[str, str] = {}
    listing = expected = False                  # inside a list of tables; a table stands next
    outside: list[tuple[bool, bool]] = []       # the same for the code around each open bracket, and whether it holds a table
    last: str | None = None                     # the table that was read last
    at = 0
    while at < len(tokens):
        token, word = tokens[at], tokens[at].upper()
        before = tokens[at - 1].upper() if at else ""
        at += 1
        if token == "(":
            outside.append((listing, expected))
            listing, last = expected, None
        elif token == ")":
            in_brackets = last if listing else None             # FROM (a) x
            listing, held = outside.pop() if outside else (False, False)
            expected = False
            if held and in_brackets and (alias := _alias(tokens, at)):
                found[alias] = in_brackets
        elif token == ",":
            expected = listing
        elif word in ("FROM", "JOIN", "USING", "DELETE") or word == "UPDATE" and before != "FOR" or word == "INTO" and before == "MERGE":
            listing = expected = True
        elif word == "INTO" and before == "INSERT" or expected and _NAME.match(token) and word not in _ENDS_TABLES | {"ONLY", "LATERAL"}:
            target = word == "INTO" and before == "INSERT"
            listing, expected = listing and not target, False
            at -= not target
            if at >= len(tokens) or not _NAME.match(tokens[at]):
                continue
            parts = [tokens[at]]
            at += 1
            while at + 1 < len(tokens) and tokens[at] == ".":
                parts.append(tokens[at + 1])
                at += 2
            while at < len(tokens) and tokens[at].upper() in _TABLE_PART:
                at += 1
                if at < len(tokens) and tokens[at] == "(":
                    at = _closed(tokens, at)
            key = last = key_of_reference(".".join(parts))
            for name in {parts[-1].lower(), _alias(tokens, at) or parts[-1].lower()}:
                found[name] = f"into {key}" if target and name not in found else found.get(name, key) if target else key
        elif word in _ENDS_TABLES:
            listing = expected = False
    return found


def _alias(tokens: list[str], at: int) -> str | None:
    """The alias that stands at ``at``, after a table."""
    if at < len(tokens) and tokens[at].upper() == "AS":
        at += 1
    named = at < len(tokens) and _NAME.match(tokens[at]) and tokens[at].upper() not in _END_OF_SOURCE
    return tokens[at].lower() if named else None


def _closed(tokens: list[str], at: int) -> int:
    """The position after the bracket that opens at ``at`` is closed."""
    depth = 0
    for end in range(at, len(tokens)):
        depth += (tokens[end] == "(") - (tokens[end] == ")")
        if not depth:
            return end + 1
    return len(tokens)


def _taken(text: str, numbers: Mapping[str, set[str]]) -> set[tuple[str, str]]:
    """{(table.column, the name the value gets)} for each number column whose value a statement in ``text`` takes."""
    found: set[tuple[str, str]] = set()
    for statement in text.split(";"):
        tokens = _TOKEN.findall(statement)
        named = _sources(tokens)
        # the table of an INSERT names its columns only in RETURNING
        sources = {name: key for name, key in named.items() if not key.startswith("into ")}
        into = {name: key.removeprefix("into ") for name, key in named.items()}
        if any(numbers.get(key) for key in into.values()):
            found |= _in_statement(tokens, sources, into, numbers)
    return found


def _in_statement(tokens: list[str], sources: Mapping[str, str], into: Mapping[str, str],
                  numbers: Mapping[str, set[str]]) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    merge = any(t.upper() == "MERGE" for t in tokens)
    frames, clause, cases = [], "code", []                   # the clause outside each bracket; outside each CASE
    for at, token in enumerate(tokens):
        word = token.upper()
        before = tokens[at - 1].upper() if at else ""
        after = tokens[at + 1].upper() if at + 1 < len(tokens) else ""
        if before in (".", ":"):
            continue
        if token == "(":
            frames.append((clause, cases))
            cases = []
            if before == "IN" and at >= 3 and tokens[at - 3].upper() == "FOR":
                clause = "code"                              # FOR r IN (SELECT ...)
            elif before == "COUNT" or before in _TESTS and clause in ("test", "only tested"):
                clause = "only tested"
            elif before in ("EXISTS", "IN"):
                clause = "only tested"
        elif token == ")":
            clause, cases = frames.pop() if frames else ("code", [])
        elif word == "CASE":
            cases = [*cases, clause]
        elif cases and word in ("WHEN", "THEN", "ELSE", "END"):
            clause = "test" if word == "WHEN" else cases[-1]
            cases = cases[:-1] if word == "END" else cases
        elif clause == "only tested" and frames and word in _CLAUSE:
            continue                                         # a query whose result is only compared or counted
        elif word in _CLAUSE or token == ":=":
            if word == "SELECT" and clause == "test":
                clause = "only tested"                       # WHERE id = (SELECT MAX(id) ...)
            else:
                clause = _CLAUSE.get(word, "code")
        elif word in ("WHEN", "THEN", "ELSE", "UPDATE", "DELETE", "INSERT", "FOR"):
            clause = "test" if word == "WHEN" else "code"
        elif clause in _TAKEN and (token == "*" or _NAME.match(token)):
            scope = into if clause == "returning" else sources
            if token == "*":
                if before in ("SELECT", ",", "DISTINCT", "ALL", "UNIQUE") and after in ("FROM", "INTO", "BULK", ",", ""):
                    found |= {(f"{key}.{c}", c) for key in scope.values() for c in numbers.get(key, ())}
                continue
            if after == "(":
                continue
            parts, end = [token.lower()], at + 1
            while end + 1 < len(tokens) and tokens[end] == ".":
                parts.append(tokens[end + 1].lower())
                end += 2
            following = tokens[end].upper() if end < len(tokens) else ""
            if clause == "set" and following == "=" and before in ("SET", ","):
                continue                                     # the column that is filled
            if len(parts) == 1:
                if clause == "values" and not merge or before == "AS" or _is_alias(before, following):
                    continue
                keys = set(scope.values())
            else:
                keys = {scope[parts[-2]]} if parts[-2] in scope else set()
            column = parts[-1]
            for key in keys:
                columns = numbers.get(key, set())
                for name in sorted(columns) if column == "*" else [column] if column in columns or "*" in columns else []:
                    found.add((f"{key}.{name}", name if column == "*" else _output(tokens, end, column)))
    return found


def _is_alias(before: str, following: str) -> bool:
    return (before == ")" or bool(_NAME.match(before)) and before not in ("SELECT", "DISTINCT", "UNIQUE", "ALL", "PRIOR", "RETURNING",
                                                                       "THEN", "ELSE", "WHEN", "SET", "VALUES", "CASE", "RETURN",
                                                                       "CONNECT_BY_ROOT")
            ) and following in (",", "FROM", "INTO", "BULK", "")


def _output(tokens: list[str], end: int, column: str) -> str:
    """What a view calls the item that the column read at ``end`` belongs to."""
    depth, last = 0, column
    for token in tokens[end:]:
        depth += (token == "(") - (token == ")")
        if depth <= 0 and (token == "," or token.upper() in ("FROM", "INTO", "BULK")):
            break
        if _NAME.match(token) and depth <= 0:
            last = token.lower()
    return last


def own_reason(columns: str) -> str:
    return (f"{SIGN_OFF}it reads numbers that come from a sequence back from a table ({columns}): they can reach another table, where a "
            "row may already have them, and nothing checks that")


def dependant_reason(roots: Iterable[str], columns: Mapping[str, str]) -> str:
    roots = sorted(roots)
    more = f"; and {len(roots) - 3} more" if len(roots) > 3 else ""
    return (f"{SIGN_OFF}it depends on code that reads numbers from a sequence back from a table: "
            + "; ".join(f"{r} ({columns[r]})" for r in roots[:3]) + f"{more}. Nothing checks where they go")
