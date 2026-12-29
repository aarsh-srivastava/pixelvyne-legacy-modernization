"""Would Oracle refuse this package? Its body is compiled as one unit, so one bad routine makes all invalid.

PixelVyne converts, deploys and tests each routine of a package on its own. Without this module a routine passed
although Oracle would not compile the body it is in. ``check_packages`` looks for what makes Oracle refuse a
package, or what cannot be told apart from it:

* no specification, or no body for a specification that needs one; a specification that cannot be read;
* a routine or cursor the specification (or a forward declaration) announces and the body does not implement,
  or implements with other parameters or another return type;
* a name declared nowhere, in a routine, in a package-level declaration or in the initialisation section: a
  variable, type, column, table, function, exception; a private routine of another package;
* a procedure used as a function, a function called as a statement, a table or sequence called; a call with
  arguments the routine does not take; an assignment to an IN parameter or a constant;
* a declaration after the first routine, a name declared twice, a private routine used before its declaration;
* use of a view, function or procedure that is itself stopped or broken.

Oracle is never asked. What is valid Oracle and only unsupported here (dynamic SQL, MERGE, CONNECT BY, an Oracle
function without a rule) is not a problem of the package, so the other routines go on. Not checked: types of
values, number of INTO targets, privileges, the scope of a name inside one routine, and tables changed by ALTER.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from app.contracts import IRObject, ObjectType, make_unresolved_id, parse_object_id
from app.migration.features import mask_oracle
from app.migration.oracle_names import KEYWORDS, ORACLES_OWN, OWN_QUALIFIER
from app.parsers.dependency_analyzer import DependencyGraph
from app.parsers.oracle_parser import _DIRECTIVE, PackageBodyError, _BodyReader

_TOKEN = re.compile(r"'[^']*'|\"[^\"]*\"|\d+(?:\.(?!\.)\d*)?(?:[eE][+-]?\d+)?[dDfF]?(?![\w$#])|[\w$#]+"
                    r"|=>|:=|<<|>>|\.\.|\|\||[^\w\s]")
_HEADER = re.compile(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?PACKAGE\b(\s+BODY\b)?", re.I)
_VIEW = re.compile(r"^\s*CREATE\b.*?\bVIEW\s+[\w$#\".\s]+?(\([^)]*\))?\s+AS\s+((?:SELECT|WITH)\b.*?)[\s;/]*$", re.I | re.S)
_ROUTINES = ("FUNCTION", "PROCEDURE")
_CODE = (ObjectType.FUNCTION, ObjectType.PROCEDURE)
#: What stands before a statement.
_STARTERS = frozenset({"", ";", "BEGIN", "THEN", "ELSE", "LOOP", ">>"})
#: Words that end an expression, so that a name right after one is a column alias.
_VALUES = frozenset({"NULL", "SYSDATE", "SYSTIMESTAMP", "ROWNUM", "LEVEL", "USER", "UID", "ROWID", "END", "NEXTVAL",
                     "CURRVAL", "TRUE", "FALSE"})
#: Words that follow a name in an expression: "(x IS NULL" declares nothing.
_OPERATORS = frozenset({"BETWEEN", "AND", "OR", "IS", "NOT", "LIKE", "LIKEC", "LIKE2", "LIKE4", "MOD", "MULTISET",
                        "MEMBER", "SUBMULTISET", "THEN", "LOOP", "ELSE", "WHEN", "END", "ESCAPE", "AS", "FROM", "ORDER",
                        "PARTITION", "USING", "RETURN", "ASC", "DESC", "NULLS", "ON", "AT", "WHERE", "GROUP", "SET", "BY",
                        "INTO", "BULK", "RESPECT", "IGNORE", "OVER", "WITHIN", "UNION", "MINUS", "INTERSECT", "FORMAT"})
_TABLE_BEFORE = frozenset({"FROM", "JOIN", "INTO", "UPDATE", "USING", ",", "DELETE", "ONLY", "(", "TABLE"})
#: Query forms whose columns are not read here: every name in such a statement is accepted as a column.
_OPAQUE = frozenset({"PIVOT", "UNPIVOT", "MODEL", "MATCH_RECOGNIZE", "XMLTABLE", "JSON_TABLE", "TABLE", "VERSIONS",
                     "XMLNAMESPACES"})


@dataclass(frozen=True)
class Problem:
    """Why Oracle would refuse the package, or why that cannot be told. ``object_id``: the routine with the
    problem, or the package. ``line`` is in that object's own source (None: no single line)."""

    object_id: str
    detail: str
    line: int | None = None
    text: str | None = None
    name: str = ""            # what is missing or broken, for the unresolved id
    outside: bool = False     # the specification is wrong too: code outside the package cannot compile either


@dataclass(frozen=True)
class PackageChecks:
    problems: tuple[Problem, ...] = ()
    #: package id -> its routines
    members: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: broken package id -> the routines (or the package itself) that break it
    broken: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def reach(self, graph: DependencyGraph, root: str) -> set[str]:
        """What ``root`` stops: all that relies on it, and with a routine that breaks its package every other
        routine of that package and all that relies on those."""
        breaks = {i: package for package, ids in self.broken.items() for i in ids}
        found: set[str] = set()
        queue, opened = [root], set()
        while queue:
            node = queue.pop()
            reached = {node, *graph.downstream(node)}
            found |= reached
            for hit in reached:
                package = breaks.get(hit)
                if package is not None and package not in opened:
                    opened.add(package)
                    queue.extend(self.members[package])
        return found - {root}


# ---------------------------------------------------------------- reading


@dataclass(frozen=True)
class Heading:
    kind: str
    name: str                                       # canonical
    params: tuple[tuple[str, str, str, str], ...]   # (name, mode, type, default), as words
    returns: str
    flags: frozenset[str]

    def takes(self, positional: int, named: Iterable[str]) -> bool:
        names, named = [p[0] for p in self.params], list(named)
        if positional + len(named) > len(names) or len(set(named)) != len(named):
            return False
        given = {*names[:positional], *named}
        return len(given) == positional + len(named) and given <= set(names) and all(
            p[0] in given or p[3] for p in self.params)

    @property
    def types(self) -> tuple[str, ...]:
        return (self.kind, *(p[2] for p in self.params), self.returns)


@dataclass
class Item:
    """One package-level declaration or routine, as offsets in the section's text."""

    kind: str                  # variable, constant, type, cursor, exception, pragma, function, procedure
    name: str
    start: int
    end: int
    implemented: bool = False
    heading: Heading | None = None


@dataclass
class Section:
    text: str
    items: list[Item]
    initialisation: tuple[int, int] | None = None
    problem: tuple[str, int] | None = None


def _canonical(word: str) -> str:
    return word[1:-1] if word.startswith('"') else word.upper()


def _is_name(word: str) -> bool:
    return bool(word) and (word[0].isalpha() or word[0] in '_"$#')


def _words(text: str) -> list[re.Match]:
    return list(_TOKEN.finditer(text))


def _without_directives(masked: str) -> str:
    return _DIRECTIVE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), masked)


def _split(words: list[str], separator: str = ",") -> list[list[str]]:
    parts, depth = [[]], 0
    for word in words:
        depth += (word == "(") - (word == ")")
        if word == separator and depth == 0:
            parts.append([])
        else:
            parts[-1].append(word)
    return [p for p in parts if p]


def read_heading(text: str) -> Heading | None:
    """The heading of the routine that starts in ``text`` (masked)."""
    raw = [m.group() for m in _words(text)]
    start = next((i for i, w in enumerate(raw) if w.upper() in _ROUTINES), None)
    if start is None or start + 1 >= len(raw):
        return None
    kind, i = raw[start].upper(), start + 1
    while raw[i + 1:i + 2] == ["."] and i + 2 < len(raw):       # CREATE FUNCTION schema.name
        i += 2
    name, i, params = _canonical(raw[i]), i + 1, []
    if raw[i:i + 1] == ["("]:
        depth, j = 0, i
        while j < len(raw):
            depth += (raw[j] == "(") - (raw[j] == ")")
            if depth == 0:
                break
            j += 1
        for part in _split(raw[i + 1:j]):
            upper = [_canonical(w) if not w.startswith("'") else w for w in part]
            at = next((k for k, w in enumerate(upper) if w in (":=", "DEFAULT")), len(upper))
            mode, k = "", 1
            while k < at and upper[k] in ("IN", "OUT", "NOCOPY"):
                mode += upper[k] if upper[k] != "NOCOPY" else ""
                k += 1
            params.append((upper[0], mode or "IN", " ".join(upper[k:at]), " ".join(upper[at + 1:])))
        i = j + 1
    rest, depth = [], 0
    for word in raw[i:]:
        depth += (word == "(") - (word == ")")
        if depth == 0 and word.upper() in ("IS", "AS", ";"):
            break
        rest.append(word.upper() if not word.startswith('"') else word)
    returns = ""
    if rest[:1] == ["RETURN"]:
        stop = next((k for k, w in enumerate(rest) if k and w in (
            "DETERMINISTIC", "PIPELINED", "RESULT_CACHE", "PARALLEL_ENABLE", "AUTHID", "ACCESSIBLE", "AGGREGATE",
            "DEFAULT", "SQL_MACRO")), len(rest))
        returns = " ".join(rest[1:stop])
    return Heading(kind, name, tuple(params), returns, frozenset(rest) & {"PIPELINED", "RESULT_CACHE", "AGGREGATE"})


def read_section(text: str, body: bool) -> Section:
    """The declarations, routines and initialisation of one package specification or body (masked)."""
    section = Section(text, [])
    try:
        reader = _BodyReader(text)
        i = 0
        while reader.word(i) not in ("IS", "AS", ""):
            i += 1
        if not reader.word(i):
            raise PackageBodyError("the package", 0, "it has no IS or AS")
        name = reader.tokens[i - 1].group()
        for k in range(i):                          # the name stands after PACKAGE [BODY] [schema.]
            if reader.words[k] == "PACKAGE":
                k += 1 + (reader.word(k + 1) == "BODY")
                name = reader.tokens[k + 2 if reader.word(k + 1) == "." else k].group()
                break
        i += 1
        while reader.word(i) not in ("BEGIN", "END", ""):
            first, start = i, reader.tokens[i].start()
            if reader.words[i] in _ROUTINES and i + 1 < len(reader.words):
                i, implemented = reader.routine(i)
                end = reader.tokens[i - 1].end()
                heading = read_heading(text[start:end])
                section.items.append(Item(reader.words[first].lower(), heading.name if heading else "", start, end,
                                          implemented, heading))
                if implemented and not body:
                    raise PackageBodyError("", start, "a package specification holds the code of a routine")
            else:
                i = reader.after_semicolon(i)
                section.items.append(_declaration(text, start, reader.tokens[i - 1].end()))
        if reader.word(i) == "BEGIN":
            start = reader.tokens[i].start()
            i = reader.block_end(i, i, name)
            section.initialisation = (start, reader.tokens[i - 1].end())
            if not body:
                raise PackageBodyError("", start, "a package specification holds a BEGIN block")
        elif reader.word(i) == "END":
            reader.closing_name(i, i + 1, name)
        else:
            raise PackageBodyError("", reader.tokens[-1].start(), "it has no END")
    except PackageBodyError as exc:
        section.problem = (exc.problem, exc.start)
    return section


def _declaration(text: str, start: int, end: int) -> Item:
    raw = [m.group() for m in _words(text[start:end])]
    first, second = raw[0].upper(), (raw[1] if len(raw) > 1 else "")
    if first == "PRAGMA":
        return Item("pragma", "", start, end)
    if first in ("TYPE", "SUBTYPE", "CURSOR") and _is_name(second):
        return Item("cursor" if first == "CURSOR" else "type", _canonical(second), start, end,
                    implemented="IS" in (w.upper() for w in raw))
    kind = {"CONSTANT": "constant", "EXCEPTION": "exception"}.get(second.upper(), "variable")
    return Item(kind, _canonical(raw[0]), start, end)


# ---------------------------------------------------------------- the upload


class _World:
    """The names of the upload, by schema; upper case, as Oracle stores unquoted names. A quoted name that
    differs only in case is accepted here: the parser's NameResolver decides about those."""

    def __init__(self, objects: list[IRObject]):
        self.objects = {o.object_id: o for o in objects}
        self.schemas: dict[str, dict[str, list[IRObject]]] = defaultdict(lambda: defaultdict(list))
        self.headings: dict[str, Heading | None] = {}
        self.sections: dict[str, dict[str, Section]] = {}
        self.columns: dict[str, frozenset[str] | None] = {}
        for obj in objects:
            schema = parse_object_id(obj.object_id).schema.upper()
            if obj.package is None and obj.type is not ObjectType.TRIGGER:
                self.schemas[schema][obj.name.upper()].append(obj)
            if obj.type is ObjectType.PACKAGE:
                self.sections[obj.object_id] = _sections(obj.source_code)
        for obj in objects:
            if obj.type is ObjectType.TABLE:
                self.columns[obj.object_id] = _table_columns(obj.source_code)
            elif obj.type is ObjectType.VIEW:
                self.columns[obj.object_id] = _view_columns(obj.source_code)
            elif obj.type in _CODE and obj.package is None:
                try:
                    self.headings[obj.object_id] = read_heading(mask_oracle(obj.source_code))
                except ValueError:
                    self.headings[obj.object_id] = None

    def find(self, schema: str, name: str) -> list[IRObject]:
        found = self.schemas.get(schema)
        return found.get(name.upper(), []) if found else []


def _sections(source: str) -> dict[str, Section]:
    """{"spec": ..., "body": ...} of a package; {} when its text cannot be read."""
    try:
        masked = _without_directives(mask_oracle(source, keep_positions=True))
    except ValueError:
        return {}
    headers = list(_HEADER.finditer(masked))
    found = {}
    for header, following in zip(headers, [*headers[1:], None], strict=True):
        end = following.start() if following else len(masked)
        text = " " * header.start() + masked[header.start():end]          # offsets stay those of the source
        found["body" if header.group(1) else "spec"] = read_section(text, bool(header.group(1)))
    return found


def _table_columns(source: str) -> frozenset[str] | None:
    """Upper-case column names; None when they are not listed (CREATE TABLE ... AS SELECT)."""
    try:
        words = [m.group() for m in _words(mask_oracle(source))]
    except ValueError:
        return None
    if "(" not in words or "AS" in (w.upper() for w in words[:words.index("(")]):
        return None
    opening, depth, end = words.index("("), 0, len(words)
    for i in range(opening, len(words)):
        depth += (words[i] == "(") - (words[i] == ")")
        if depth == 0:
            end = i
            break
    parts = _split(words[opening + 1:end])
    named = {_canonical(p[0]).upper() for p in parts if _is_name(p[0]) and p[0].upper() not in (
        "CONSTRAINT", "PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "SUPPLEMENTAL", "SCOPE", "REF")}
    return frozenset(named) or None


def _view_columns(source: str) -> frozenset[str] | None:
    import sqlglot

    match = _VIEW.match(source)
    if not match:
        return None
    if match.group(1):
        return frozenset(_canonical(c.split()[0]).upper() for c in match.group(1)[1:-1].split(",") if c.strip())
    try:
        names = sqlglot.parse_one(match.group(2), read="oracle").named_selects
    except Exception:  # noqa: BLE001 - its columns are not known, so none is reported as missing
        return None
    return None if not names or "*" in names else frozenset(n.upper() for n in names)


# ---------------------------------------------------------------- names in code


@dataclass
class _Package:
    """The package some code belongs to: its names, and where each one can first be used."""

    name: str
    spec: dict[str, list[Item]]
    body: dict[str, list[Item]]


def _by_name(section: Section | None) -> dict[str, list[Item]]:
    names: dict[str, list[Item]] = defaultdict(list)
    for item in section.items if section else ():
        if item.name:
            names[item.name.upper()].append(item)
    return names


class _Code:
    """Checks the names in one piece of masked code: a routine, a declaration or an initialisation section."""

    def __init__(self, world: _World, schema: str, package: _Package | None, text: str, *, at: int = 0,
                 in_spec: bool = False):
        """``at``: where the code starts in the package; what is declared later cannot be used there, and the
        specification (``in_spec``) does not see the body."""
        self.world, self.schema, self.package, self.at, self.in_spec = world, schema, package, at, in_spec
        matches = _words(text)
        self.raw = [m.group() for m in matches]
        self.up = [w if w[0] in "\"'" else w.upper() for w in self.raw]
        self.starts = [m.start() for m in matches]
        self.found: list[tuple[int, str, str]] = []             # (offset, detail, name)
        self.locals: dict[str, set[str]] = defaultdict(set)     # name -> kinds
        self.row_of: dict[str, str] = {}                        # record variable -> table id of its %ROWTYPE
        self.region = [-1] * len(self.raw)
        self.queries: list[dict] = []
        self._find_queries()
        self._declare()

    def word(self, i: int) -> str:
        return self.up[i] if 0 <= i < len(self.up) else ""

    # -- what the code declares

    def _declare(self) -> None:
        for i, word in enumerate(self.up):
            if self.region[i] >= 0:            # FROM t a, u b: "u b" declares nothing
                continue
            following, before = self.word(i + 1), self.word(i - 1)
            if word == "<<" and self.word(i + 2) == ">>":
                self._local(i + 1, "label")
            elif word in ("CURSOR", "TYPE", "SUBTYPE") and before != "%" and _is_name(following):
                self._local(i + 1, word.lower())
            elif word in _ROUTINES and _is_name(following):
                self._local(i + 1, word.lower())
            elif word == "FOR" and self.word(i + 2) == "IN":
                self._local(i + 1, "index")
            elif _is_name(word) and before in (";", "IS", "AS", "DECLARE", ",", "(") and (
                    word.startswith('"') or word not in KEYWORDS or following in ("NUMBER", "VARCHAR2", "DATE")):
                kind = self._declared_kind(i)
                if kind:
                    self._local(i, kind)

    def _local(self, i: int, kind: str) -> None:
        self.locals[_canonical(self.raw[i])].add(kind)

    def _declared_kind(self, i: int) -> str | None:
        after = self.word(i + 1)
        if after == "CONSTANT":
            return "constant"
        if after == "EXCEPTION":
            return "exception"
        if after in ("IN", "OUT", "NOCOPY"):
            if after == "IN" and self.word(i + 2) == "(":
                return None
            return "variable" if "OUT" in (after, self.word(i + 2)) else "in"
        if not _is_name(after) or after in _OPERATORS or after in _ROUTINES:
            return None
        end = i + 1
        while self.word(end + 1) == ".":
            end += 2
        if self.word(end + 1) == "%" and self.word(end + 2) == "ROWTYPE":
            name, parts = _canonical(self.raw[i]), [_canonical(w) for w in self.raw[i + 1:end + 1] if w != "."]
            table = self._table(parts)
            if table is not None:
                self.row_of[name] = table.object_id
        inside = self.up[:i].count("(") > self.up[:i].count(")")
        return "in" if inside and self._in_heading(i) else "variable"

    def _in_heading(self, i: int) -> bool:
        """Whether word ``i`` is a parameter without a mode (IN by default): its bracket follows a routine's name."""
        depth = 0
        for k in range(i - 1, -1, -1):
            depth += (self.up[k] == ")") - (self.up[k] == "(")
            if depth < 0:
                return self.word(k - 2) in _ROUTINES
        return False

    # -- SQL statements inside the code

    def _table(self, parts: list[str]) -> IRObject | None:
        schema, name = (parts[0].upper(), parts[1]) if len(parts) == 2 else (self.schema, parts[0])
        return next((o for o in self.world.find(schema, name) if o.type in (ObjectType.TABLE, ObjectType.VIEW)), None)

    def _find_queries(self) -> None:
        i = 0
        while i < len(self.up):
            word = self.up[i]
            if word in ("SELECT", "INSERT", "UPDATE", "DELETE", "MERGE") and self.word(i - 1) not in (".", "FOR") or (
                    word == "SELECT" and self.word(i - 1) == "FOR") or (
                    word == "WITH" and (self.word(i + 2) == "AS" or self.word(i + 2) == "(")):
                end, depth = i, 0
                while end < len(self.up) and self.up[end] != ";":
                    depth += (self.up[end] == "(") - (self.up[end] == ")")
                    if depth < 0:
                        break
                    end += 1
                self._read_query(i, end)
                i = end
            i += 1

    def _read_query(self, start: int, end: int) -> None:
        number = len(self.queries)
        self.region[start:end] = [number] * (end - start)
        aliases: dict[str, set[str | None]] = defaultdict(set)      # alias -> table ids (None: not a table)
        tables: set[str] = set()
        opaque = False
        i = start
        while i < end:
            word, before = self.up[i], self.word(i - 1)
            if word in _OPAQUE and self.word(i + 1) in ("(", "BETWEEN", "PARTITION", "RETURN", "DIMENSION", "INCLUDE",
                                                         "EXCLUDE", "XML", "IGNORE", "KEEP"):
                opaque = True
            if word in (")",) or not (_is_name(word) or word[0].isdigit() or word[0] == "'"):
                last = i
            else:
                last = i
                while self.word(last + 1) == "." and last + 2 < end:
                    last += 2
            if _is_name(word) and before != "." and (word.startswith('"') or word not in ORACLES_OWN):
                if self.word(i + 1) == "AS" and self.word(i + 2) == "(":              # WITH q AS (
                    aliases[_canonical(self.raw[i])].add(None)
                elif before in ("WITH", ",") and self.word(i + 1) == "(":             # WITH q (a, b) AS (
                    close = self._closing(i + 1)
                    if self.word(close + 1) == "AS" and self.word(close + 2) == "(":
                        for k in range(i, close):
                            if _is_name(self.raw[k]):
                                aliases[_canonical(self.raw[k])].add(None)
                table = self._table([_canonical(w) for w in self.raw[i:last + 1] if w != "."]) \
                    if before in _TABLE_BEFORE and last - i <= 2 else None
                if table is not None:
                    tables.add(table.object_id)
                    alias = last + 1
                    if self.word(alias) == "@":        # another database: its columns are unknown
                        opaque, alias = True, alias + 2
                        while self.word(alias) == ".":
                            alias += 2
                        last = alias - 1
                    alias += self.word(alias) == "AS"
                    if alias < end and _is_name(self.raw[alias]) and self.word(alias) not in KEYWORDS:
                        aliases[_canonical(self.raw[alias])].add(table.object_id)
                        i = alias
                    i = max(i, last) + 1
                    continue
                if before in ("FROM", "JOIN") and _canonical(self.raw[i]) not in aliases:
                    opaque = True                      # a table this upload does not have: its columns are unknown
            ends_value = (word == ")" or word[0].isdigit() or word[0] == "'" or word in _VALUES or word == "AS"
                          or _is_name(word) and (word.startswith('"') or word not in ORACLES_OWN))
            following = self.word(last + 1)
            if ends_value and last + 1 < end and _is_name(following) and (
                    following.startswith('"') or following not in KEYWORDS):
                aliases[_canonical(self.raw[last + 1])].add(None)
            i = last + 1
        columns = {self.world.columns.get(t) for t in tables}
        self.queries.append({"aliases": aliases, "tables": tables, "opaque": opaque or None in columns,
                             "columns": frozenset().union(*(c for c in columns if c))})

    def _closing(self, i: int) -> int:
        depth = 0
        for k in range(i, len(self.up)):
            depth += (self.up[k] == "(") - (self.up[k] == ")")
            if depth == 0:
                return k
        return len(self.up)

    # -- the check

    def problem(self, i: int, detail: str, name: str) -> None:
        self.found.append((self.starts[i], detail, name))

    def check(self) -> list[tuple[int, str, str]]:
        i = 0
        while i < len(self.up):
            word = self.up[i]
            if word == "PRAGMA":
                while i < len(self.up) and self.up[i] != ";":
                    i += 1
            elif _is_name(word) and not word.startswith("$$"):
                i = self._name(i)
                continue
            i += 1
        return self.found

    def _name(self, i: int) -> int:
        last = i
        while self.word(last + 1) == "." and _is_name(self.word(last + 2)):
            last += 2
        before, after = self.word(i - 1), self.word(last + 1)
        parts = [_canonical(w) for w in self.raw[i:last + 1] if w != "."]
        written = ".".join(w for w in self.raw[i:last + 1] if w != ".")
        if before == ":" and self.word(i - 2) != ":":
            self.problem(i, f"uses the bind variable :{written}, which stored code of a package cannot have", written)
            return last + 1
        if before in (".", "%", "@", "<<") or after in ("=>", "@") or before == "END" and after == ";":
            return last + 1
        if self.up[i] in _ROUTINES or before in _ROUTINES:
            return last + 1
        if before == "SAVEPOINT" or before == "TO" and self.word(i - 2) in ("ROLLBACK", "WORK"):
            return last + 1
        head, quoted = parts[0], self.raw[i].startswith('"')
        if not quoted and head not in self.locals:
            if len(parts) == 1 and head in ORACLES_OWN and not self._uploaded_routine(head):
                return last + 1
            if len(parts) > 1 and (OWN_QUALIFIER.match(head) or head == "SQL"):
                return last + 1
        detail = self._resolve(i, last, parts, written)
        if detail:
            self.problem(i, detail, ".".join(parts))
        return last + 1

    def _uploaded_routine(self, name: str) -> bool:
        return any(o.type in _CODE for o in self.world.find(self.schema, name))

    def _undeclared(self, written: str) -> str:
        return (f"uses {written}, which is declared nowhere that PixelVyne can see: not in the routine, not in the "
                "package, not in the upload")

    def _resolve(self, i: int, last: int, parts: list[str], written: str) -> str | None:
        """None when the name is declared and used as what it is; else what is wrong."""
        head = parts[0]
        query = self.queries[self.region[i]] if self.region[i] >= 0 else None
        if query is not None:
            if len(parts) > 1 and head in query["aliases"]:
                return self._column(query, query["aliases"][head], parts[1], written)
            table = self._table(parts[:1]) if len(parts) == 2 else self._table(parts[:2]) if len(parts) == 3 else None
            if table is not None and table.object_id in query["tables"] and head not in self.locals:
                return self._column(query, {table.object_id}, parts[-1], written)
            if len(parts) == 1 and head in query["aliases"]:
                return None
        if head in self.locals:
            return self._local_use(i, last, parts, written)
        if query is not None and len(parts) == 1:
            if head.upper() in query["columns"] or query["opaque"] and self.word(last + 1) != "(":
                return None
        package = self.package
        if package is not None:
            if head.upper() == package.name.upper() and len(parts) > 1:
                return self._member(package, parts[1], i, last, written, inside=True)
            if package.spec.get(head.upper()) or package.body.get(head.upper()):
                return self._member(package, head, i, last, written, inside=True)
        rest, schema = parts, self.schema
        if len(parts) > 1 and not self.world.find(self.schema, head) and head.upper() in self.world.schemas:
            rest, schema = parts[1:], head.upper()
            if package is not None and schema == self.schema and rest[0].upper() == package.name.upper():
                return self._member(package, rest[1], i, last, written, inside=True) if len(rest) > 1 else None
        return self._object(schema, rest, i, last, written, query)

    def _column(self, query: dict, tables: set[str | None], column: str, written: str) -> str | None:
        column = column.upper()
        if query["opaque"] or column in ORACLES_OWN:
            return None
        known = [self.world.columns.get(t) if t else None for t in tables]
        if None in known:                            # a subquery's columns: any name of the statement
            known.append(query["columns"] | {a.upper() for a in query["aliases"]})
        if any(k is not None and column in k for k in known):
            return None
        return f"uses {written}, and the upload declares no such column"

    def _local_use(self, i: int, last: int, parts: list[str], written: str) -> str | None:
        kinds, after = self.locals[parts[0]], self.word(last + 1)
        if len(parts) == 1 and after == ":=" and self.word(i - 1) in _STARTERS:
            if kinds == {"in"}:
                return f"assigns to {written}, which is an IN parameter (PLS-00363)"
            if kinds == {"constant"}:
                return f"assigns to {written}, which is a constant (PLS-00363)"
        if len(parts) == 2 and kinds == {"variable"} and parts[0] in self.row_of:
            columns = self.world.columns.get(self.row_of[parts[0]])
            if columns is not None and parts[1].upper() not in columns:
                return f"uses {written}, and {self.world.objects[self.row_of[parts[0]]].name} has no such column"
        return None

    def _statement(self, i: int, last: int) -> bool:
        """Whether the name at ``i`` is called as a statement: it starts one, and its call ends it."""
        end = self._closing(last + 1) if self.word(last + 1) == "(" else last
        return self.region[i] < 0 and self.word(i - 1) in _STARTERS and self.word(end + 1) in (";", "")

    def _call(self, i: int, last: int, written: str, headings: list[Heading | None]) -> str | None:
        """Whether the use at ``i`` of a routine with one of ``headings`` can compile."""
        if None in headings:
            return f"uses {written}, whose heading PixelVyne cannot read"
        kinds = {h.kind for h in headings}
        if self._statement(i, last):
            if "PROCEDURE" not in kinds:
                return f"calls the function {written} as a statement (PLS-00221)"
            headings = [h for h in headings if h.kind == "PROCEDURE"]
        elif "FUNCTION" not in kinds:
            return f"uses the procedure {written} as a function (PLS-00222)"
        else:
            headings = [h for h in headings if h.kind == "FUNCTION"]
        positional, named = 0, []
        if self.word(last + 1) == "(":
            for argument in _split(self.up[last + 2:self._closing(last + 1)]):
                if argument[1:2] == ["=>"]:
                    named.append(_canonical(argument[0]))
                else:
                    positional += 1
        if not any(h.takes(positional, named) for h in headings):
            return f"calls {written} with arguments it does not take (PLS-00306)"
        return None

    def _member(self, package: _Package, name: str, i: int, last: int, written: str, *, inside: bool) -> str | None:
        """A name of a package, used from inside it or from outside."""
        public, private = package.spec.get(name.upper(), []), package.body.get(name.upper(), [])
        if not public and not private:
            return f"uses {written}, which package {package.name.lower()} does not declare"
        if not inside and not public:
            return f"uses {written}, which is private to package {package.name.lower()} (PLS-00302)"
        if inside and self.in_spec:
            if not public:
                return f"uses {written}, which only the package body declares"
            if all(item.start > self.at for item in public):
                return f"uses {written} before the specification declares it"
        elif inside and not public and all(item.start > self.at for item in private):
            return f"uses {written} before the package body declares it (PLS-00313)"
        items = public + private if inside else public
        routines = [item for item in items if item.kind in ("function", "procedure")]
        if routines:
            return self._call(i, last, written, [item.heading for item in routines])
        if self.word(last + 1) == ":=" and self.word(i - 1) in _STARTERS and items[0].kind == "constant":
            return f"assigns to {written}, which is a constant (PLS-00363)"
        return None

    def _object(self, schema: str, parts: list[str], i: int, last: int, written: str, query: dict | None) -> str | None:
        """A standalone object of the upload."""
        found = self.world.find(schema, parts[0])
        kinds = {o.type for o in found}
        if not found:
            return self._undeclared(written)
        after = self.word(last + 1)
        code = [o for o in found if o.type in _CODE]
        if code:
            return self._call(i, last, written, [self.world.headings.get(o.object_id) for o in code])
        if ObjectType.PACKAGE in kinds:
            if len(parts) < 2:
                return f"uses the package {written} as a value"
            sections = self.world.sections.get(found[0].object_id, {})
            if "spec" not in sections:
                return f"uses {written}, and the upload has no specification for that package"
            other = _Package(parts[0], _by_name(sections["spec"]), _by_name(sections.get("body")))
            return self._member(other, parts[1], i, last, written, inside=False)
        if ObjectType.SEQUENCE in kinds and not kinds & {ObjectType.TABLE, ObjectType.VIEW}:
            if len(parts) == 2 and parts[1] in ("NEXTVAL", "CURRVAL"):
                return None
            return f"uses the sequence {written} as something else"
        table = next(o for o in found if o.type in (ObjectType.TABLE, ObjectType.VIEW))
        if after == "%":
            columns = self.world.columns.get(table.object_id)
            if len(parts) == 1 or columns is None or parts[1].upper() in columns:
                return None
            return f"uses {written}, and the upload declares no such column"
        if query is not None and self.word(i - 1) in _TABLE_BEFORE and len(parts) == 1 and (
                after != "(" or self.word(i - 1) == "INTO"):
            return None
        if self.word(i - 1) == "TABLE" and len(parts) == 1 or after == "." and self.word(last + 2) == "*":
            return None                                            # LOCK TABLE t IN ... MODE; SELECT t.*
        return f"uses the {table.type.value} {written} as something else"


# ---------------------------------------------------------------- the checks


_NAME = r'(?:"[^"]+"|[\w$#]+)'
_AS_TABLE = re.compile(rf"\b(?:FROM|JOIN)\s+({_NAME})(?!\s*\.)(?![\w$#])", re.I)
_WITH_NAME = re.compile(rf"(?:\bWITH|,)\s*({_NAME})\s*(?:\([^()]*\)\s*)?AS\s*\(", re.I)
_FROM_ARGUMENT = re.compile(r"\b(?:EXTRACT|TRIM)\s*\((?:[^()]|\([^()]*\))*\)", re.I)


def not_a_table(source: str, reference: str) -> bool:
    """Whether a missing table is only a misread name: every use of it as a table is a WITH query of the same
    statement, or the argument of EXTRACT or TRIM (... FROM x). The routine stays stopped, as before, but that
    says nothing against its Oracle code, so its package goes on."""
    name = reference.rsplit(".", 1)[-1].upper()
    try:
        masked = _FROM_ARGUMENT.sub(" ", mask_oracle(source))
    except ValueError:
        return False
    if re.search(rf"\b(?:INTO|UPDATE|DELETE|USING)\s+\"?{re.escape(name)}\"?(?![\w$#])", masked, re.I):
        return False
    return all(name in {_canonical(w).upper() for w in _WITH_NAME.findall(statement)}
               for statement in masked.split(";")
               if name in {_canonical(t).upper() for t in _AS_TABLE.findall(statement)}) and \
        re.search(rf"\b(?:FROM|JOIN)\s+{_NAME}\s*\.\s*\"?{re.escape(name)}\"?(?![\w$#])", masked, re.I) is None


def check_packages(objects: Iterable[IRObject], graph: DependencyGraph,
                   stops: Mapping[str, Iterable[str]]) -> PackageChecks:
    """What breaks each package of the upload. ``stops``: the missing and external references of each object
    that has some; a package with one is broken already, so its other problems are not listed."""
    objects = list(objects)
    packages = [o for o in objects if o.type is ObjectType.PACKAGE]
    if not packages:
        return PackageChecks()
    world = _World(objects)
    stopped = {i for i, refs in stops.items() if not all(not_a_table(world.objects[i].source_code, r) for r in refs)}
    members = {p.object_id: tuple(sorted(o.object_id for o in objects if o.package == p.name and _same_schema(o, p)))
               for p in packages}
    owner = {m: p for p, ids in members.items() for m in ids}
    problems: list[Problem] = []
    breakers: dict[str, set[str]] = defaultdict(set)
    spec_broken: set[str] = set()
    for package in packages:
        in_members = {m for m in members[package.object_id] if m in stopped}
        found: list[Problem] = []
        if in_members:
            breakers[package.object_id] |= in_members
        elif package.object_id in stopped:
            breakers[package.object_id].add(package.object_id)
        else:
            found = _package_problems(world, package, [world.objects[m] for m in members[package.object_id]])
            problems += found
            breakers[package.object_id] |= {p.object_id for p in found}
        if any(p.outside for p in found) or package.object_id in stopped and not in_members:
            spec_broken.add(package.object_id)

    # What is invalid makes the package that uses it invalid. Code that uses a package needs only its specification.
    users: dict[str, set[str]] = defaultdict(set)
    for link in graph.links:
        users[link.target].add(link.source)
    broken_code = _broken_code(world, [o for o in objects if o.type in _CODE and o.package is None
                                       and o.object_id not in stopped])
    invalid = [i for i in [*stopped, *broken_code] if i not in owner and i not in members]
    invalid += [m for p in spec_broken for m in (p, *members[p])]
    seen = set(invalid)
    reason: dict[str, str] = {i: broken_code.get(i, "") for i in invalid}
    while invalid:
        node = invalid.pop()
        for user in sorted(users[node]):
            if user in members:
                if not any(m in users[node] for m in members[user]) and node not in members[user]:
                    _inherit(user, user, node, reason, breakers, problems, stopped)
            elif user in owner:
                if owner.get(node) != owner[user] and node != owner[user]:
                    _inherit(owner[user], user, node, reason, breakers, problems, stopped)
            elif user not in seen and world.objects[user].type is not ObjectType.TRIGGER:
                seen.add(user)
                reason[user] = f"it uses {node}: {reason[node]}" if reason.get(node) else ""
                invalid.append(user)
    return PackageChecks(tuple(dict.fromkeys(problems)), members,
                         {p: tuple(sorted(ids)) for p, ids in breakers.items() if ids})


def _inherit(package: str, user: str, node: str, reason: Mapping[str, str], breakers: dict[str, set[str]],
             problems: list[Problem], stopped: set[str]) -> None:
    breakers[package].add(user)
    if reason.get(node) and user not in stopped:       # readiness does not stop ``node`` itself, so say why here
        problems.append(Problem(user, f"uses {node}, which Oracle would not compile: {reason[node]}",
                                name=node.split(".", 1)[1].split("(")[0]))


def _same_schema(a: IRObject, b: IRObject) -> bool:
    return parse_object_id(a.object_id).schema == parse_object_id(b.object_id).schema


def _broken_code(world: _World, routines: list[IRObject]) -> dict[str, str]:
    """Standalone functions and procedures with an undeclared or misused name, and the first one. They are judged
    on their own as before; this only decides whether a package that uses one can compile."""
    found = {}
    for obj in routines:
        try:
            masked = _without_directives(mask_oracle(obj.source_code, keep_positions=True))
        except ValueError:
            found[obj.object_id] = "its source cannot be read"
            continue
        start = re.search(r"\b(?:FUNCTION|PROCEDURE)\b", masked, re.I)
        heading = re.compile(r"\s+(?:(?:\"[^\"]+\"|[\w$#]+)\s*\.\s*)?").match(masked, start.end()) if start else None
        if heading is None:
            continue
        text = "FUNCTION " + masked[heading.end():]
        text = re.sub(r"\bAUTHID\s+(?:CURRENT_USER|DEFINER)\b", " ", text, count=1, flags=re.I)
        schema = parse_object_id(obj.object_id).schema.upper()
        problems = _Code(world, schema, None, text).check()
        if problems:
            found[obj.object_id] = f"it {problems[0][1]}"
    return found


def _package_problems(world: _World, package: IRObject, members: list[IRObject]) -> list[Problem]:
    sections = world.sections[package.object_id]
    spec, body = sections.get("spec"), sections.get("body")
    source = package.source_code
    lines_known = source.count("\n") + 1
    found: list[Problem] = []
    owner_of = {(m.type.value, m.name.upper()): m for m in members}

    def add(detail: str, offset: int | None, name: str, item: Item | None = None, outside: bool = False) -> None:
        member = owner_of.get((item.kind, item.name.upper())) if item is not None and item.implemented else None
        if member is not None and offset is not None:
            line = source.count("\n", source.rfind("\n", 0, item.start) + 1, offset) + 1
            lines = member.source_code.splitlines()
            text = " ".join(lines[line - 1].split()) if line <= len(lines) else ""
            found.append(Problem(member.object_id, detail, line if text else None, text or None, name))
            return
        # The two parts of a package may be in two files, so only a line of the first part is certain.
        first_part = offset is not None and len(_HEADER.findall(source[:offset])) <= 1
        line = source.count("\n", 0, offset) + 1 if first_part and offset is not None else None
        text = " ".join(source.splitlines()[line - 1].split()) if line and line <= lines_known else ""
        found.append(Problem(package.object_id, detail, line if text else None, text or None, name, outside))

    if not sections:
        add("the package cannot be read", None, package.name, outside=True)
        return found
    if spec is None:
        add(f"the upload has the body of package {package.name} but not its specification, and Oracle compiles no "
            "body without one", None, f"{package.name}.specification", outside=True)
    for part, title in ((spec, "specification"), (body, "body")):
        if part is not None and part.problem is not None:
            add(f"the {title} of package {package.name} cannot be read: {part.problem[0]}", part.problem[1],
                f"{package.name}.{title}", outside=part is spec)
    if any(part is not None and part.problem is not None for part in (spec, body)):
        return found

    names = _Package(package.name, _by_name(spec), _by_name(body))
    _check_announced(package, spec, body, add)
    _check_declared_twice(spec, body, add)
    schema = parse_object_id(package.object_id).schema.upper()

    def check(text: str, offset: int, at: int, item: Item | None = None, in_spec: bool = False) -> None:
        for start, detail, name in _Code(world, schema, names, text, at=at, in_spec=in_spec).check():
            add(detail, offset + start, name, item, in_spec)

    for part in (spec, body):
        for item in part.items if part is not None else ():
            check(part.text[item.start:item.end], item.start, item.start, item, part is spec)
    if body is not None and body.initialisation is not None:
        start, end = body.initialisation
        check(body.text[start:end], start, end)
    return found


def _check_announced(package: IRObject, spec: Section | None, body: Section | None, add) -> None:
    """Every routine and cursor that is announced has its implementation, with the same heading."""
    implemented = [i for i in body.items if i.implemented and i.heading] if body else []
    announced = [i for i in spec.items if i.heading] if spec else []
    taken: set[int] = set()
    for item in [*announced, *(i for i in (body.items if body else ()) if i.heading and not i.implemented)]:
        same = [i for i in implemented if i.name == item.name and i.kind == item.kind]
        match = next((i for i in same if _conforms(item.heading, i.heading)
                      and (item not in announced or id(i) not in taken)), None)
        what = f"{item.kind} {item.name.lower()}"
        path = f"{package.name}.{item.name}"
        if match is not None:
            if item in announced:
                taken.add(id(match))
        elif body is None:
            add(f"the specification declares {what}, and the upload has no body for package {package.name}",
                item.start, path)
        elif same:
            add(f"{what} is declared and implemented with different headings, so Oracle refuses the body (PLS-00323)",
                same[0].start, path, same[0])
        else:
            add(f"{what} is declared, but the body of package {package.name} does not implement it (PLS-00323)",
                item.start, path)
    for item in [*(spec.items if spec else ()), *(body.items if body else ())]:
        if item.heading is not None and item.kind == "function" and not item.heading.returns:
            add(f"function {item.name.lower()} has no return type", item.start, f"{package.name}.{item.name}", item)
        if item.heading is not None and item.kind == "procedure" and item.heading.returns:
            add(f"procedure {item.name.lower()} has a return type", item.start, f"{package.name}.{item.name}", item)
    cursors = {i.name for i in body.items if i.kind == "cursor" and i.implemented} if body else set()
    for item in spec.items if spec else ():
        if item.kind == "cursor" and not item.implemented and item.name not in cursors:
            add(f"cursor {item.name.lower()} is declared, but no body defines it", item.start, f"{package.name}.{item.name}")


def _conforms(announced: Heading, implemented: Heading) -> bool:
    if (announced.returns, announced.flags, len(announced.params)) != (
            implemented.returns, implemented.flags, len(implemented.params)):
        return False
    return all(a[:3] == b[:3] and (not b[3] or a[3] == b[3])
               for a, b in zip(announced.params, implemented.params, strict=True))


def _check_declared_twice(spec: Section | None, body: Section | None, add) -> None:
    routine_seen = None
    for part in (spec, body):
        seen: dict[str, Item] = {}
        for item in part.items if part is not None else ():
            if part is body and item.kind not in ("function", "procedure", "pragma", "cursor") and routine_seen:
                add(f"{item.name.lower()} is declared after a routine; Oracle takes no such declaration there "
                    "(PLS-00103)", item.start, item.name)
            if part is body and item.implemented and item.heading:
                routine_seen = item
            if not item.name:
                continue
            earlier = seen.get(item.name)
            if earlier is None and part is body and spec is not None:
                earlier = next((i for i in spec.items if i.name == item.name
                                and not (i.heading and item.heading)
                                and not (i.kind == item.kind == "cursor" and not i.implemented)), None)
            if earlier is not None and not (earlier.heading and item.heading and not (
                    earlier.implemented == item.implemented
                    and earlier.heading.types == item.heading.types)):
                add(f"{item.name.lower()} is declared more than once in the package (PLS-00371)", item.start, item.name,
                    outside=part is spec)
            seen.setdefault(item.name, item)


def unresolved_id(problem: Problem, package: str, schema: str) -> str:
    """The id of what is missing or broken, for blocked_by: the contract takes only ids there."""
    last = problem.name.rsplit(".", 1)[-1].replace('"', "").lower()
    for path in (f"{schema}.{package}.{last}", f"{schema}.{package}"):
        try:
            return make_unresolved_id(path, default_schema=schema)
        except ValueError:                       # "My name" cannot be part of an id
            continue
    raise ValueError(f"no id for a problem of package {package}")
