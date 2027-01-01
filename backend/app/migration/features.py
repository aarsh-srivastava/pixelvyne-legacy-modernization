"""Oracle feature detection: decide how each object can be converted, before converting it.

The parser already lists some features (``IRObject.oracle_features``). This module looks
at the source in more detail and sorts every finding into one of three handlings:

* ``RULE``: a deterministic, tested rule converts it (Stage 1, rules R1-R13).
* ``LLM``: no rule exists yet; Gemini may convert it, and validation must prove it.
* ``REVIEW``: never converted automatically. The object stops at once and goes to a
  person (decision D5). Dynamic SQL, autonomous transactions, database links,
  transaction control, ROWNUM outside the top-N pattern, and package state that
  could change are in this group.

Strings and comments are masked first, so words inside messages and comments never
count. Detection is text-based on purpose: it has to work on PL/SQL, which SQLGlot
can't parse. It errs on the side of REVIEW when unsure.

Package members only carry their own text, so package context comes from
``analyze_package``: which names are package constants and variables, which are
members, and whether a variable could ever change. A variable is inlined (D4) only if
it is declared in the package *body* (private, so no outside code can change it), has
a literal initial value, and is never assigned in the body: not by ``:=``, not by
``INTO``, and not as a bare argument of a procedure call (it might be an OUT
argument). Anything else that a member uses is REVIEW.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum

from app.migration.caught_errors import RoutineEffects, caught_changes
from app.contracts import MigrationInputError
from app.migration.member_calls import member_calls, no_argument_routines
from app.migration.allow_list import (
    ALLOWED_FUNCTIONS,
    ALLOWED_WORDS,
    ORACLE_RESERVED,
    RECOGNISED,
    SYNTAX_WORDS,
    UNRESOLVED,
)
from app.migration.private_calls import PackageInterface, package_interface, private_references
from app.migration.bare_names import unknown_names, uploaded_columns
from app.migration.sequence_flow import PASSED_ON, passed_on, passed_on_detail


class Handling(str, Enum):
    RULE = "rule"
    LLM = "llm"
    REVIEW = "review"


#: A construct that is neither allow-listed nor recognised (PR 1, G3). Always REVIEW.
UNKNOWN_CONSTRUCT = "UNKNOWN_CONSTRUCT"


_ORDER = {Handling.RULE: 0, Handling.LLM: 1, Handling.REVIEW: 2}


@dataclass(frozen=True)
class Finding:
    feature: str
    handling: Handling
    detail: str
    #: 1-based line of the first occurrence in the object's source, and the words there
    #: (PR 1, G3). Not part of a finding's identity: one finding per feature and detail.
    line: int | None = field(default=None, compare=False)
    text: str | None = field(default=None, compare=False)
    #: What the Gemini prompt lists for this finding when it differs from ``detail`` (QA #9b): an
    #: instruction for the model, never shown to people. Not part of a finding's identity.
    prompt_detail: str | None = field(default=None, compare=False)

    @property
    def prompt_text(self) -> str:
        """The line the Gemini prompt lists ("Constructs without a deterministic rule")."""
        return self.prompt_detail or self.detail

    @property
    def state(self) -> str:
        """Aarsh's three states: supported, recognised_unsupported or not_recognised."""
        if self.feature == UNKNOWN_CONSTRUCT:
            return "not_recognised"
        return "supported" if self.handling is Handling.RULE else "recognised_unsupported"


@dataclass
class FeatureReport:
    findings: list[Finding] = field(default_factory=list)

    @property
    def features(self) -> set[str]:
        return {f.feature for f in self.findings}

    @property
    def handling(self) -> Handling:
        """The strictest handling any finding needs (RULE when there are none)."""
        return max((f.handling for f in self.findings), key=_ORDER.__getitem__, default=Handling.RULE)

    def by_handling(self, handling: Handling) -> list[Finding]:
        return [f for f in self.findings if f.handling is handling]

    def review_reason(self) -> str | None:
        """One line for NEEDS_HUMAN, e.g. 'Unsupported: dynamic SQL (EXECUTE IMMEDIATE)'."""
        review = self.by_handling(Handling.REVIEW)
        if not review:
            return None
        return "Unsupported: " + "; ".join(f.detail for f in review)

    def add(self, feature: str, handling: Handling, detail: str, line: int | None = None,
            text: str | None = None, prompt_detail: str | None = None) -> None:
        finding = Finding(feature, handling, detail, line, text, prompt_detail)
        if finding not in self.findings:
            self.findings.append(finding)


# --- masking ------------------------------------------------------------------------

_Q_CLOSE = {"[": "]", "{": "}", "(": ")", "<": ">"}


def mask_oracle(source: str, *, keep_positions: bool = False) -> str:
    """Oracle source with comments removed and non-empty strings replaced by ``'x'``.

    An empty literal ``''`` stays as ``''`` (it matters: it is NULL in Oracle).
    Handles ``''`` escapes and q-quoting (``q'[...]'``, ``Q'{...}'`` and so on).
    Quoted identifiers are kept. Unterminated strings or comments raise ValueError.

    With ``keep_positions=True`` every character keeps its offset (PR 1, line numbers):
    a comment becomes spaces, a non-empty string becomes ``'xxx'`` of the same length,
    and line breaks inside either are kept, so a match's line is its line in the source.
    """
    out: list[str] = []

    def blank(text: str) -> str:
        return re.sub(r"[^\n]", " ", text)

    def masked_string(text: str) -> str:
        if not keep_positions:
            return "'x'"
        inner = re.sub(r"[^\n]", "x", text[1:-1])
        return "'" + inner + "'"

    i, n = 0, len(source)
    while i < n:
        ch, two = source[i], source[i:i + 2]
        if two == "--":
            end = source.find("\n", i)
            end = n if end == -1 else end
            out.append(blank(source[i:end]) if keep_positions else " ")
            i = end
        elif two == "/*":
            end = source.find("*/", i + 2)
            if end == -1:
                raise ValueError("unterminated /* comment")
            out.append(blank(source[i:end + 2]) if keep_positions else " ")
            i = end + 2
        elif ch in "qQ" and source[i + 1:i + 2] == "'" and i + 2 < n and (
            not _word_before(source, i) or (source[i - 1] in "nN" and not _word_before(source, i - 1))
        ):  # q'[...]' and the national nq'[...]'; the n stays in the output
            open_ch = source[i + 2]
            close = _Q_CLOSE.get(open_ch, open_ch) + "'"
            end = source.find(close, i + 3)
            if end == -1:
                raise ValueError("unterminated q-quoted string")
            if end > i + 3:
                out.append(masked_string(source[i:end + 2]))
            else:
                out.append("''" + ("   " if keep_positions else ""))
            i = end + 2
        elif ch == "'":
            j = i + 1
            while True:
                if j >= n:
                    raise ValueError("unterminated string literal")
                if source[j] == "'":
                    if source[j + 1:j + 2] == "'":
                        j += 2
                        continue
                    break
                j += 1
            out.append("''" if j == i + 1 else masked_string(source[i:j + 1]))
            i = j + 1
        elif ch == '"':
            end = source.find('"', i + 1)
            if end == -1:
                raise ValueError("unterminated quoted identifier")
            out.append(source[i:end + 1])
            i = end + 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def line_of(text: str, index: int) -> int:
    """1-based line of ``index`` in ``text``."""
    return text.count("\n", 0, index) + 1


# --- unresolved semantics (Aarsh, 19 Nov) ------------------------------------------------

_UNRESOLVED_CALL = re.compile(
    r"(?<![\w$#.\"])(" + "|".join(re.escape(name) for name in sorted(UNRESOLVED)) + r")\s*\(", re.I
)


@dataclass(frozen=True)
class SemanticRisk:
    """One use of an allow-listed function whose Oracle and PostgreSQL semantics differ
    (``allow_list.UNRESOLVED``). Routing is unchanged; the object needs human sign-off."""

    function: str
    line: int          # 1-based, in the object's own source
    source_line: str   # that line, whitespace-normalised and shortened

    def warning(self, object_id: str) -> str:
        return (
            f"Needs review: semantic risk in {object_id} at line {self.line}: {self.function}. "
            f"{UNRESOLVED[self.function]} Semantic equivalence is not verified. Action: human review, "
            f"or explicit acceptance of this known limitation, before deployment. Line: {self.source_line}"
        )


def semantic_risks(source: str) -> list[SemanticRisk]:
    """Every call to an UNRESOLVED function, one per occurrence, in source order.

    Strings and comments do not count. A qualified name (``pkg.greatest``) is not the
    built-in. Unreadable source gives none: it is already routed to review.
    """
    try:
        masked = mask_oracle(source, keep_positions=True)
    except ValueError:
        return []
    lines = source.splitlines()
    risks = []
    for match in _UNRESOLVED_CALL.finditer(masked):
        line = line_of(masked, match.start())
        text = " ".join(lines[line - 1].split()) if line <= len(lines) else ""
        risks.append(SemanticRisk(match.group(1).upper(), line, text if len(text) <= 160 else text[:157] + "..."))
    return risks


def _word_before(text: str, i: int) -> bool:
    return i > 0 and (text[i - 1].isalnum() or text[i - 1] in "_$#")


# --- packages ---------------------------------------------------------------------

@dataclass(frozen=True)
class PackageVariable:
    name: str
    scope: str  # "spec" (public) or "body" (private)
    constant: bool
    initial: str | None  # the literal, or None if missing or not a literal
    assigned: bool

    @property
    def inlinable(self) -> bool:
        if self.initial is None:
            return False
        return self.constant or (self.scope == "body" and not self.assigned)

    @property
    def why_not_inlinable(self) -> str:
        if self.initial is None:
            return "its initial value is not a literal"
        if self.scope == "spec":
            return "it is public, so other code could change it"
        return "it is assigned inside the package"


@dataclass(frozen=True)
class PackageSymbols:
    name: str
    variables: Mapping[str, PackageVariable]
    members: frozenset[str]
    other_declarations: tuple[str, ...] = ()  # TYPE, CURSOR, EXCEPTION ... at package level
    invoker_rights: bool = False              # AUTHID CURRENT_USER: names resolve in the caller's schema
    option_problem: str | None = None         # a header option that Oracle refuses or PixelVyne does not know
    accessible_by: frozenset[tuple[str | None, str]] | None = None   # ACCESSIBLE BY: the units that may use it (None: any)
    interface: PackageInterface | None = None  # what code outside may use (None: not known, built by hand)
    without_arguments: frozenset[str] = frozenset()   # members that a call without brackets can mean


# The package's own schema (hr.pay_pkg, in a multi-schema upload) is not part of its name. Between the name and
# IS or AS stand the options: AUTHID, ACCESSIBLE BY (...), DEFAULT COLLATION and SHARING, in any order.
_HEADER_ID = r'(?:"[^"]+"|[\w$#]+(?![\w$#]))'
_PKG_HEADER = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?PACKAGE(?:\s+(BODY)(?![\w$#]))?"
    rf"(?:\s+|(?=\"))(?:{_HEADER_ID}\s*\.\s*)?({_HEADER_ID})"
    r"((?:\"[^\"]*\"|(?!(?<![\w$#])(?:AS|IS)(?![\w$#]))[^;\"])*)(?<![\w$#])(?:AS|IS)(?![\w$#])", re.I)
#: Oracle 23ai. The parser refuses it too; this finds the half that shares a statement with the other half.
_PKG_IF_NOT_EXISTS = re.compile(r"\bPACKAGE(?:\s+BODY)?\s+IF\s+NOT\s+EXISTS(?![\w$#])", re.I)
_ACCESSOR = rf"(?:(?:FUNCTION|PROCEDURE|PACKAGE|TRIGGER|TYPE)\s+)?(?:{_HEADER_ID}\s*\.\s*)?{_HEADER_ID}"
#: The options Oracle takes in a specification. A body takes SHARING only.
_PKG_OPTION = re.compile(
    r"\s*(?:(?P<authid>AUTHID)\s+(?:CURRENT_USER|DEFINER)(?![\w$#])"
    rf"|(?P<accessible>ACCESSIBLE)\s+BY\s*\((?P<by>\s*{_ACCESSOR}(?:\s*,\s*{_ACCESSOR})*\s*)\)"
    r"|(?P<collation>DEFAULT)\s+COLLATION\s+USING_NLS_COMP(?![\w$#])"
    r"|(?P<sharing>SHARING)\s*=\s*(?:METADATA|NONE)(?![\w$#]))\s*", re.I)
_MEMBER = re.compile(r"\b(?:FUNCTION|PROCEDURE)\s+([A-Za-z_][\w$#]*)", re.I)
_LITERAL = re.compile(r"^(?:-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|'x'|''|NULL|TRUE|FALSE)$", re.I)
_DECLARATION = re.compile(
    r"^\s*([A-Za-z_][\w$#]*)\s+(CONSTANT\s+)?([A-Za-z_][\w$#.%]*(?:\s*\([^)]*\))?)\s*(?:(?::=|DEFAULT)\s*(.+?))?\s*$",
    re.I | re.S,
)
_NOT_VARIABLES = {"TYPE", "SUBTYPE", "CURSOR", "PRAGMA", "FUNCTION", "PROCEDURE", "END", "BEGIN"}


def _sections(masked: str) -> dict[str, str]:
    """{'spec': text, 'body': text} for a package's source (either may be missing)."""
    headers = list(_PKG_HEADER.finditer(masked))
    parts: dict[str, str] = {}
    for k, match in enumerate(headers):
        end = headers[k + 1].start() if k + 1 < len(headers) else len(masked)
        parts["body" if match.group(1) else "spec"] = masked[match.end():end]
    return parts


def _accessor(unit: str) -> tuple[str | None, str]:
    """(kind or None, [schema.]name) of one unit in an ACCESSIBLE BY list, lower case."""
    kind = re.match(r"\s*(FUNCTION|PROCEDURE|PACKAGE|TRIGGER|TYPE)\s+(?=[\w$#\"])", unit, re.I)
    name = ".".join(re.findall(_HEADER_ID, unit[kind.end():] if kind else unit)).replace('"', "").lower()
    return (kind.group(1).lower() if kind else None, name)


def _options(masked: str) -> tuple[str | None, frozenset[tuple[str | None, str]] | None]:
    """(what is wrong with the options of a package's headers, the units ACCESSIBLE BY lists)."""
    problem, accessible = None, None
    for header in _PKG_HEADER.finditer(masked):
        options, at, seen = header.group(3), 0, set()
        while options[at:].strip():
            option = _PKG_OPTION.match(options, at)
            kind = option.lastgroup if option and option.lastgroup != "by" else "accessible"
            if option is None or kind in seen or header.group(1) and kind != "sharing":
                words = " ".join(options[at:].split())
                problem = problem or f"{'body' if header.group(1) else 'specification'} option {words}"
                break
            seen.add(kind)
            if kind == "accessible":
                accessible = frozenset(_accessor(unit) for unit in option.group("by").split(","))
            at = option.end()
    return problem, accessible


def _declarations(section: str) -> list[str]:
    """Package-level declarations: everything before the first member (PL/SQL requires that order)."""
    first_member = _MEMBER.search(section)
    head = section[: first_member.start()] if first_member else re.split(r"\bEND\b", section, maxsplit=1, flags=re.I)[0]
    return [d.strip() for d in head.split(";") if d.strip()]


def _assigned_in(masked: str, name: str) -> bool:
    n = re.escape(name)
    if re.search(rf"(?<![\w.$#]){n}\s*:=", masked, re.I):
        return True
    for into in re.finditer(r"(?<!INSERT\s)(?<!MERGE\s)\bINTO\b([^;]*)", masked, re.I):
        targets = re.split(r"\b(?:FROM|USING|VALUES|WHERE)\b", into.group(1), maxsplit=1, flags=re.I)[0]
        if re.search(rf"(?<![\w.$#]){n}(?![\w$#])", targets, re.I):
            return True
    # A bare argument of a procedure-call statement might be an OUT argument.
    for statement in masked.split(";"):
        statement = re.sub(r"^\s*(?:(?:BEGIN|THEN|ELSE|LOOP|IS|AS|DECLARE)\s+)*", "", statement, flags=re.I)
        if re.match(r"[A-Za-z_][\w$#.]*\s*\(", statement) and not re.match(
            r"(?:IF|ELSIF|WHILE|FOR|RETURN|SELECT|INSERT|UPDATE|DELETE|OPEN|CASE)\b", statement, re.I
        ):
            if re.search(rf"[(,]\s*{n}\s*[,)]", statement, re.I):
                return True
    return False


def _masked_or_as_written(source: str) -> str:
    """Another object's source, masked; searched as written when it cannot be read (PR 1).

    Unreadable code (an unterminated string) is routed to review on its own; it must not
    stop the analysis of a package it may assign to. As written, a real ``pkg.var :=`` is
    never missed; a name inside a string can only make a variable count as assigned, so it
    is not inlined (the safe direction).
    """
    try:
        return mask_oracle(source)
    except ValueError:
        return source


def analyze_package(source: str, other_sources: Iterable[str] = ()) -> PackageSymbols:
    """Symbols of one package (spec and body together, as the parser keeps them)."""
    masked = mask_oracle(source)
    names = [m.group(2).strip('"').lower() for m in _PKG_HEADER.finditer(masked)]
    if not names:
        raise MigrationInputError("a CREATE PACKAGE statement has a header PixelVyne cannot read. Nothing was migrated.")
    if _PKG_IF_NOT_EXISTS.search(masked):
        raise MigrationInputError("PixelVyne cannot read CREATE PACKAGE IF NOT EXISTS yet. Remove IF NOT EXISTS from the statement "
                                  "and upload the file again. Nothing was migrated.")
    name = names[0]
    sections = _sections(masked)
    problem, accessible = _options(masked)
    members = frozenset(m.group(1).lower() for part in sections.values() for m in _MEMBER.finditer(part))  # not ACCESSIBLE BY's
    others = [_masked_or_as_written(s) for s in other_sources]

    variables: dict[str, PackageVariable] = {}
    other_declarations: list[str] = []
    for scope in ("spec", "body"):
        for declaration in _declarations(sections.get(scope, "")):
            first = declaration.split()[0].upper()
            match = _DECLARATION.match(declaration)
            if first in _NOT_VARIABLES or not match or "EXCEPTION" == match.group(3).upper():
                other_declarations.append(declaration.split()[0] + " " + " ".join(declaration.split()[1:3]))
                continue
            var_name = match.group(1).lower()
            initial = match.group(4).strip() if match.group(4) else None
            if initial is not None and not _LITERAL.match(initial):
                initial = None
            # Changes inside the body (excluding the declaration itself), or from outside via pkg.var.
            body_without_decl = sections.get("body", "").replace(declaration, " ", 1)
            assigned = _assigned_in(body_without_decl, var_name) or any(
                _assigned_in(text, f"{name}.{var_name}") for text in others
            )
            variables[var_name] = PackageVariable(
                name=var_name,
                scope=scope,
                constant=bool(match.group(2)),
                initial=initial,
                assigned=assigned,
            )
    return PackageSymbols(name, variables, members, tuple(other_declarations),
                          invoker_rights=bool(_INVOKER_RIGHTS.search(masked)), option_problem=problem,
                          accessible_by=accessible, interface=package_interface(masked),
                          without_arguments=no_argument_routines(masked))


def literal_value(source: str, package: PackageSymbols, variable: str) -> str:
    """The original (unmasked) initial literal of an inlinable package variable."""
    var = package.variables[variable]
    if not var.inlinable:
        raise ValueError(f"{package.name}.{variable} is not inlinable: {var.why_not_inlinable}")
    pattern = re.compile(
        rf"(?<![\w$#]){re.escape(variable)}\s+(?:CONSTANT\s+)?[\w$#.%]+(?:\s*\([^)]*\))?\s*(?::=|DEFAULT)\s*([^;]+);",
        re.I,
    )
    match = pattern.search(source)
    if not match:
        raise ValueError(f"declaration of {variable} not found")
    return match.group(1).strip()


# --- detection -------------------------------------------------------------------

_PATTERNS: list[tuple[str, Handling, re.Pattern, str]] = [
    # Deterministic rules exist (Stage 1 rules R1-R13).
    ("EMPTY_STRING", Handling.RULE, re.compile(r"''"), "'' literal (NULL in Oracle)"),
    ("CONCAT", Handling.RULE, re.compile(r"\|\|"), "|| concatenation (NULL-safe in Oracle)"),
    ("SYSDATE", Handling.RULE, re.compile(r"\bSYSDATE\b", re.I), "SYSDATE"),
    ("NVL", Handling.RULE, re.compile(r"\bNVL\s*\(", re.I), "NVL"),
    ("DECODE", Handling.RULE, re.compile(r"\bDECODE\s*\(", re.I), "DECODE"),
    ("TRUNC", Handling.RULE, re.compile(r"\bTRUNC\s*\(", re.I), "TRUNC"),
    ("ADD_MONTHS", Handling.RULE, re.compile(r"\bADD_MONTHS\s*\(", re.I), "ADD_MONTHS"),
    ("LAST_DAY", Handling.RULE, re.compile(r"\bLAST_DAY\s*\(", re.I), "LAST_DAY"),
    ("SEQUENCE", Handling.RULE, re.compile(r"\b[\w$#]+\s*\.\s*(?:NEXTVAL|CURRVAL)\b", re.I),
     "sequence NEXTVAL/CURRVAL"),
    ("CURSOR_FOR_LOOP", Handling.RULE, re.compile(r"\bFOR\s+\w+\s+IN\s*\(\s*SELECT\b", re.I), "cursor FOR loop"),
    ("TYPE_ANCHOR", Handling.RULE, re.compile(r"%(?:ROW)?TYPE\b", re.I), "%TYPE / %ROWTYPE"),
    ("EXCEPTION_HANDLER", Handling.RULE, re.compile(r"\bEXCEPTION\s+WHEN\b", re.I), "exception handler"),
    ("SELECT_FOR_UPDATE", Handling.RULE, re.compile(r"\bFOR\s+UPDATE\b", re.I), "SELECT ... FOR UPDATE"),
    ("INTEGER_TYPE", Handling.RULE, re.compile(r"\b(?:INTEGER|PLS_INTEGER|BINARY_INTEGER|SMALLINT)\b", re.I),
     "integer type (numeric division in Oracle)"),
    ("TRIGGER_ROW_REF", Handling.RULE, re.compile(r":(?:NEW|OLD)\b", re.I), ":NEW / :OLD"),
    # No rule yet: Gemini may try, validation must prove it.
    ("CONNECT_BY", Handling.LLM, re.compile(r"\bCONNECT\s+BY\b|\bSYS_CONNECT_BY_PATH\b", re.I),
     "hierarchical query (CONNECT BY)"),
    ("OUTER_JOIN_PLUS", Handling.LLM, re.compile(r"\(\s*\+\s*\)"), "(+) outer join"),
    ("MERGE", Handling.LLM, re.compile(r"\bMERGE\s+INTO\b", re.I), "MERGE"),
    ("EXPLICIT_CURSOR", Handling.LLM, re.compile(r"\bCURSOR\s+\w+\s*(?:IS|\()|\bREF\s+CURSOR\b|\bSYS_REFCURSOR\b",
     re.I), "explicit or REF cursor"),
    ("COLLECTION", Handling.LLM, re.compile(r"\bTABLE\s+OF\b|\bVARRAY\b|\bBULK\s+COLLECT\b|\bFORALL\b", re.I),
     "collections / bulk operations"),
    ("RAISE_APPLICATION_ERROR", Handling.LLM, re.compile(r"\bRAISE_APPLICATION_ERROR\s*\(", re.I),
     "RAISE_APPLICATION_ERROR"),
    ("DBMS_OUTPUT", Handling.LLM, re.compile(r"\bDBMS_OUTPUT\s*\.", re.I), "DBMS_OUTPUT"),
    ("ORACLE_FUNCTION", Handling.LLM, re.compile(
        r"\b(?:MONTHS_BETWEEN|NEXT_DAY|LISTAGG|NVL2|INSTR|SYS_GUID|REGEXP_\w+)\s*\(", re.I),
     "Oracle-only function"),
    # Never converted automatically (D5).
    ("COMPOUND_TRIGGER", Handling.REVIEW, re.compile(r"\bCOMPOUND\s+TRIGGER\b", re.I),
     "compound trigger (several timing points in one trigger)"),
    ("DYNAMIC_SQL", Handling.REVIEW, re.compile(r"\bEXECUTE\s+IMMEDIATE\b|\bDBMS_SQL\s*\.", re.I),
     "dynamic SQL (EXECUTE IMMEDIATE / DBMS_SQL)"),
    ("AUTONOMOUS_TRANSACTION", Handling.REVIEW, re.compile(r"\bPRAGMA\s+AUTONOMOUS_TRANSACTION\b", re.I),
     "autonomous transaction"),
    ("DATABASE_LINK", Handling.REVIEW, re.compile(r"[\w$#\"]@[A-Za-z_\"]"), "database link (@dblink)"),
    ("TRANSACTION_CONTROL", Handling.REVIEW, re.compile(r"\b(?:COMMIT|ROLLBACK|SAVEPOINT)\b", re.I),
     "transaction control (COMMIT / ROLLBACK / SAVEPOINT)"),
    ("SYSTEM_PACKAGE", Handling.REVIEW, re.compile(r"\b(?:UTL_\w+|DBMS_(?!OUTPUT\b|SQL\b)\w+)\s*\.", re.I),
     "Oracle system package (UTL_* / DBMS_*)"),
]

#: Step 7d: how converted code reproduces ORA-30004. When SYS_CONNECT_BY_PATH is used, the CONNECT_BY
#: finding's prompt line is "<detail>; <hint>", so Gemini sees it among the constructs without a rule
#: exactly as before; still one finding with the same code, so routing and Gemini eligibility are
#: unchanged. The function is the platform's own (compat.py); converted code may call it but never
#: create a function. QA #9b: the hint is for Gemini only; people see CONNECT_BY_PATH_DETAIL.
_SYS_CONNECT_BY_PATH = re.compile(r"\bSYS_CONNECT_BY_PATH\b", re.I)
CONNECT_BY_PATH_HINT = (
    "SYS_CONNECT_BY_PATH must raise like ORA-30004 when a value contains the separator: in the recursive CTE "
    "carry has_sep = strpos(value, separator) > 0 for each row, and return the path from the outer SELECT as "
    "pv_compat.connect_by_path_checked(path, bool_or(has_sep) OVER ()). The platform provides that function "
    "(it raises SQLSTATE PV001); do not create any function"
)
#: What people see for that finding (reasons, tickets, reports): the problem, without model instructions.
CONNECT_BY_PATH_DETAIL = ("hierarchical query (CONNECT BY); SYS_CONNECT_BY_PATH must fail like ORA-30004 when a "
                          "value contains the separator")

_CREATE_TRIGGER = re.compile(r"(?:(?!\bCREATE\b)[\s\S])*+\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?TRIGGER\b", re.I)
_SELECT_INTO = re.compile(r"\bSELECT\b(?:(?!\bFROM\b).)*?\bINTO\b", re.I | re.S)
_ROWNUM = re.compile(r"\bROWNUM\b", re.I)
_TOP_N = re.compile(
    r"\)\s*(?:[A-Za-z_][\w$#]*\s+)?WHERE\s+ROWNUM\s*(<=|<)\s*([A-Za-z_][\w$#.]*|\d+(?:\.\d+)?)\s*(?=\)|;|$)", re.I
)


def _top_n_rownums(masked: str) -> int:
    """How many ROWNUM uses are the safe top-N pattern: an ordered subquery, then only ROWNUM <=/< n."""
    count = 0
    for match in _TOP_N.finditer(masked):
        close = match.start()
        depth, i = 0, close
        while i >= 0:
            if masked[i] == ")":
                depth += 1
            elif masked[i] == "(":
                depth -= 1
                if depth == 0:
                    break
            i -= 1
        subquery = masked[i + 1:close] if i >= 0 else ""
        if re.match(r"\s*SELECT\b", subquery, re.I) and _ends_with_order_by(subquery):
            count += 1
    return count


def _ends_with_order_by(subquery: str) -> bool:
    """ORDER BY at the subquery's own level (not inside a nested subquery)."""
    depth, top = 0, []
    for ch in subquery:
        depth += ch == "("
        top.append(ch if depth == 0 else " ")
        depth -= ch == ")"
    return re.search(r"\bORDER\s+BY\b", "".join(top), re.I) is not None


def detect_features(
    source: str,
    *,
    package: str | None = None,
    packages: Mapping[str, PackageSymbols] | None = None,
    names: Iterable[str] | None = None,
    columns: Mapping[str, str] | None = None,
    references: Iterable[str] | None = None,
    unsupported: Mapping[str, str] | None = None,
    effects: RoutineEffects | None = None,
    generated: Mapping[str, set[str]] | None = None,
) -> FeatureReport:
    """Findings for one object's Oracle source.

    ``package`` is the package this object belongs to (for members); ``packages`` maps
    package name to its symbols, for resolving ``pkg.name`` references anywhere.
    ``names`` are the names of the uploaded objects (see ``known_names``): a call to one
    of them is not an unknown construct. Without ``names`` every call to a function that
    is not built in, declared here or a package member is reported as unknown (PR 1, G3:
    the allow-list fails closed). ``columns`` are the uploaded tables' column types (see
    ``column_types``); with them, CHAR(n) padding risks are found (F2, ``CHAR_PADDING``).

    ``references`` are the object's own id and its ``depends_on``; with them, an object in a
    schema the project's schema map leaves out, or one using such an object, goes to review
    (``OUTSIDE_SCHEMA_MAP``), as does a routine outside the upload schema (see
    ``schema_map_findings``).

    ``effects`` says what the uploaded routines and triggers can do (``RoutineEffects(objects)``), to find a
    handler that would undo changes Oracle keeps (``CAUGHT_ERROR_UNDO``, see caught_errors.py). Without it
    a called procedure counts as changing data.

    ``generated`` are the uploaded tables' columns that a sequence fills (``sequence_flow.generated_columns``):
    code that keeps such a number and passes it on goes to review.

    Each finding carries the line of its first occurrence in ``source``.
    """
    from app.parsers.unsupported_names import has_stand_in

    packages = {k.lower(): v for k, v in (packages or {}).items()}
    report = FeatureReport()
    try:
        masked = mask_oracle(source, keep_positions=True)
    except ValueError as exc:
        report.add("UNREADABLE", Handling.REVIEW, f"source could not be read ({exc})")
        return report

    def where(match: re.Match) -> tuple[int, str]:
        return line_of(masked, match.start()), " ".join(match.group(0).split())

    for feature, handling, pattern, detail in _PATTERNS:
        match = pattern.search(masked)
        if match:
            if feature == "CONNECT_BY" and _SYS_CONNECT_BY_PATH.search(masked):
                report.add(feature, handling, CONNECT_BY_PATH_DETAIL, *where(match),
                           prompt_detail=f"{detail}; {CONNECT_BY_PATH_HINT}")
                continue
            report.add(feature, handling, detail, *where(match))
    select_into = _SELECT_INTO.search(masked)
    if select_into and any(_SELECT_INTO.search(piece) for piece in masked.split(";")):
        report.add("SELECT_INTO", Handling.RULE, "SELECT ... INTO (raises NO_DATA_FOUND / TOO_MANY_ROWS)",
                   line_of(masked, select_into.start()), "SELECT ... INTO")

    rownum = _ROWNUM.search(masked)
    if rownum:
        rownums = len(_ROWNUM.findall(masked))
        top_n = _top_n_rownums(masked)
        if top_n == rownums:
            report.add("ROWNUM_TOP_N", Handling.RULE, "ROWNUM top-N over an ordered subquery", *where(rownum))
        else:
            report.add("ROWNUM", Handling.REVIEW, "ROWNUM outside the top-N pattern", *where(rownum))

    for feature, pattern, detail in RECOGNISED:
        match = pattern.search(masked)
        if match:
            report.add(feature, Handling.REVIEW, detail, *where(match))

    from app.parsers.trigger_state import switched_off

    if _CREATE_TRIGGER.match(masked) and switched_off(masked):
        report.add("DISABLED_TRIGGER", Handling.REVIEW,
                   "the upload leaves this trigger disabled (CREATE TRIGGER ... DISABLE, ALTER TRIGGER ... DISABLE or "
                   "ALTER TABLE ... DISABLE ALL TRIGGERS), so Oracle does not fire it. PixelVyne would create it "
                   "switched on: leave it out, or create it and disable it by hand")

    if not report.features & {"DYNAMIC_SQL", "SYSTEM_PACKAGE"} and (runs := runs_sql_text(source)):
        # OPEN rc FOR v_sql, SYS."DBMS_UTILITY".EXEC_DDL_STATEMENT(v): what it runs is only known when it runs
        report.add("DYNAMIC_SQL", Handling.REVIEW, f"dynamic SQL ({runs})")
    kept = passed_on(masked, generated or {})
    if kept:
        report.add(PASSED_ON, Handling.REVIEW, passed_on_detail(kept[0]), line_of(masked, kept[1]), kept[0])
    _char_padding(masked, report, columns)
    _package_references(masked, report, package and package.lower(), packages)
    _package_options(masked, report, package and package.lower(), packages, references)
    _unknown_constructs(masked, report, packages, names, package)
    _member_calls(masked, report, package and package.lower(), packages, names, columns)
    _caught_errors(masked, report, effects, package, source)
    if references is not None:
        references = list(references)
        for detail in schema_map_findings(references):
            report.add(OUTSIDE_SCHEMA_MAP, Handling.REVIEW, detail)
        for i, object_id in enumerate(references):
            declared = (unsupported or {}).get(object_id)
            if i and has_stand_in(object_id) and not object_id.startswith("unresolved:"):
                continue                 # "My Table", declared here: its marker, also a reference, says it better
            if declared is not None:
                places = getattr(unsupported, "named_by", {}).get(object_id, "")
                at = masked.find(declared) if places else -1
                here = () if at < 0 else (line_of(masked, at), " ".join(masked.splitlines()[line_of(masked, at) - 1].split()))
                report.add(QUOTED_NAME, Handling.REVIEW,
                           quoted_name_reason(object_id, declared, own=i == 0, named_by=places), *here)
        if unsupported:      # quoted case-sensitive names are uploaded: SQL run from text could reach them
            try:
                runs = runs_sql_text(source)
                named = [i for i in quoted_names_in_strings(source, unsupported) if i not in references]
            except ValueError:              # unreadable: UNREADABLE is already a REVIEW finding above
                runs, named = None, []
            if named:                       # a string naming "Emp" that code outside could run (24 Dec)
                report.add(QUOTED_NAME, Handling.REVIEW, quoted_name_reason(
                    named[0], unsupported[named[0]], own=False, how="names in a string"))
            elif runs:                      # OPEN rc FOR v_sql, DBMS_XMLSAVE...: what it runs cannot be told
                report.add(QUOTED_NAME, Handling.REVIEW, (
                    f"it can run SQL given as text ({runs}), and the upload declares quoted, case-sensitive names "
                    f"({', '.join(sorted(set(unsupported.values())))}) that such SQL could reach; PixelVyne cannot "
                    "test them safely yet"))
            # A string passed straight to a message call (DBMS_OUTPUT.PUT_LINE('"Emp" ...')) changes nothing
        own_package = packages.get(package.lower()) if package else None
        invoker = _INVOKER_RIGHTS.search(masked) or (own_package is not None and own_package.invoker_rights)
        if invoker and _several_schemas(references):
            report.add(INVOKER_RIGHTS, Handling.REVIEW,
                       "AUTHID CURRENT_USER: Oracle resolves its unqualified names in the schema of whoever calls "
                       "it, and with several schemas that is not known; PixelVyne resolves names in the owner's "
                       "schema, so it does not convert it (D3)")
        if report.handling is Handling.LLM:
            for detail in _beyond_gemini(references):
                report.add(OUTSIDE_SCHEMA_MAP, Handling.REVIEW, detail)
    return report


def _caught_errors(masked: str, report: FeatureReport, effects: RoutineEffects | None, package: str | None,
                   source: str) -> None:
    """OC-34: Oracle keeps what a block changed before the error its handler catches; PL/pgSQL undoes it."""
    found = caught_changes(masked, effects, package, source)
    if found is None:
        report.add(CAUGHT_ERROR_UNDO, Handling.REVIEW,
                   "it has an exception handler, and PixelVyne could not read the code well enough to tell whether "
                   "the block changes data before the error it catches (Oracle keeps those changes, a PostgreSQL "
                   "block undoes them)")
        return
    for caught in found:
        handler, change, failure = (line_of(masked, i) for i in (caught.handler, caught.change, caught.failure))
        if caught.unverified:
            report.add(CAUGHT_ERROR_UNDO, Handling.REVIEW,
                       f"the statement on line {change} can fail in a RETURNING ... INTO after the rows were changed, "
                       "because PixelVyne cannot tell that it returns at most one row and that the variable is large enough "
                       "and of the right type, and the "
                       f"handler on line {handler} catches that error: a PostgreSQL block undoes the change then, and "
                       "what Oracle keeps was not verified",
                       change, masked.splitlines()[change - 1].strip())
            continue
        what = (f"the change on line {change} can be followed by an error on line {failure}" if caught.change
                != caught.failure else f"the statement on line {change} can fail after it already changed data")
        report.add(CAUGHT_ERROR_UNDO, Handling.REVIEW,
                   f"{what}, which the handler on line {handler} catches: Oracle keeps what the block changed before "
                   "the error, a PostgreSQL block with an exception handler undoes it",
                   change, masked.splitlines()[change - 1].strip())


CAUGHT_ERROR_UNDO = "CAUGHT_ERROR_UNDO"
OUTSIDE_SCHEMA_MAP = "OUTSIDE_SCHEMA_MAP"
INVOKER_RIGHTS = "INVOKER_RIGHTS"
QUOTED_NAME = "QUOTED_NAME"
_QUOTED_HEAD = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:GLOBAL\s+TEMPORARY\s+)?(?:(?:NO)?FORCE\s+)?(?:(?:NON)?EDITIONABLE\s+)?"
    r"(?:TABLE|VIEW|SEQUENCE)\s+(?:(\"(?:[^\"]|\"\")+\"|[\w$#]+)\s*\.\s*)?(\"(?:[^\"]|\"\")+\"|[\w$#]+)", re.I)


def _case_sensitive(owner: str | None, name: str) -> str | None:
    """The part of a declared name that is quoted and not all upper case, or that no object id can hold: the name itself, else its schema
    ("Hr"."DEPT" is no table of the schema HR); None when Oracle folds both."""
    from app.parsers.unsupported_names import is_supported
    from app.schema.schema_map import quoted_lookalike

    return next((part for part in (name, owner)
                 if part and (quoted_lookalike(part) or part[0] == '"' and not is_supported(part))), None)


def quoted_case_names(objects: Iterable) -> dict[str, str]:
    """{object_id: its name as declared} for each table, view or sequence declared with a quoted,
    case-sensitive name ("Emp", "emp"): to Oracle not EMP. Object ids, test keys, target checks and the
    M3a plan fold names to lower case, so such an object cannot be checked or tested safely: it and
    everything that uses it go to review (17 Dec validation of #53). A quoted upper-case name ("EMP") is
    EMP, and fine. The same for one in a schema declared so ("Hr"."DEPT"), which gives the schema's name."""
    from app.parsers.unsupported_names import QuotedNames, has_stand_in, named_places

    objects = list(objects)
    found = QuotedNames()
    markers = {d for obj in objects for d in obj.depends_on if d.startswith("unresolved:") and has_stand_in(d)}
    if markers:                          # names no object id can hold ("My Table"), declared here or only used
        written, places = named_places(objects, markers)
        for found_marker in sorted(markers):
            found[found_marker] = written.get(found_marker, '"?"')
            found.named_by[found_marker] = places.get(found_marker, "")
    for obj in objects:
        if getattr(obj.type, "value", obj.type) not in ("table", "view", "sequence"):
            continue
        try:
            head = _QUOTED_HEAD.match(mask_oracle(obj.source_code))
        except ValueError:
            continue
        if head and (declared := _case_sensitive(*head.groups())):
            found[obj.object_id] = declared
    return found


_QUOTED_ANYWHERE = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:GLOBAL\s+TEMPORARY\s+)?(?:(?:NO)?FORCE\s+)?(?:(?:NON)?EDITIONABLE\s+)?"
    r"(TABLE|VIEW|SEQUENCE)(?:\s+|(?=\"))(?:IF\s+NOT\s+EXISTS(?:\s+|(?=\")))?"
    r"(?:(\"(?:[^\"]|\"\")+\"|[\w$#]+)\s*\.\s*)?(\"(?:[^\"]|\"\")+\"|[\w$#]+)", re.I)


def quoted_case_declarations(texts: Iterable[str]) -> dict[str, str]:
    """{object_id: name as declared} for every table, view or sequence the texts CREATE with a quoted,
    case-sensitive name, read from raw DDL (no parse needed), for code that has only the sources, such
    as the M3a plan. Same rule as quoted_case_names."""
    from app.contracts.object_ids import make_object_id, normalize_identifier
    from app.parsers.unsupported_names import object_name
    from app.schema.schema_map import upload_schema

    found: dict[str, str] = {}
    for text in texts:
        try:
            masked = mask_oracle(text)
        except ValueError:
            continue
        for match in _QUOTED_ANYWHERE.finditer(masked):
            declared = _case_sensitive(match.group(2), match.group(3))
            if declared is None:
                continue
            try:
                schema = normalize_identifier(match.group(2)) if match.group(2) else upload_schema()
                found[make_object_id(match.group(1).lower(), object_name(match.group(3)),
                                     schema=schema)] = declared
            except ValueError:
                continue
    return found


def quoted_name_reason(object_id: str, declared: str, *, own: bool, how: str = "uses",
                       named_by: str = "") -> str:
    """Why an object cannot be checked: it is ``object_id`` (``own``), or it reaches it, ``how`` being
    "uses", "references" (a foreign key, directly or through other tables) or "names in a string"
    (dynamic SQL)."""
    from app.parsers.unsupported_names import has_stand_in, shown

    if has_stand_in(object_id):          # its id is a stand-in, which says nothing to a reader
        name = shown(declared)
        what = (f"it is declared as {name}" if own else f"a string in it (dynamic SQL) names {name}"
                if how == "names in a string" else f"it uses or reaches {name}")
        return (f"{what}{f', which is named in {named_by}' if named_by and not own else ''}: a quoted name with "
                "characters PixelVyne does not support (letters, digits, _, $ and # only), so it can neither check nor "
                "test what depends on it")
    name = object_id.split(':', 1)[1]
    what = ("it is" if own else f"a string in it (dynamic SQL) names {name}, which is" if how == "names in a string"
            else f"it {how} {name}, which is")
    if declared.strip('"').lower() != name.split(".")[-1]:
        what += f" in the schema {declared} ({declared}.{name.split('.')[-1]}),"            # the schema is the quoted one
    else:
        what += f" declared as {declared},"
    return (f"{what} a quoted, case-sensitive name. PixelVyne's target checks, schema plans "
            "and test data fold names to lower case, so it cannot check or test this safely: quoted mixed-case "
            "names are not supported yet")
_INVOKER_RIGHTS = re.compile(r"\bAUTHID\s+CURRENT_USER\b", re.I)


def quoted_case_referrers(objects: Iterable, quoted: Mapping[str, str]) -> dict[str, str]:
    """{table id: the quoted-case table it reaches} for each table whose foreign keys lead, directly or
    through other tables, to a table declared with a quoted, case-sensitive name. The M3a plan refuses
    such a table and its target check could not be trusted, so it is missing with the reason, like the
    quoted table, and blocks only what uses it (21 Dec validation)."""
    tables = {o.object_id: o for o in objects if getattr(o.type, "value", o.type) == "table"}
    referrers: dict[str, list[str]] = {}          # table id -> the tables whose foreign keys name it
    for object_id, table in tables.items():
        for ref in table.depends_on:
            referrers.setdefault(ref, []).append(object_id)
    found: dict[str, str] = {}
    queue = deque((q, q) for q in quoted)         # one walk back from the quoted tables: linear in the graph
    while queue:
        node, root = queue.popleft()
        for user in referrers.get(node, ()):
            if user not in quoted and user not in found:
                found[user] = root
                queue.append((user, root))
    return found


#: Code that runs SQL given as text, in the forms no package name gives away: EXECUTE IMMEDIATE, and OPEN
#: cursor FOR a string or a variable (_opens_for_text). The parser used to delete a one-line block comment
#: without leaving a space, so "EXECUTE/*c*/IMMEDIATE" reached us as "EXECUTEIMMEDIATE", "BEGIN/*c*/OPEN" as
#: "BEGINOPEN" and "FOR/*c*/v_sql" as "FORv_sql". remove_comments now leaves a space there, and the glued
#: forms are still matched, so source text glued that way (hand-built, or kept from before) still counts.
_DYNAMIC_SQL = re.compile(r"EXECUTE\s*IMMEDIATE", re.I)

#: Where a statement can start: after a non-word character, or glued to a keyword a removed comment once left
#: in front of it (BEGIN/*c*/OPEN, THEN/*c*/DBMS_SQL.PARSE, RETURN/*c*/DBMS_XMLGEN.GETXML).
_STATEMENT_START = (r"(?:(?<![\w$#])|(?<=BEGIN)|(?<=THEN)|(?<=ELSE)|(?<=LOOP)|(?<=RETURN)|(?<=WHEN)|(?<=AND)"
                    r"|(?<=OR)|(?<=NOT)|(?<=IF))")
_NAME = r'(?:[\w$#]+|"(?:[^"]|"")+")'
_CURSOR_REF = re.compile(rf"\s*{_NAME}(?:\s*\.\s*{_NAME})*\s*", re.I)
# Look ahead, never consume: an earlier word starting with OPEN (IF open_mode = 1 THEN OPEN rc FOR v_sql)
# must not hide the real OPEN (28 Dec).
_OPEN = re.compile(rf"{_STATEMENT_START}OPEN(?=[\s\w$#\"])(\s*+)(?=([^;]{{0,1200}}))", re.I)
_STATIC_QUERY = re.compile(r"\s*+(?:\(\s*+)*+(?:SELECT|WITH)(?![\w$#])", re.I)
_NOT_AN_EXPRESSION = re.compile(r"\s*(?::=|=>|=|\.|,|;|$)")
_FOR = re.compile(r"FOR", re.I)
_LOOKAHEAD = 400            # a cursor reference is short: FOR is looked for only this far after OPEN


def _opens_for_text(masked: str) -> bool:
    """Whether ``masked`` has OPEN cursor FOR something other than a static SELECT / WITH: a string, a
    variable or an expression, with any spacing (FOR v_sql, FOR(v_sql), FOR'...', FOR"V", across line
    breaks and comments, also where a removed comment once glued words: "FORv_sql", "rcFOR v_sql",
    "OPENrc FOR", "BEGINOPEN rc FOR"). A FOR standing on its own decides; only without one is a FOR glued
    to a neighbour tried. A FOR inside one word (OPEN c_forecast) and a word that starts with OPEN and holds
    FOR (opened_for) do not count; each would need two removed comments. Linear: each OPEN looks only
    _LOOKAHEAD characters ahead (28 Dec)."""
    for opening in _OPEN.finditer(masked):
        open_glued = not opening.group(1)
        rest = re.sub(r"\s+", " ", opening.group(2))      # a long comment kept as line breaks counts as one space
        standalone, glued = [], []
        for word in _FOR.finditer(rest, 0, min(len(rest), _LOOKAHEAD + 200)):
            i, j = word.start(), word.end()
            before_glued = i > 0 and (rest[i - 1].isalnum() or rest[i - 1] in "_$#")
            after_glued = j < len(rest) and (rest[j].isalnum() or rest[j] in "_$#")
            (glued if before_glued or after_glued else standalone).append((i, j, before_glued, after_glued))
        for i, j, before_glued, after_glued in standalone or glued:
            if before_glued and (after_glued or (open_glued and not re.search(r"[\s.\"]", rest[:i]))):
                continue                               # a FOR inside one word (c_forecast, opened_for)
            if not rest[:i].strip() or not _CURSOR_REF.fullmatch(rest, 0, i):
                continue
            if _STATIC_QUERY.match(rest, j) or _NOT_AN_EXPRESSION.match(rest, j):
                continue
            return True
    return False


#: A call into an Oracle-supplied package, by the prefixes Oracle uses for them: DBMS_, APEX_, UTL_, OWA_
#: (PL/SQL Web Toolkit), CTX_ (Oracle Text), HTMLDB_ and WWV_ (older APEX); also SYS. and quoted, with the
#: member called; a letter may be glued in front, which a removed comment once left after a keyword
#: (SELECT/*c*/DBMS_XMLGEN..., WHILE/*c*/DBMS_SQL..., DEFAULT/*c*/DBMS_SQL...). Many run SQL text (DBMS_SQL,
#: DBMS_XMLGEN, DBMS_XMLSAVE, DBMS_PARALLEL_EXECUTE, APEX_EXEC, OWA_UTIL.CELLSPRINT,
#: DBMS_UTILITY.EXEC_DDL_STATEMENT, ...), so while an upload declares quoted
#: case-sensitive names every such call counts as able to run SQL text, except what SQL_SAFE_PACKAGES lists.
_SQL_TEXT_PACKAGE = re.compile(
    r"(?<![0-9_$#.\"])(?:\"?SYS\"?\s*\.\s*)?\"?((?:DBMS|APEX|UTL|OWA|CTX|HTMLDB|WWV)_[A-Za-z0-9_$#]*)\"?\s*\.\s*"
    r"\"?([A-Za-z_][\w$#]*)?", re.I)

#: Oracle packages examined and found unable to run SQL text (24 Dec). None = every member; a set = only
#: those members (any other member of that package counts).
#: Whole packages: DBMS_OUTPUT (text output), DBMS_LOB (LOB locators), DBMS_RANDOM, DBMS_LOCK (sleep, user
#: locks), DBMS_APPLICATION_INFO (session labels), DBMS_CRYPTO (hashes, encryption), UTL_RAW, UTL_ENCODE,
#: UTL_I18N (byte and character conversions), UTL_FILE (operating-system files), UTL_SMTP and UTL_MAIL
#: (mail). Members only: DBMS_UTILITY (error and call stacks, timing, hashing, name splitting: not
#: EXEC_DDL_STATEMENT, ANALYZE_*, EXPAND_SQL_TEXT, COMPILE_SCHEMA...), DBMS_ASSERT (quoting and syntax checks:
#: not SQL_OBJECT_NAME or SCHEMA_NAME, which look objects up). Anything else counts until examined.
SQL_SAFE_PACKAGES: dict[str, frozenset[str] | None] = {
    "DBMS_OUTPUT": None, "DBMS_LOB": None, "DBMS_RANDOM": None, "DBMS_LOCK": None,
    "DBMS_APPLICATION_INFO": None, "DBMS_CRYPTO": None, "UTL_RAW": None, "UTL_ENCODE": None, "UTL_I18N": None,
    "UTL_FILE": None, "UTL_SMTP": None, "UTL_MAIL": None,
    "DBMS_UTILITY": frozenset({"FORMAT_ERROR_BACKTRACE", "FORMAT_ERROR_STACK", "FORMAT_CALL_STACK", "GET_TIME",
                               "GET_CPU_TIME", "GET_HASH_VALUE", "COMMA_TO_TABLE", "TABLE_TO_COMMA",
                               "NAME_TOKENIZE", "DB_VERSION", "PORT_STRING", "CURRENT_INSTANCE"}),
    "DBMS_ASSERT": frozenset({"NOOP", "ENQUOTE_NAME", "ENQUOTE_LITERAL", "SIMPLE_SQL_NAME",
                              "QUALIFIED_SQL_NAME"}),
}

#: Calls whose text arguments are only messages or session labels: a string passed straight to one
#: (DBMS_OUTPUT.PUT_LINE('Emp count: ' || n)) cannot be run as SQL, so it does not count (24 Dec).
_MESSAGE_CALL = re.compile(
    r"(?<![\w$#.\"])(?:\"?SYS\"?\s*\.\s*)?(?:\"?DBMS_OUTPUT\"?\s*\.\s*\"?PUT(?:_LINE)?\"?"
    r"|\"?DBMS_APPLICATION_INFO\"?\s*\.\s*\"?SET_(?:MODULE|ACTION|CLIENT_INFO)\"?"
    r"|\"?RAISE_APPLICATION_ERROR\"?)\s*\(", re.I)

_MASKED_STRING = re.compile(r"'([x\n]+)'")       # a blanked string literal, also one starting with a newline


def runs_sql_text(source: str) -> str | None:
    """What in ``source`` can run SQL given as text, named for a reason ("EXECUTE IMMEDIATE",
    "DBMS_XMLSAVE", "DBMS_UTILITY.EXEC_DDL_STATEMENT", "OPEN ... FOR a string or variable"), or None.
    Unreadable source raises ValueError: the caller decides (both callers fail closed)."""
    masked = mask_oracle(source)
    if _DYNAMIC_SQL.search(masked):
        return "EXECUTE IMMEDIATE"
    if _opens_for_text(masked):
        return "OPEN ... FOR a string or variable"
    for call in _SQL_TEXT_PACKAGE.finditer(masked):
        package, member = call.group(1).upper(), (call.group(2) or "").upper()
        if package not in SQL_SAFE_PACKAGES:
            return package
        allowed = SQL_SAFE_PACKAGES[package]
        if allowed is not None and member not in allowed:
            return f"{package}.{member}" if member else package
    return None


def _message_arguments(masked: str) -> list[tuple[int, int]]:
    """The spans of ``masked`` that are direct arguments of a message call (_MESSAGE_CALL): inside its
    brackets and not inside a further call or bracket, where a string is only that message."""
    spans: list[tuple[int, int]] = []
    for call in _MESSAGE_CALL.finditer(masked):
        depth, start = 1, call.end()
        for i in range(call.end(), len(masked)):
            if masked[i] == "(":
                if depth == 1:
                    spans.append((start, i))
                depth += 1
            elif masked[i] == ")":
                depth -= 1
                if depth == 1:
                    start = i + 1
                elif depth == 0:
                    spans.append((start, i))
                    break
    return spans


def quoted_names_in_strings(source: str, quoted: Mapping[str, str], *, bare: bool = False) -> list[str]:
    """The ids of the quoted-case objects whose declared name ("Emp") appears inside a string literal of
    ``source``: dynamic SQL that reaches them, which no dependency records (21 Dec validation). A match in
    a string that only mentions the name is also counted, except one passed straight to a message call
    (DBMS_OUTPUT.PUT_LINE, RAISE_APPLICATION_ERROR, DBMS_APPLICATION_INFO.SET_*). With ``bare``, the
    name without its quotes counts too, as a whole word ('Emp' in CHR(34) || 'Emp' || CHR(34), or in
    DBMS_ASSERT.ENQUOTE_NAME('Emp')). Unreadable source raises ValueError: the caller decides."""
    if not quoted:
        return []
    masked = mask_oracle(source, keep_positions=True)
    messages = _message_arguments(masked)
    strings = [source[m.start(1):m.end(1)] for m in _MASKED_STRING.finditer(masked)
               if not any(a <= m.start() < b for a, b in messages)]   # a message cannot be run (24 Dec)

    def named(declared: str) -> bool:
        if any(declared in text for text in strings):
            return True
        inner = re.compile(r"(?<![\w$#])" + re.escape(declared[1:-1].replace('""', '"')) + r"(?![\w$#])")
        return bare and any(inner.search(text) for text in strings)

    return sorted(i for i, declared in quoted.items() if named(declared))


def invoker_rights(obj, packages: Mapping[str, "PackageSymbols"] | None = None) -> bool:
    """Whether ``obj`` runs with invoker rights: AUTHID CURRENT_USER in its own source, or it is a member
    of a package declared so."""
    try:
        if _INVOKER_RIGHTS.search(mask_oracle(obj.source_code)):
            return True
    except ValueError:
        pass
    own = (getattr(obj, "package", None) or "").lower()
    symbols = {k.lower(): v for k, v in (packages or {}).items()}.get(own)
    return bool(symbols is not None and symbols.invoker_rights)


def _several_schemas(references: list[str]) -> bool:
    """Whether more than one schema is in play for an object: the map in force has several, or the object
    uses another schema than its own (decision D3: invoker rights go to review only then)."""
    from app.contracts.object_ids import parse_object_id
    from app.schema.active import active_schema_map

    if len(active_schema_map()) > 1:
        return True
    own = parse_object_id(references[0]).schema if references else None
    return any(parse_object_id(r).schema not in (None, own) for r in references[1:])
_ROUTINE_KINDS = {"function", "procedure", "view", "trigger", "package"}


def _beyond_gemini(references: list[str]) -> list[str]:
    """An object Gemini would convert that uses an object outside the upload schema: the approved
    prompt (llm_fallback) says nothing of the schema map, so Gemini would keep the Oracle schema's
    name where the map gives another one. Only the rules, which apply the map, may convert it."""
    from app.contracts.object_ids import parse_object_id
    from app.schema.schema_map import upload_schema

    upload = upload_schema()
    used = sorted({ref.schema for ref in map(parse_object_id, references[1:])
                   if ref.kind != "unresolved" and ref.schema not in (None, upload)})
    return [f"it uses objects in schema {schema}, and the Gemini prompt does not apply the schema map: "
            "only the deterministic rules may convert it" for schema in used]


def schema_map_findings(references: Iterable[str]) -> list[str]:
    """Why the schema map in force (app.schema.active) keeps an object from being converted.

    ``references``: the object's id first, then its ``depends_on``. Reported:
      - the object, or an uploaded object it uses, is in a schema the map leaves out: nothing says
        where it goes in PostgreSQL, so no rule and no model may guess (decision 3, 16 Dec);
      - the object is a routine, view or trigger outside the upload schema, or it uses one: only the
        upload schema's routines are deployed (pv_deployer works in public alone).
    Unresolved references are left to readiness, which stops them (EXTERNAL_REFERENCE) anyway.
    """
    from app.contracts.object_ids import parse_object_id
    from app.schema.active import active_schema_map
    from app.schema.schema_map import upload_schema

    schema_map, upload = active_schema_map(), upload_schema()
    problems = []
    for i, object_id in enumerate(references):
        ref = parse_object_id(object_id)
        if ref.kind == "unresolved" or ref.schema is None:
            continue
        what = "it is" if i == 0 else f"it uses {object_id.split(':', 1)[1].split('(', 1)[0]}, which is"
        if ref.schema not in schema_map:
            problems.append(f"{what} in Oracle schema {ref.schema}, which is not in the project's schema map")
        elif ref.schema != upload and ref.kind in _ROUTINE_KINDS:
            problems.append(f"{what} a {ref.kind} in schema {ref.schema}: only routines of the "
                            f"upload schema ({upload}) are deployed")
    return problems


def package_symbols(objects: Iterable) -> dict[str, PackageSymbols]:
    """{package name: its symbols} for the packages of the upload schema, the only ones deployed and
    the ones its code means by an unqualified ``pkg.member``. In a multi-schema upload another
    schema's package of the same name never stands in for it."""
    from app.schema.schema_map import upload_schema

    objects = list(objects)
    upload = upload_schema()
    own = [o for o in objects if o.object_id.split(":", 1)[1].split(".")[0] == upload]
    found = {o.name.lower(): analyze_package(o.source_code, [x.source_code for x in own if x is not o])
             for o in own if getattr(o.type, "value", o.type) == "package"}
    for name, symbols in found.items():
        if symbols.name != name:              # BODY"P": read as a package called body
            raise MigrationInputError(f"PixelVyne cannot tell the name of package {symbols.name} from its header. "
                                      "Nothing was migrated.")
    return found


class KnownNames(set):
    """The names of ``known_names``; of these ``standalone`` are the functions and procedures outside packages, and
    ``others`` the tables, views, sequences and packages."""

    standalone: frozenset[str] = frozenset()
    others: frozenset[str] = frozenset()
    #: The columns of the upload's tables and views (bare_names.uploaded_columns); None: not worked out, so no bare name is judged.
    columns: frozenset[str] | None = None
    schemas: frozenset[str] = frozenset()


def known_names(objects: Iterable) -> KnownNames:
    """Lower-case names an object's code may call or use, and the upload's columns: every uploaded object's name,
    each package member as ``pkg.member`` and bare ``member``, and the schemas. Routines and
    packages of another schema than the upload's are left out: deployed code cannot call them."""
    from app.schema.schema_map import upload_schema

    objects, upload = list(objects), upload_schema()
    found, standalone, others, schemas = KnownNames(), set(), set(), set()
    for obj in objects:
        schema = obj.object_id.split(":", 1)[1].split(".")[0].lower()
        found.add(schema)
        schemas.add(schema)
        kind = getattr(obj.type, "value", obj.type)
        if schema != upload and kind in ("function", "procedure", "package"):
            continue        # not callable from the deployed (upload schema) code: multi-schema uploads
        found.add(obj.name.lower())
        if getattr(obj, "package", None):
            found.add(f"{obj.package.lower()}.{obj.name.lower()}")
        elif kind != "trigger":
            (standalone if kind in ("function", "procedure") else others).add(obj.name.lower())
    found.standalone, found.others = frozenset(standalone), frozenset(others)
    found.schemas, found.columns = frozenset(schemas), uploaded_columns(objects)
    return found


def column_types(objects: Iterable) -> dict[str, str]:
    """``{"table.column": Oracle type}`` from the uploaded tables' DDL, for ``detect_features``."""
    from app.migration.plsql_translator import column_types_from_ddl

    return column_types_from_ddl(o.source_code for o in objects if getattr(o.type, "value", o.type) == "table")


# --- F2: CHAR(n) blank padding (found by the Orders & Inventory sample, 9 Dec) -----------------
# Oracle keeps a CHAR(n) value padded with blanks to n. LENGTH counts the padding, and a CHAR
# compared with a VARCHAR2 value uses non-padded comparison ('AB  ' <> 'AB'). PostgreSQL's char(n)
# ignores trailing blanks in both (length 2, 'AB' = 'AB'). So these uses go to review with a
# reason that says why. Detection only: nothing is rewritten.
_CHAR_TYPE = re.compile(r"^N?CHAR(?:\s*\(\s*(\d+)(?:\s+(?:BYTE|CHAR))?\s*\))?$", re.I)
_VARCHAR_TYPE = re.compile(r"^N?VARCHAR2?\b", re.I)
_TYPE_DECL = re.compile(
    r"(?:^|[(,;]|\bIS\b|\bAS\b|\bDECLARE\b)\s*"
    r"(?!(?:DECLARE|BEGIN|END|IS|AS|RETURN|CURSOR|TYPE|SUBTYPE|PRAGMA|FUNCTION|PROCEDURE)\b)"
    r"([A-Za-z_][\w$#]*)\s+(?:CONSTANT\s+)?"
    r"(?:IN\s+OUT\s+|IN\s+|OUT\s+)?(?:NOCOPY\s+)?"
    r"([A-Za-z_][\w$#]*(?:\s*\.\s*[A-Za-z_][\w$#]*\s*%\s*TYPE)?(?:\s*\(\s*\d+(?:\s+(?:BYTE|CHAR))?\s*\))?)",
    re.I | re.M)
_REF = r"(?:[A-Za-z_][\w$#]*\s*\.\s*)?[A-Za-z_][\w$#]*"
_LENGTH_OF = re.compile(rf"\b(LENGTHB?)\s*\(\s*({_REF})\s*\)", re.I)
_COMPARISON = re.compile(rf"(?<![\w$#.])({_REF})\s*(=|<>|!=|\^=)(?!>)\s*({_REF})(?![\w$#]|\s*[(.])", re.I)


def _kind(oracle_type: str) -> tuple[str, str] | None:
    """('char', 'CHAR(n)') or ('varchar', ...) for a type written in Oracle, else None."""
    text = " ".join(oracle_type.split())
    char = _CHAR_TYPE.match(text)
    if char:
        return "char", f"CHAR({char.group(1) or 1})"
    if _VARCHAR_TYPE.match(text):
        return "varchar", text.upper()
    return None


def _char_padding(masked: str, report: FeatureReport, columns: Mapping[str, str] | None) -> None:
    if columns is None:  # caller without table context: unchanged behaviour
        return
    qualified = {key.lower(): kind for key, t in columns.items() if (kind := _kind(t))}
    by_name: dict[str, set[tuple[str, str]]] = {}
    for key, kind in qualified.items():
        by_name.setdefault(key.rsplit(".", 1)[-1], set()).add(kind)
    # A bare column name counts only if it has the same kind in every table that has it.
    bare = {name: next(iter(kinds)) for name, kinds in by_name.items() if len({k for k, _ in kinds}) == 1
            and len(kinds) == 1}
    local: dict[str, tuple[str, str] | None] = {}
    for match in _TYPE_DECL.finditer(masked):
        name, written = match.group(1).lower(), match.group(2)
        anchor = re.fullmatch(r"([\w$#]+\.[\w$#]+)%TYPE", re.sub(r"\s+", "", written), re.I)
        local[name] = qualified.get(anchor.group(1).lower()) if anchor else _kind(written)

    def kind_of(ref: str) -> tuple[str, str] | None:
        ref = re.sub(r"\s+", "", ref).lower()
        if "." in ref:
            return qualified.get(ref) or bare.get(ref.rsplit(".", 1)[1])
        return local[ref] if ref in local else bare.get(ref)

    for match in _LENGTH_OF.finditer(masked):
        kind = kind_of(match.group(2))
        if kind and kind[0] == "char":
            report.add("CHAR_PADDING", Handling.REVIEW,
                       f"{match.group(1).upper()} of {kind[1]} value {' '.join(match.group(2).split())}: "
                       "Oracle counts the blank padding, PostgreSQL does not",
                       line_of(masked, match.start()), " ".join(match.group(0).split()))
    for match in _COMPARISON.finditer(masked):
        left, right = kind_of(match.group(1)), kind_of(match.group(3))
        if left and right and {left[0], right[0]} == {"char", "varchar"}:
            char_side = match.group(1) if left[0] == "char" else match.group(3)
            char_type = left[1] if left[0] == "char" else right[1]
            report.add("CHAR_PADDING", Handling.REVIEW,
                       f"{char_type} value {' '.join(char_side.split())} compared with a VARCHAR2 value: Oracle "
                       "compares without padding ('AB  ' <> 'AB'), PostgreSQL ignores trailing blanks",
                       line_of(masked, match.start()), " ".join(match.group(0).split()))


_WORD = re.compile(r'"[^"]*"|[A-Za-z_][\w$#]*')
_ID = r'"[^"]+"|[A-Za-z_][\w$#]*'  # an identifier, quoted or not
_DECLARED = [
    re.compile(rf"(?:^|[(,;]|\bIS\b|\bAS\b|\bDECLARE\b|\bBEGIN\b)\s*({_ID})\s+(?:CONSTANT\s+)?"
               r"(?:IN\s+OUT\s+|IN\s+|OUT\s+)?(?:NOCOPY\s+)?[A-Za-z_][\w$#.%]*", re.I | re.M),
    re.compile(rf"\b(?:TYPE|SUBTYPE|CURSOR)\s+({_ID})", re.I),
    re.compile(rf"\bFOR\s+({_ID})\s+IN\b", re.I),
    re.compile(rf"<<\s*({_ID})\s*>>"),
    re.compile(rf"\b(?:FUNCTION|PROCEDURE|TRIGGER|VIEW)\s+(?:(?:{_ID})\s*\.\s*)?({_ID})", re.I),
    re.compile(rf"(?:\bFROM|\bJOIN|,)\s+[A-Za-z_][\w$#.]*\s+({_ID})", re.I),  # table aliases
]
_CURSOR_ATTRIBUTES = {"FOUND", "NOTFOUND", "ISOPEN", "ROWCOUNT", "BULK_ROWCOUNT", "BULK_EXCEPTIONS"}
#: Function names a pattern above already reports (so they are recognised, never unknown).
_PATTERN_FUNCTIONS = re.compile(
    r"^(?:MONTHS_BETWEEN|NEXT_DAY|LISTAGG|NVL2|INSTR|SYS_GUID|REGEXP_\w+|SYS_CONNECT_BY_PATH|"
    r"RAISE_APPLICATION_ERROR|NVL|DECODE|TRUNC|ADD_MONTHS|LAST_DAY)$", re.I)


def _unknown_constructs(
    masked: str, report: FeatureReport, packages: Mapping[str, PackageSymbols], names: Iterable[str] | None,
    package: str | None = None,
) -> None:
    """UNKNOWN_CONSTRUCT for reserved words, calls and attributes that are not allow-listed."""
    # Names compare the way Oracle compares them: unquoted names fold to upper case, quoted
    # names are exact ("mystery" and "MYSTERY" are different; MYSTERY and "MYSTERY" are the
    # same). Uploaded names arrive case-folded (normalize_identifier), so they are treated as
    # unquoted; a quoted mixed-case object in the upload therefore fails closed (review).
    known = {n.upper() for n in (names or ())} | {k.upper() for k in packages}
    known |= {member.upper() for pkg in packages.values() for member in pkg.members}
    declared = {_canonical(m.group(1)) for pattern in _DECLARED for m in pattern.finditer(masked)}
    package_members = {k.upper(): {m.upper() for m in pkg.members} for k, pkg in packages.items()}

    def unknown(index: int, text: str, detail: str) -> None:
        report.add(UNKNOWN_CONSTRUCT, Handling.REVIEW, detail, line_of(masked, index), text)

    for match in _WORD.finditer(masked):
        word = match.group(0)
        before = masked[:match.start()].rstrip()
        if before.endswith((".", "%", ":")):
            continue  # part of a qualified name (checked with its first part), an attribute or a bind
        upper = word.upper()
        after = masked[match.end():]
        # INSERT INTO t (a, b) and REFERENCES t (a) name a table and its columns, not a call.
        table_context = re.search(r"\b(?:INTO|REFERENCES|TABLE)$", before, re.I) is not None
        chain = _CHAIN.match(after)
        if chain:
            # The complete qualified identifier, resolved as a whole: schema.routine,
            # package.member or schema.package.member (quoted parts included).
            written = [word, *_PART.findall(chain.group(1))]
            parts = [_canonical(p) for p in written]
            # A system package (DBMS_x.y, SYS.UTL_x.y) is reported by its own finding, which
            # needs the unquoted package name followed by a dot: so only an unquoted part
            # before the last one counts, never the called name itself (utl_thing( is unknown).
            system = any(w.upper().startswith(("DBMS_", "UTL_")) for w in written[:-1])
            # t2.id(+) is the old outer-join marker (OUTER_JOIN_PLUS reports it), not a call.
            outer_join = chain.group(2) and re.match(r"\(\s*\+\s*\)", after[chain.start(2):])
            if chain.group(2) and not table_context and not system and not outer_join and not _qualified_call_known(
                parts, known, package_members, declared
            ):
                text = ".".join(written)
                unknown(match.start(), text + "(",
                        f"call to {text}, which is not in the upload or the allow-list")
            continue
        called = re.match(r"\s*\(", after) is not None and not table_context
        if word.startswith('"'):
            # A quoted call is a call: it fails closed unless that exact identifier is known.
            name = _canonical(word)
            if called and not (name in known or name in declared or name in ALLOWED_FUNCTIONS):
                unknown(match.start(), f"{word}(", f"function {word} is not on the allow-list")
            continue
        if upper == "SQL" and re.match(r"\s*%", after):
            continue  # SQL%ROWCOUNT and friends: IMPLICIT_CURSOR_ATTRIBUTE reports it
        if upper in ORACLE_RESERVED:
            if upper not in ALLOWED_WORDS and not _recognised_at(report, upper):
                unknown(match.start(), upper, f"reserved word {upper} is not on the allow-list")
            continue
        if called and not (
            upper in SYNTAX_WORDS or upper in ALLOWED_FUNCTIONS or _PATTERN_FUNCTIONS.match(upper)
            or upper in known or upper in declared
        ):
            unknown(match.start(), f"{upper}(", f"function {upper} is not on the allow-list")

    columns = getattr(names, "columns", None)
    if columns is not None:
        uploaded = columns | names.standalone | names.others | names.schemas | {k.lower() for k in packages}
        own = packages.get((package or "").lower())
        if own is not None:                  # what its package declares outside the members
            uploaded |= {v.lower() for v in own.variables} | {m.lower() for m in own.members}
            uploaded |= {w.strip('"').lower() for d in own.other_declarations for w in d.split()}
        inside: dict[str, set[str] | None] = dict.fromkeys(names.standalone | names.others)
        for key, symbols in packages.items():
            inside[key.lower()] = {v.lower() for v in symbols.variables} | {m.lower() for m in symbols.members} | {
                w.strip('"').lower() for d in symbols.other_declarations for w in d.split()}
        for name, position in unknown_names(masked, uploaded, names.schemas, inside):
            unknown(position, name, f"{name} is no variable, column or uploaded routine that this code can call: it can be a "
                                    "function that is called without brackets, and nothing says what it does")

    for match in re.finditer(r"([A-Za-z_][\w$#]*)\s*%\s*([A-Za-z_]+)", masked):
        prefix, attribute = match.group(1).upper(), match.group(2).upper()
        if attribute in ("TYPE", "ROWTYPE"):
            continue  # %TYPE / %ROWTYPE are a rule
        if prefix == "SQL" and attribute in _CURSOR_ATTRIBUTES:
            continue  # reported as IMPLICIT_CURSOR_ATTRIBUTE
        if attribute in _CURSOR_ATTRIBUTES:
            report.add("CURSOR_ATTRIBUTE", Handling.LLM, "explicit cursor attribute (%FOUND, %NOTFOUND ...)",
                       line_of(masked, match.start()), f"{match.group(1)}%{match.group(2)}")
        else:
            unknown(match.start(), f"%{attribute}", f"attribute %{attribute} is not on the allow-list")


#: Reserved words that belong to a feature already reported for the object (so the object
#: keeps that feature's route, e.g. Gemini for collections and explicit cursors).
_PART_OF = {
    "INDEX": "COLLECTION",
    "TABLE": "COLLECTION",
    "CURSOR": "EXPLICIT_CURSOR",
    "FETCH": "EXPLICIT_CURSOR",
    "CURRENT": "EXPLICIT_CURSOR",
}


#: One to three more parts after a name (".b", ".b.c", ".b.c.d"), then maybe "(".
_PART = re.compile(r'"[^"]*"|[A-Za-z_][\w$#]*')
#: Collection methods that take arguments: the only calls accepted on a declared name
#: (v.EXTEND(1), v.EXISTS(i)). Anything else on a declared record or collection is unknown.
_COLLECTION_METHODS = frozenset({"EXISTS", "DELETE", "EXTEND", "TRIM", "PRIOR", "NEXT"})
_CHAIN = re.compile(r'((?:\s*\.\s*(?:"[^"]*"|[A-Za-z_][\w$#]*)){1,3})\s*(\()?')


def _canonical(identifier: str) -> str:
    """Oracle's view of an identifier: unquoted folds to upper case, quoted stays exact."""
    if len(identifier) >= 2 and identifier[0] == identifier[-1] == '"':
        return identifier[1:-1]
    return identifier.upper()


def _qualified_call_known(
    parts: list[str], known: set[str], packages: Mapping[str, set[str]], declared: set[str]
) -> bool:
    """Whether a qualified call resolves as a whole: a known qualifier alone is not enough.

    ``parts`` are canonical (see _canonical); ``packages`` maps a canonical package name to its
    canonical member names.

    Accepted: a collection method with arguments on a declared name (v.EXTEND(1),
    v.EXISTS(i), see _COLLECTION_METHODS; any other call on a declared record or collection
    is unknown); ``pkg.member`` for a package in ``packages`` (an undeclared
    member is reported by _package_references); ``pkg.member`` from the upload;
    ``schema.routine`` whose schema and routine are both in the upload; and
    ``schema.pkg.member`` whose schema is in the upload and whose member is declared in the
    package (from ``packages``, or ``pkg.member`` in the upload).
    """
    if parts[0] in declared:
        return len(parts) == 2 and parts[1] in _COLLECTION_METHODS
    if len(parts) == 2:
        head, last = parts
        if head in packages:
            return True  # pkg.member: _package_references reports an undeclared member
        return f"{head}.{last}" in known or (head in known and last in known)
    if len(parts) == 3:
        schema, package, member = parts
        if package in packages:
            return schema in known and member in packages[package]
        return schema in known and f"{package}.{member}" in known
    return False


def _recognised_at(report: FeatureReport, word: str) -> bool:
    """A reserved word some finding already reports (ROWID, GOTO, MINUS, INTERSECT ...)."""
    return any(
        word in re.findall(r"[A-Z_$#]+", (f.text or "").upper()) or f.feature in (word, _PART_OF.get(word))
        for f in report.findings
    )


def _member_calls(masked: str, report: FeatureReport, own: str | None, packages: Mapping[str, PackageSymbols],
                  names: Iterable[str] | None, columns: Mapping[str, str] | None) -> None:
    """A package's routine called from outside the package by its bare name (PLS-00201 in Oracle)."""
    from app.schema.schema_map import upload_schema

    inside: set[str] = set()
    if own in packages:                       # its own routines, variables, cursors, types and exceptions come first
        symbols = packages[own]
        inside = {*symbols.members, *symbols.variables,
                  *(word.strip('"').lower() for d in symbols.other_declarations for word in d.split()[:2])}
    outside = {member: pkg.name for name, pkg in sorted(packages.items()) if name != own
               for member in pkg.members if member not in inside}
    standalone = names.standalone if isinstance(names, KnownNames) else frozenset()
    others = names.others if isinstance(names, KnownNames) else frozenset()
    bare = {m for pkg in packages.values() for m in pkg.without_arguments} - others
    column_names = {key.rsplit(".", 1)[-1].lower() for key in columns or ()}
    for call in member_calls(masked, {m: p for m, p in outside.items() if m not in standalone}, bare, column_names,
                             upload_schema()):
        report.add("UNQUALIFIED_MEMBER_CALL", Handling.REVIEW, (
            f"calls {call.written}, and the upload has a routine of that name only inside package {call.package}: "
            f"from outside, Oracle finds it only as {call.package}.{call.member} (PLS-00201). A synonym could make "
            "this valid, but PixelVyne does not follow synonyms"), line_of(masked, call.start), call.written)


def _package_options(masked: str, report: FeatureReport, own: str | None, packages: Mapping[str, PackageSymbols],
                     references: Iterable[str] | None) -> None:
    """Options of CREATE PACKAGE that keep an object from being converted: one PixelVyne does not know (Oracle may
    refuse the package), on the package's own routines and on all code that uses it; and ACCESSIBLE BY, on code it
    does not list (Oracle refuses it, PLS-00904, but PostgreSQL has no such limit, so the converted call would work)."""
    first = next(iter(references or ()), None)
    kind, path = first.split(":", 1) if first else (None, "")
    path = path.split("(")[0].split(".")                          # [schema, name] or [schema, package, routine]
    if own is not None:
        kind = "package"                                          # ACCESSIBLE BY lists the unit, not its routines
    names = {path[1], ".".join(path[:2])} if len(path) > 1 else {own}
    for package, symbols in packages.items():
        if package == own:
            if symbols.option_problem:
                report.add("PACKAGE_OPTION", Handling.REVIEW,
                           f"package {symbols.name}: {symbols.option_problem} is not known to be valid Oracle")
            continue
        listed = symbols.accessible_by is None or any(
            name in names and wanted in (None, kind) for wanted, name in symbols.accessible_by)
        if listed and not symbols.option_problem:
            continue
        used = re.search(rf'(?<![\w$#])"?{re.escape(package)}"?\s*\.', masked, re.I)
        if not used:
            continue
        where = line_of(masked, used.start()), " ".join(used.group(0).split())
        if symbols.option_problem:
            report.add("PACKAGE_OPTION", Handling.REVIEW, (
                f"it uses package {symbols.name}, whose {symbols.option_problem} is not known to be valid Oracle"), *where)
        if not listed:
            report.add("PACKAGE_NOT_ACCESSIBLE", Handling.REVIEW, (
                f"it uses package {symbols.name}, whose ACCESSIBLE BY does not list it (PLS-00904 in Oracle)"), *where)


def _private_references(
    masked: str, report: FeatureReport, own: str | None, packages: Mapping[str, PackageSymbols]
) -> None:
    """OC-40: a private package member used from outside the package (PLS-00302 in Oracle)."""
    from app.schema.schema_map import upload_schema

    variables = {name: frozenset(v.upper() for v in pkg.variables) for name, pkg in packages.items()}
    interfaces = {name: pkg.interface for name, pkg in packages.items()}
    for found in private_references(masked, own, interfaces, variables, upload_schema()):
        report.add("PRIVATE_PACKAGE_MEMBER", Handling.REVIEW, found.detail, line_of(masked, found.start), found.name)


def _package_references(
    masked: str, report: FeatureReport, own: str | None, packages: Mapping[str, PackageSymbols]
) -> None:
    def classify(pkg: PackageSymbols, item: str, how: str) -> None:
        if item in pkg.members:
            report.add("PACKAGE_CALL", Handling.RULE, f"calls {pkg.name}.{item}")
        elif item in pkg.variables:
            var = pkg.variables[item]
            label = "constant" if var.constant else "variable"
            if var.inlinable:
                report.add(f"PACKAGE_{label.upper()}", Handling.RULE, f"{pkg.name}.{item} inlined ({label})")
            else:
                report.add("PACKAGE_STATE", Handling.REVIEW,
                           f"package state {pkg.name}.{item}: {var.why_not_inlinable}")
        else:
            report.add("PACKAGE_UNKNOWN", Handling.REVIEW, f"{how} {pkg.name}.{item} is not declared in the package")

    for match in re.finditer(r"(?<![\w$#.])([A-Za-z_][\w$#]*)\s*\.\s*([A-Za-z_][\w$#]*)", masked):
        pkg = packages.get(match.group(1).lower())
        if pkg:
            classify(pkg, match.group(2).lower(), "reference to")

    _private_references(masked, report, own, packages)

    if own and own in packages:
        pkg = packages[own]
        for name in pkg.variables:
            if re.search(rf"(?<![\w$#.]){re.escape(name)}(?![\w$#])", masked, re.I):
                classify(pkg, name, "use of")
        header = re.match(r"\s*(?:FUNCTION|PROCEDURE)\s+([A-Za-z_][\w$#]*)", masked, re.I)
        own_name = header.group(1).lower() if header else None
        body = masked[header.end():] if header else masked
        for name in pkg.members:
            if re.search(rf"(?<![\w$#.]){re.escape(name)}\s*\(", body, re.I):
                what = "recursive call" if name == own_name else f"calls {pkg.name}.{name}"
                report.add("PACKAGE_INTERNAL_CALL", Handling.RULE, f"{what} (unqualified; qualified in PostgreSQL)")
