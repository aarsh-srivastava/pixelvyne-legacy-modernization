"""May the routines of a package pass? Oracle compiles its body as one unit, so one bad routine makes all invalid.

PixelVyne converts, deploys and tests each routine of a package on its own. Without this module a routine passed
although Oracle would not compile the body it is in. A list of what Oracle refuses is never complete, so
``check_packages`` turns it round: the routines of a package go on only when

* the specification and the body are in the upload and announce and implement the same routines and cursors;
* ``package_reader`` understands every routine, every declaration and the initialisation section completely, and every
  view, routine and other specification that they use.

Everything else stops the whole package for a person, with the first place that was not understood. So valid Oracle
in a form the reader does not know stops the package too: it cannot be told from invalid code. Oracle is never asked.
The tables and sequences it uses are read as strictly (package_ddl), with what the scripts do to them after their CREATE.
Not checked: the types of plain values and privileges.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from app.contracts import IRObject, ObjectType, make_unresolved_id, parse_object_id
from app.migration.features import mask_oracle
from app.migration.package_reader import NotUnderstood, World, package_scope, read_body
from app.parsers.dependency_analyzer import DependencyGraph
from app.parsers.oracle_parser import PackageBodyError, _BodyReader

_TOKEN = re.compile(r"'[^']*'|\"[^\"]*\"|\d+(?:\.(?!\.)\d*)?(?:[eE][+-]?\d+)?[dDfF]?(?![\w$#])|[\w$#]+"
                    r"|=>|:=|<<|>>|\.\.|\|\||[^\w\s]")
_HEADER = re.compile(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?PACKAGE\b(\s+BODY\b)?", re.I)
_ROUTINES = ("FUNCTION", "PROCEDURE")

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

    def reach(self, downstream: Callable[[str], Iterable[str]], root: str) -> set[str]:
        """What ``root`` stops: all that relies on it (``downstream``), and with a routine that breaks its package every other
        routine of that package and all that relies on those."""
        breaks = {i: package for package, ids in self.broken.items() for i in ids}
        found: set[str] = set()
        queue, opened = [root], set()
        while queue:
            node = queue.pop()
            reached = {node, *downstream(node)}
            found |= reached
            for hit in reached:
                package = breaks.get(hit)
                if package is not None and package not in opened:
                    opened.add(package)
                    queue.extend(self.members[package])
        return found - {root}


# ---------------------------------------------------------------- reading


@dataclass
class Item:
    """One package-level declaration or routine, as offsets in the section's text."""

    kind: str                  # variable, constant, type, cursor, exception, pragma, function, procedure
    name: str
    start: int
    end: int
    implemented: bool = False
    heading: int = 0           # where a routine's heading ends

    @property
    def routine(self) -> bool:
        return self.kind in ("function", "procedure")


@dataclass
class Section:
    text: str
    items: list[Item]
    initialisation: tuple[int, int] | None = None
    problem: tuple[str, int] | None = None


def _canonical(word: str) -> str:
    return word[1:-1] if word.startswith('"') else word.upper()


def _words(text: str) -> list[re.Match]:
    return list(_TOKEN.finditer(text))


def _heading_end(text: str, start: int, end: int) -> int:
    """Where the heading of the routine at ``start`` ends: at IS, AS or the semicolon outside brackets (masked)."""
    depth = 0
    for match in _TOKEN.finditer(text, start, end):
        word = match.group().upper()
        depth += (word == "(") - (word == ")")
        if depth == 0 and word in ("IS", "AS", ";"):
            return match.start()
    return end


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
                section.items.append(Item(reader.words[first].lower(), _canonical(reader.tokens[first + 1].group()), start,
                                          end, implemented, _heading_end(text, start, end)))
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
    if first in ("TYPE", "SUBTYPE", "CURSOR") and second:
        return Item("cursor" if first == "CURSOR" else "type", _canonical(second), start, end,
                    implemented="IS" in (w.upper() for w in raw), heading=_heading_end(text, start, end))
    kind = {"CONSTANT": "constant", "EXCEPTION": "exception"}.get(second.upper(), "variable")
    return Item(kind, _canonical(raw[0]), start, end)


def _sections(source: str) -> dict[str, Section]:
    """{"spec": ..., "body": ...} of a package; {} when its text cannot be read."""
    try:
        masked = mask_oracle(source, keep_positions=True)
    except ValueError:
        return {}
    headers = list(_HEADER.finditer(masked))
    found = {}
    for header, following in zip(headers, [*headers[1:], None], strict=True):
        end = following.start() if following else len(masked)
        text = " " * header.start() + masked[header.start():end]          # offsets stay those of the source
        found["body" if header.group(1) else "spec"] = read_section(text, bool(header.group(1)))
    return found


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
                   stops: Mapping[str, Iterable[str]], changes=None) -> PackageChecks:
    """What breaks each package of the upload. ``stops``: the missing and external references of each object
    that has some; a package with one is broken already, so its other problems are not listed. ``changes``: what the
    scripts do to uploaded objects after their CREATE (package_ddl.changes)."""
    objects = list(objects)
    packages = [o for o in objects if o.type is ObjectType.PACKAGE]
    if not packages:
        return PackageChecks()
    world, by_id = World(objects, changes), {o.object_id: o for o in objects}
    sections = {p.object_id: _sections(p.source_code) for p in packages}
    for package in packages:
        spec = sections[package.object_id].get("spec")
        world.package_specs[package.object_id] = (package.source_code, spec.text) if spec is not None else None
    stopped = {i for i, refs in stops.items() if not all(not_a_table(by_id[i].source_code, r) for r in refs)}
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
            found = _package_problems(world, package, sections[package.object_id],
                                      [by_id[m] for m in members[package.object_id]])
            problems += found
            breakers[package.object_id] |= {p.object_id for p in found}
        if any(p.outside for p in found) or package.object_id in stopped and not in_members:
            spec_broken.add(package.object_id)

    # What is stopped or invalid makes the package that uses it invalid. Code that uses a package needs only its
    # specification. (Used code that is not stopped but not understood is a problem the reader finds itself.)
    users: dict[str, set[str]] = defaultdict(set)
    for link in graph.links:
        users[link.target].add(link.source)
    invalid = [i for i in stopped if i not in owner and i not in members]
    invalid += [m for p in spec_broken for m in (p, *members[p])]
    seen = set(invalid)
    while invalid:
        node = invalid.pop()
        for user in sorted(users[node]):
            if user in members:
                if not any(m in users[node] for m in members[user]) and node not in members[user]:
                    breakers[user].add(user)
            elif user in owner:
                if owner.get(node) != owner[user] and node != owner[user]:
                    breakers[owner[user]].add(user)
            elif user not in seen and by_id[user].type is not ObjectType.TRIGGER:
                seen.add(user)
                invalid.append(user)
    _first_use(graph, breakers, members, owner, seen, used_at_first(objects, graph, members, sections))
    return PackageChecks(tuple(dict.fromkeys(problems)), members,
                         {p: tuple(sorted(ids)) for p, ids in breakers.items() if ids})


def _first_use(graph: DependencyGraph, breakers: dict[str, set[str]], members: Mapping[str, tuple[str, ...]],
               owner: Mapping[str, str], invalid: set[str], first: Mapping[str, frozenset[str]]) -> None:
    """The start values and the BEGIN block of a package run before any of its routines: when they use something
    that is broken, directly or not, no routine of the package works."""
    uses: dict[str, set[str]] = defaultdict(set)
    for link in graph.links:
        uses[link.source].add(link.target)
    changed = True
    while changed:
        changed = False
        broken = {p for p, ids in breakers.items() if ids}
        bad = invalid | broken | {m for p in broken for m in members[p]}
        for package in members.keys() - broken:
            found = set(first[package])
            queue = list(found)
            while queue:
                node = queue.pop()
                following = first.get(node, uses[node]) | ({owner[node]} if node in owner else set())
                queue += following - found
                found |= following
            if found & bad:
                breakers[package] |= {package, *(m for m in first[package] if owner.get(m) == package)}
                changed = True


def used_at_first(objects: Iterable[IRObject], graph: DependencyGraph, members: Mapping[str, Iterable[str]],
                  sections: Mapping[str, Mapping[str, Section]] | None = None) -> dict[str, frozenset[str]]:
    """{package id: what its start values and its BEGIN block name}: its own routines, and other objects it uses."""
    by_id, targets = {o.object_id: o for o in objects}, defaultdict(set)
    for link in graph.links:
        targets[link.source].add(link.target)
    found = {}
    for package in members:
        parts = sections[package] if sections is not None else _sections(by_id[package].source_code)
        pieces = [part.text[i.start:i.end] for part in parts.values() for i in part.items if not i.routine]
        pieces += [part.text[slice(*part.initialisation)] for part in parts.values() if part.initialisation is not None]
        names = {_canonical(w.group()).upper() for piece in pieces for w in _words(piece)}
        found[package] = frozenset(i for i in {*members[package], *targets[package]}
                                   if i in by_id and by_id[i].name.upper() in names)
    return found


def _same_schema(a: IRObject, b: IRObject) -> bool:
    return parse_object_id(a.object_id).schema == parse_object_id(b.object_id).schema


def _package_problems(world: World, package: IRObject, sections: Mapping[str, Section],
                      members: list[IRObject]) -> list[Problem]:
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
        if offset is not None and not text:
            detail += ": " + " ".join(source[source.rfind("\n", 0, offset) + 1:].split("\n", 1)[0].split())
        found.append(Problem(package.object_id, detail, line if text else None, text or None, name, outside))

    if not sections:
        add("the package cannot be read", None, package.name, outside=True)
        return found
    if world.changes is not None and package.object_id in world.changes.lost:
        add(f"the package does not stay as it was created: {world.changes.lost[package.object_id]}", None, package.name,
            outside=True)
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

    _check_announced(package, spec, body, add)
    _check_declared_twice(spec, body, add)
    if found or spec is None:
        return found
    try:
        scope = package_scope(world, package, 0)
    except NotUnderstood:
        cause = world.failure(f"specification of {package.object_id}")
        add(cause.why, cause.at, f"{package.name}.specification", outside=True)
        return found
    for start, cause in read_body(world, package, source, body.text, scope) if body is not None else ():
        item = next((i for i in body.items if i.start == start), None)
        add(cause.why, cause.at, item.name if item is not None and item.name else f"{package.name}.body", item)
    return found


def _check_announced(package: IRObject, spec: Section | None, body: Section | None, add) -> None:
    """Every routine and cursor that is announced is implemented, with the same heading word for word, as Oracle's
    manual asks (letter case and white space aside)."""
    def words(item: Item) -> list[str]:
        text = package.source_code[item.start:item.heading]
        return [w if w[0] in "'\"" else w.upper() for w in (m.group() for m in _words(text))]

    implemented = [i for i in body.items if i.routine and i.implemented] if body else []
    announced = [i for part in (spec, body) if part for i in part.items if i.routine and not i.implemented]
    for item in announced:
        same = [i for i in implemented if (i.kind, i.name) == (item.kind, item.name)]
        what, path = f"{item.kind} {item.name.lower()}", f"{package.name}.{item.name}"
        if body is None:
            add(f"the specification declares {what}, and the upload has no body for package {package.name}",
                item.start, path)
        elif not same:
            add(f"{what} is declared, but the body of package {package.name} does not implement it (PLS-00323)",
                item.start, path)
        elif not any(words(i) == words(item) for i in same):
            add(f"{what} is declared and implemented with different headings, so Oracle may refuse the body (PLS-00323)",
                same[0].start, path, same[0])
    cursors = {i.name: i for i in body.items if i.kind == "cursor" and i.implemented} if body else {}
    for item in spec.items if spec else ():
        if item.kind != "cursor" or item.implemented:
            continue
        if item.name in cursors and words(cursors[item.name]) != words(item):
            add(f"cursor {item.name.lower()} is declared and defined with different headings, so Oracle may refuse the body",
                cursors[item.name].start, f"{package.name}.{item.name}")
        if item.name not in cursors:
            add(f"cursor {item.name.lower()} is declared, but no body defines it", item.start, f"{package.name}.{item.name}")


def _check_declared_twice(spec: Section | None, body: Section | None, add) -> None:
    """One name is declared once; a routine once and implemented once, a cursor of the specification defined once.
    Routines that share a name (overloading) need a person."""
    routine_seen = False
    announced = {i.name: i for i in spec.items if i.name} if spec else {}
    for part in (spec, body):
        seen: set[tuple[str, bool]] = set()
        for item in part.items if part is not None else ():
            if part is body and not item.routine and item.kind != "pragma" and routine_seen:
                add(f"{item.name.lower()} is declared after a routine; Oracle takes no such declaration there "
                    "(PLS-00103)", item.start, item.name)
            routine_seen |= part is body and item.implemented and item.routine
            if not item.name:
                continue
            earlier = announced.get(item.name) if part is body else None
            twice = (item.name, item.implemented and item.routine) in seen or \
                not item.routine and any(name == item.name for name, _ in seen) or \
                item.routine and any(i.name == item.name and i.kind != item.kind for i in part.items) or \
                earlier is not None and not (earlier.kind == item.kind and (
                    item.routine and item.implemented or item.kind == "cursor" and not earlier.implemented))
            if twice:
                add(f"{item.name.lower()} is declared more than once in the package (PLS-00371)", item.start, item.name,
                    outside=part is spec)
            seen.add((item.name, item.implemented and item.routine))


def unresolved_id(problem: Problem, package: str, schema: str) -> str:
    """The id of what is missing or broken, for blocked_by: the contract takes only ids there."""
    last = problem.name.rsplit(".", 1)[-1].replace('"', "").lower()
    for path in (f"{schema}.{package}.{last}", f"{schema}.{package}"):
        try:
            return make_unresolved_id(path, default_schema=schema)
        except ValueError:                       # "My name" cannot be part of an id
            continue
    raise ValueError(f"no id for a problem of package {package}")
