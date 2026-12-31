"""OC-40 / RZ-3: a call from outside a package to something only its body has.

Oracle compiles code outside a package against the package specification alone: a routine or variable that is
only in the body is private, and naming it as pkg.member is PLS-00302. PostgreSQL has no private functions
(a package becomes a schema), so the converted call would work and an object that is invalid in Oracle would
pass. Code inside the package may use everything.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

_ID = r'(?:"[^"]+"|[A-Za-z_][\w$#]*)'
_HEADER = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?PACKAGE\s*(BODY\b)?\s*"
    rf"(?:{_ID}\s*\.\s*)?{_ID}", re.I)
_ROUTINE = re.compile(rf"\b(?:FUNCTION|PROCEDURE)\s*({_ID})", re.I)
_OTHER = re.compile(rf"\b(?:TYPE|SUBTYPE|CURSOR)\s*({_ID})", re.I)
_VARIABLE = re.compile(rf"\s*({_ID})\s+\S")
_NOT_NAMES = frozenset({"TYPE", "SUBTYPE", "CURSOR", "PRAGMA", "FUNCTION", "PROCEDURE", "END", "BEGIN"})
_REFERENCE = re.compile(rf'(?:(?<=\.\.)|(?<![\w$#."%:])){_ID}(?:\s*\.\s*{_ID})+')
_PARTS = re.compile(_ID)

#: How many arguments a routine takes: at least, at most.
_Arity = tuple[int, int]


@dataclass(frozen=True)
class PackageInterface:
    """What code outside one package may use. Names as Oracle stores them."""

    has_spec: bool
    has_body: bool = False
    public: frozenset[str] = frozenset()                              # every name the spec declares
    declared: Mapping[str, tuple[_Arity, ...]] = field(default_factory=dict)      # its routines
    implemented: Mapping[str, tuple[_Arity, ...]] = field(default_factory=dict)   # the body's routines


@dataclass(frozen=True)
class Reference:
    name: str            # as written, on one line
    start: int
    detail: str


def _canonical(identifier: str) -> str:
    return identifier[1:-1] if identifier.startswith('"') else identifier.upper()


def package_interface(masked: str) -> PackageInterface:
    """From a package's source (specification and body together, strings and comments masked)."""
    headers = list(_HEADER.finditer(masked))
    spec = body = None
    for header, following in zip(headers, [*headers[1:], None], strict=True):
        section = masked[header.end():following.start() if following else len(masked)]
        if header.group(1):
            body = section
        else:
            opening = re.search(r"\b(?:IS|AS)\b", section, re.I)      # after AUTHID, ACCESSIBLE BY ...
            spec = section[opening.end():] if opening else section
    if spec is None:
        return PackageInterface(False, body is not None, implemented=_routines(body or "", implemented=True))
    declared = _routines(spec, implemented=False)
    public = {*declared, *(_canonical(m.group(1)) for m in _OTHER.finditer(spec))}
    for statement in spec.split(";"):
        first = _VARIABLE.match(statement)
        if first and first.group(1).upper() not in _NOT_NAMES:
            public.add(_canonical(first.group(1)))
    return PackageInterface(True, body is not None, frozenset(public), declared,
                            _routines(body or "", implemented=True))


def _routines(section: str, *, implemented: bool) -> dict[str, tuple[_Arity, ...]]:
    found: dict[str, tuple[_Arity, ...]] = {}
    for match in _ROUTINE.finditer(section):
        arguments, after = _arguments(section, match.end())
        rest = section[after:].split(";", 1)[0]
        if implemented and not re.search(r"\b(?:IS|AS)\b", rest, re.I):
            continue                                                  # a forward declaration
        optional = sum(re.search(r":=|\bDEFAULT\b", a, re.I) is not None for a in arguments)
        name = _canonical(match.group(1))
        found[name] = (*found.get(name, ()), (len(arguments) - optional, len(arguments)))
    return found


def _arguments(text: str, at: int) -> tuple[list[str], int]:
    """The comma-separated parts of the brackets that follow ``at`` (none: no brackets), and where they end."""
    opening = re.compile(r"\s*\(").match(text, at)
    if not opening:
        return [], at
    parts, depth, start = [], 1, opening.end()
    for i in range(opening.end(), len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                parts.append(text[start:i])
                return [p for p in parts if p.strip()], i + 1
        elif text[i] == "," and depth == 1:
            parts.append(text[start:i])
            start = i + 1
    return [p for p in [*parts, text[start:]] if p.strip()], len(text)


def private_references(masked: str, own: str | None, packages: Mapping[str, PackageInterface | None],
                       variables: Mapping[str, frozenset[str]], schema: str) -> Iterator[Reference]:
    """Each ``[schema.]pkg.member`` in ``masked`` that code outside ``pkg`` may not use, or that cannot be shown
    to be public. ``own``: the package the code belongs to. Package names are lower-case keys; ``variables``
    are each package's variables, upper-case. A name no part of the package has is left to PACKAGE_UNKNOWN when
    it is written plainly (pkg.name)."""
    for match in _REFERENCE.finditer(masked):
        written = _PARTS.findall(match.group(0))
        parts = [_canonical(p) for p in written]
        if parts[0].lower() not in packages and parts[0].lower() == schema and len(parts) > 2:
            written, parts = written[1:], parts[1:]
            qualified = True
        else:
            qualified = any(p.startswith('"') for p in written[:2])
        package = parts[0].lower()
        interface = packages.get(package)
        if interface is None or package == own:
            continue
        name = ".".join(_PARTS.findall(match.group(0)))
        member = parts[1]
        known = {*interface.implemented, *variables.get(package, ())}
        exists = member in known or member.upper() in {k.upper() for k in known}
        if not interface.has_spec:
            if exists or qualified:
                yield Reference(name, match.start(), (
                    f"{name}: the upload has no specification for package {package}, so nothing says whether "
                    f"{member.lower()} is public; if it is only in the package body, Oracle refuses this reference "
                    "(PLS-00302)"))
        elif member not in interface.public:
            if exists:
                yield Reference(name, match.start(), (
                    f"{name} is private: it is only in the body of package {package}, not in its specification, so "
                    "Oracle refuses to compile this reference from outside the package (PLS-00302)"))
            elif qualified:
                yield Reference(name, match.start(), f"{name} is not declared in the specification of package {package}")
        elif member in interface.declared and _may_be_private(interface, member, masked, match, len(parts)):
            yield Reference(name, match.start(), (
                f"{name}: package {package} has a public and a private routine of this name, and this call may mean "
                "the private one, which Oracle refuses from outside the package (PLS-00302)"))


def _may_be_private(interface: PackageInterface, member: str, masked: str, match: re.Match, parts: int) -> bool:
    """Whether a call can mean an overload that only the body has: the body has more routines of this name
    than the specification, and one of those takes this number of arguments."""
    declared = list(interface.declared[member])
    implemented = list(interface.implemented.get(member, ()))
    if len(implemented) <= len(declared):
        return False
    private = list(implemented)
    for _, most in declared:             # defaults may stand in the specification only: matched by size
        same = next((a for a in private if a[1] == most), None)
        if same is not None:
            private.remove(same)
    given = len(_arguments(masked, match.end())[0]) if parts == 2 else 0
    return any(least <= given <= most for least, most in private)
