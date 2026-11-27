"""Readiness report and repair tickets (contract 0.8).

Both are part of every ``MigrationRun`` (pipeline.py). The fields are the ones agreed in the
M1 proposal, section 5 (Aarsh, 18 and 19 Nov).

**ReadinessReport (G9).** Built from the analysis alone, before anything is converted, and
present even in a run that did not start. One ``ReadinessObject`` per discovered object (its
route, where it is, whether it can proceed and what blocks it) and every ``ReadinessFinding``
sorted by file and line. Each finding code has one severity:

* ``blocker``: UNRESOLVED_REFERENCE (a name in no uploaded file). Stops the objects in
  ``blocks``, not the run.
* ``requires_decision``: EXTERNAL_REFERENCE (another schema, or PUBLIC). Stops the objects
  in ``blocks`` until someone decides.
* ``review_required``: UNKNOWN_CONSTRUCT (not recognised), UNSUPPORTED_CONSTRUCT (recognised,
  no deterministic rule) and REVIEW_FEATURE (a D5 feature). The object goes to a human.
* ``warning``: ANALYSIS_INCOMPLETE (dynamic SQL and the like), DEPENDENCY_CYCLE and
  SEMANTIC_RISK (GREATEST, LEAST). The object proceeds; the warning stays visible.

Duplicates are not a finding: they stop the run before analysis (MigrationInputError).
An object can proceed exactly when no blocker or requires_decision finding lists it in
``blocks``; ``blocked_by`` then says what stops it: the unresolved reference, or the root
object it depends on (G5: the root only). There is no single readiness score.

**RepairTicket (G6, first half of G10).** One per ``needs_human`` object, built from its
outcome and the analysis without running anything again: where it failed and on what
basis, why it took its route, the attempts and the last error, what it blocks, the calls
that reproduce it, its impact (references.py) and a label for every linked object. A ticket
is ``open`` when a run creates it; the other statuses belong to the human-fix loop.

**Secrets.** Neither model has a field for connection details, and the run's validator
refuses a URL with credentials or a password anywhere in them.
"""

from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.contracts.models import ObjectType
from app.contracts.object_ids import is_object_id, parse_object_id
from app.contracts.statuses import ObjectStatus, Route

_STRICT = ConfigDict(extra="forbid", frozen=True)


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


def _source_object(value: str) -> str:
    """An object_id of something discovered in the sources (not an unresolved reference)."""
    if parse_object_id(value).kind == "unresolved":
        raise ValueError(f"expected a discovered object, got the unresolved reference {value}")
    return value


def _object_or_unresolved(values: list[str]) -> list[str]:
    for value in values:
        if not is_object_id(value):
            raise ValueError(f"expected an object_id or unresolved reference, got {value!r}")
    return values


# ---------------------------------------------------------------- readiness (G9)

class Severity(str, Enum):
    BLOCKER = "blocker"
    REQUIRES_DECISION = "requires_decision"
    REVIEW_REQUIRED = "review_required"
    WARNING = "warning"


class FindingCode(str, Enum):
    UNRESOLVED_REFERENCE = "UNRESOLVED_REFERENCE"
    EXTERNAL_REFERENCE = "EXTERNAL_REFERENCE"
    UNKNOWN_CONSTRUCT = "UNKNOWN_CONSTRUCT"
    UNSUPPORTED_CONSTRUCT = "UNSUPPORTED_CONSTRUCT"
    REVIEW_FEATURE = "REVIEW_FEATURE"
    ANALYSIS_INCOMPLETE = "ANALYSIS_INCOMPLETE"
    DEPENDENCY_CYCLE = "DEPENDENCY_CYCLE"
    SEMANTIC_RISK = "SEMANTIC_RISK"


#: Each code has exactly one severity (agreed 18 Nov).
SEVERITY_OF = {
    FindingCode.UNRESOLVED_REFERENCE: Severity.BLOCKER,
    FindingCode.EXTERNAL_REFERENCE: Severity.REQUIRES_DECISION,
    FindingCode.UNKNOWN_CONSTRUCT: Severity.REVIEW_REQUIRED,
    FindingCode.UNSUPPORTED_CONSTRUCT: Severity.REVIEW_REQUIRED,
    FindingCode.REVIEW_FEATURE: Severity.REVIEW_REQUIRED,
    FindingCode.ANALYSIS_INCOMPLETE: Severity.WARNING,
    FindingCode.DEPENDENCY_CYCLE: Severity.WARNING,
    FindingCode.SEMANTIC_RISK: Severity.WARNING,
}
#: Severities that stop the objects in ``blocks``.
STOPPING = frozenset({Severity.BLOCKER, Severity.REQUIRES_DECISION})


class ReadinessFinding(BaseModel):
    """One finding: where it is (file line and the words there), what it means and what it would stop."""

    model_config = _STRICT

    severity: Severity
    code: FindingCode
    object_id: str
    source_file: str | None = None
    line: int | None = Field(default=None, ge=1)   # 1-based line in source_file; None: no single line (a cycle)
    text: str | None = None                         # the words on that line
    detail: str
    blocks: list[str] = Field(default_factory=list)   # object_ids this finding stops

    _object_id = field_validator("object_id")(_source_object)
    _detail = field_validator("detail")(_not_blank)

    @field_validator("blocks")
    @classmethod
    def _blocks(cls, value: list[str]) -> list[str]:
        for object_id in value:
            _source_object(object_id)
        if len(set(value)) != len(value):
            raise ValueError("blocks lists an object more than once")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> ReadinessFinding:
        if self.severity is not SEVERITY_OF[self.code]:
            raise ValueError(f"{self.code.value} is a {SEVERITY_OF[self.code].value} finding, not {self.severity.value}")
        if self.severity in STOPPING and self.object_id not in self.blocks:
            raise ValueError(f"a {self.severity.value} finding stops its own object: blocks must include it")
        if self.severity is Severity.WARNING and self.blocks:
            raise ValueError("a warning stops nothing: blocks must be empty")
        if (self.line is None) != (self.text is None):
            raise ValueError("give line and text together, or neither")
        if self.line is not None and self.source_file is None:
            raise ValueError("a line needs its source_file")
        return self

    @property
    def sort_key(self) -> tuple:
        return (self.source_file or "", self.line or 0, self.object_id, self.code.value)


class ReadinessObject(BaseModel):
    model_config = _STRICT

    object_id: str
    type: ObjectType
    route: Route
    source_file: str | None = None
    line: int | None = Field(default=None, ge=1)   # its CREATE line in source_file
    can_proceed: bool
    blocked_by: list[str] = Field(default_factory=list)   # unresolved references, or the root objects

    _object_id = field_validator("object_id")(_source_object)
    _blocked_by = field_validator("blocked_by")(_object_or_unresolved)

    @model_validator(mode="after")
    def _consistent(self) -> ReadinessObject:
        if parse_object_id(self.object_id).kind != self.type.value:
            raise ValueError(f"{self.object_id} is not a {self.type.value}")
        if self.can_proceed == bool(self.blocked_by):
            raise ValueError("an object can proceed exactly when nothing blocks it (blocked_by is empty)")
        if self.object_id in self.blocked_by:
            raise ValueError(f"{self.object_id} cannot block itself")
        if self.line is not None and self.source_file is None:
            raise ValueError("a line needs its source_file")
        return self


class ReadinessReport(BaseModel):
    """G9: every object's route and whether it can proceed, and every finding, before conversion."""

    model_config = _STRICT

    objects: list[ReadinessObject]
    findings: list[ReadinessFinding] = Field(default_factory=list)   # sorted by file and line
    can_proceed: list[str]                       # derived from objects, in their order
    cannot_proceed: list[str]

    @model_validator(mode="after")
    def _consistent(self) -> ReadinessReport:
        ids = [o.object_id for o in self.objects]
        twice = sorted({i for i in ids if ids.count(i) > 1})
        if twice:
            raise ValueError(f"more than one readiness entry for: {', '.join(twice)}")
        known = set(ids)
        for finding in self.findings:
            unknown = sorted({finding.object_id, *finding.blocks} - known)
            if unknown:
                raise ValueError(f"a {finding.code.value} finding names objects not in the report: {', '.join(unknown)}")
        if [f.sort_key for f in self.findings] != sorted(f.sort_key for f in self.findings):
            raise ValueError("findings must be sorted by file and line")
        stopped = {b for f in self.findings if f.severity in STOPPING for b in f.blocks}
        for obj in self.objects:
            if obj.can_proceed == (obj.object_id in stopped):
                state = "can proceed" if obj.can_proceed else "cannot proceed"
                raise ValueError(f"{obj.object_id} {state}, but the blocker and requires_decision findings say otherwise")
            for blocker in obj.blocked_by:
                if parse_object_id(blocker).kind != "unresolved" and blocker not in known:
                    raise ValueError(f"{obj.object_id} is blocked by {blocker}, which is not in the report")
        if self.can_proceed != [o.object_id for o in self.objects if o.can_proceed]:
            raise ValueError("can_proceed must list the objects that can proceed, in the report's order")
        if self.cannot_proceed != [o.object_id for o in self.objects if not o.can_proceed]:
            raise ValueError("cannot_proceed must list the objects that cannot proceed, in the report's order")
        return self

    @classmethod
    def of(cls, objects: list[ReadinessObject], findings: list[ReadinessFinding]) -> ReadinessReport:
        """The report with its findings sorted and both lists derived."""
        return cls(objects=objects, findings=sorted(findings, key=lambda f: f.sort_key),
                   can_proceed=[o.object_id for o in objects if o.can_proceed],
                   cannot_proceed=[o.object_id for o in objects if not o.can_proceed])

    def entry(self, object_id: str) -> ReadinessObject | None:
        return next((o for o in self.objects if o.object_id == object_id), None)

    def findings_for(self, object_id: str) -> list[ReadinessFinding]:
        return [f for f in self.findings if f.object_id == object_id]


# ---------------------------------------------------------------- repair tickets (G6, G10 part 1)

class TicketStatus(str, Enum):
    OPEN = "open"                                          # every ticket a run creates
    FIX_SUBMITTED = "fix_submitted"                        # the human-fix loop (after M1)
    VERIFIED = "verified"
    VERIFIED_IMPACT_INCOMPLETE = "verified_impact_incomplete"
    STILL_NEEDS_INTERVENTION = "still_needs_intervention"


class LocationBasis(str, Enum):
    """Which line the ticket points at, best first (PostgreSQL's own line does not always map back)."""

    FAILING_STATEMENT = "failing_statement"
    FINDING = "finding"
    CREATE_LINE = "create_line"


class CauseLabel(str, Enum):
    CONFIRMED = "confirmed"
    SUSPECTED = "suspected"
    RELATED = "related"
    BLOCKED = "blocked"
    UNRESOLVED = "unresolved"


class TicketLocation(BaseModel):
    model_config = _STRICT

    source_file: str
    file_line: int = Field(ge=1)
    object_line: int = Field(ge=1)
    text: str                                      # the words on that line
    basis: LocationBasis


class RouteReason(BaseModel):
    model_config = _STRICT

    route: Route
    reason: str
    finding_lines: list[int] = Field(default_factory=list)   # file lines of the findings behind it

    _reason = field_validator("reason")(_not_blank)


class TicketEvidence(BaseModel):
    """Points into the outcome's repair run instead of copying it."""

    model_config = _STRICT

    attempts: int = Field(ge=0)                    # len(outcome.repair.attempts); 0 when none ran
    failing_tests: list[str] = Field(default_factory=list)   # the last attempt's failing test ids
    last_error: str | None = None


class Reproduce(BaseModel):
    """The calls that show the failure. No connection details or credentials."""

    model_config = _STRICT

    oracle_sql: list[str] = Field(default_factory=list)
    postgres_sql: list[str] = Field(default_factory=list)


class ImpactReference(BaseModel):
    """One reference on the failing line (references.py LineReference), with its target's state."""

    model_config = _STRICT

    line: int = Field(ge=1)                        # in the object's source
    file_line: int | None = Field(default=None, ge=1)
    target: str                                    # object_id or unresolved reference
    kind: str = Field(pattern=r"^(calls|reads|writes|references|fires|missing|system|external)$")
    text: str
    target_status: ObjectStatus | None = None      # the target's outcome in this run; None for unresolved
    target_signature: str | None = None

    _target = field_validator("target")(lambda value: _object_or_unresolved([value])[0])


class FiringLine(BaseModel):
    """A trigger link: a line in another object whose write fires this trigger."""

    model_config = _STRICT

    object_id: str                                 # the object that writes the trigger's table
    line: int = Field(ge=1)                        # in that object's source
    file_line: int | None = Field(default=None, ge=1)
    text: str                                      # that line, whitespace-normalised

    _object_id = field_validator("object_id")(_source_object)


class Dependent(BaseModel):
    model_config = _STRICT

    object_id: str
    distance: int = Field(ge=1)                    # links away (1 = direct)

    _object_id = field_validator("object_id")(_source_object)


class TicketImpact(BaseModel):
    model_config = _STRICT

    references: list[ImpactReference] = Field(default_factory=list)   # on the failing line, triggers included
    fired_by: list[FiringLine] = Field(default_factory=list)   # a trigger's ticket: the lines that fire it
    dependents: list[Dependent] = Field(default_factory=list)
    impact_complete: bool
    incomplete_reasons: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> TicketImpact:
        if self.impact_complete == bool(self.incomplete_reasons):
            raise ValueError("impact is complete exactly when there is no reason it is incomplete")
        ids = [d.object_id for d in self.dependents]
        if len(set(ids)) != len(ids):
            raise ValueError("a dependent is listed more than once")
        return self


class Cause(BaseModel):
    """One linked object and one label. Being linked never makes an object the cause."""

    model_config = _STRICT

    object_id: str
    label: CauseLabel

    _object_id = field_validator("object_id")(lambda value: _object_or_unresolved([value])[0])

    @model_validator(mode="after")
    def _consistent(self) -> Cause:
        unresolved = parse_object_id(self.object_id).kind == "unresolved"
        if unresolved != (self.label is CauseLabel.UNRESOLVED):
            raise ValueError("an unresolved reference, and only one, is labelled unresolved")
        return self


class Hint(BaseModel):
    """A fixed diagnostic rule's output. Never AI-written."""

    model_config = _STRICT

    rule: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    text: str

    _text = field_validator("text")(_not_blank)


class RepairTicket(BaseModel):
    model_config = _STRICT

    ticket_id: str                                 # "<run_id>/<object_id>": stable within a run
    object_id: str
    status: TicketStatus = TicketStatus.OPEN
    location: TicketLocation
    route_reason: RouteReason
    evidence: TicketEvidence
    blocks: list[str] = Field(default_factory=list)   # objects blocked_by this one in the run
    reproduce: Reproduce
    impact: TicketImpact
    causes: list[Cause] = Field(default_factory=list)
    hints: list[Hint] = Field(default_factory=list)

    _object_id = field_validator("object_id")(_source_object)

    @model_validator(mode="after")
    def _consistent(self) -> RepairTicket:
        if not self.ticket_id.endswith("/" + self.object_id):
            raise ValueError(f"ticket_id must be <run_id>/{self.object_id}")
        for object_id in self.blocks:
            _source_object(object_id)
        linked = [c.object_id for c in self.causes]
        if len(set(linked)) != len(linked):
            raise ValueError("each linked object takes one cause label")
        if self.object_id in linked:
            raise ValueError("the ticket's own object is not one of its causes")
        return self


#: A URL with a user (and perhaps a password) in it, a password assignment, or Oracle's
#: IDENTIFIED BY, anywhere in readiness or ticket text: connection details never belong there.
#: MigrationRun refuses a run that still holds one; the builders redact() first, so customer
#: text that looks like a credential is blanked instead of crashing the run (review of 25 Nov).
#: = and : as in a URL or a config line; := and => as PL/SQL writes an assignment and a named argument.
_ASSIGN = r"\s*(?::=|=>|=|:)\s*"
REDACTED = "<redacted>"
#: Any name containing "password" (password, DB_PASSWORD, v_password, password_hash), then an
#: assignment, then a value. Review of v5 (C1): only the bare word password took a bare value, so
#: DB_PASSWORD = secret passed. A bare value cannot be told apart from a variable reference
#: (v_password := secret123 and v_password := p_new look the same), so every value is treated as
#: a possible credential: the safe side. Only the value is redacted; the name and the operator
#: stay, so a reviewer still sees which variable was assigned (v_password := <redacted>).
#: A bare value's first character is not = : or >, so := and => are never read as a one-character
#: operator followed by a value.
#: Review of the output security test (27 Nov, C2): a declaration puts the type between the
#: name and the value (v_password VARCHAR2(40) := 'x', p_password IN VARCHAR2 DEFAULT 'x',
#: c_password CONSTANT varchar(20) := 'x'), and DEFAULT is an assignment too.
_DECLARED = (r"(?:\s+(?:(?:in\s+out|in|out)\s+)?(?:nocopy\s+)?(?:constant\s+)?[a-z_][\w.$#]*(?:%(?:row)?type)?"
             r"(?:\s*\(\s*\d+(?:\s*,\s*\d+)?(?:\s+(?:byte|char))?\s*\))?(?:\s+not\s+null)?)?")
_PASSWORD_NAME = r"\b\w*password\w*" + _DECLARED + r"(?:" + _ASSIGN + r"|\s+default\s+)"
_BARE_START = r"[^\s;,)'\"=:>]"
#: Review of v6: what may sit between the operator and the value (spaces, /* block */ and
#: -- line comments), so DB_PASSWORD := /* note */ 'secret' is not cut at the comment.
_GAP = r"(?>(?:\s|/\*[\s\S]*?(?:\*/|$)|--[^\n]*(?:\n|$))*)"   # atomic: never gives a comment back as a "value"
#: A whole value, every form Oracle writes: '...' with '' doubled inside, N'...', q'[...]' (and
#: the {} <> () and same-character delimiters), "...", a bind variable (:pw), or a bare token.
#: An unterminated quote runs to the end of the text, so nothing after it can leak.
_VALUE = (r"(?:[nN]?[qQ]'(?:\[[\s\S]*?\]'|\{[\s\S]*?\}'|<[\s\S]*?>'|\([\s\S]*?\)'"
          r"|(?P<qd>[^\s\[{<(])[\s\S]*?(?P=qd)'|[\s\S]*)"
          r"|[nN]?'(?:[^']|'')*(?:'|$)"
          r"|\"(?:[^\"]|\"\")*(?:\"|$)"
          r"|:\w+"
          r"|" + _BARE_START + r"[^\s;,)'\"]*)")
SECRET = re.compile(
    r"[a-z][a-z0-9+.-]*://[^\s/@]+@"                       # a URL with a user (and perhaps a password)
    r"|" + _PASSWORD_NAME + _GAP + r"(?!" + REDACTED + r")(?:['\"]|:\w|" + _BARE_START + r")"   # any *password* name given a value
    r"|\bidentified\s+by\s+" + _GAP + r"(?!" + REDACTED + r")\S",                 # Oracle: IDENTIFIED BY value
    re.IGNORECASE)

#: The whole credential, not just its start: what redact() replaces (for a *password* name, its
#: value only). Kept in step with SECRET: whatever SECRET finds, redact() removes
#: (test_redact_leaves_nothing_secret_can_see).
_CREDENTIAL = re.compile(
    r"[a-z][a-z0-9+.-]*://[^\s/@'\"]+@[^\s'\"]*"
    r"|(?P<name>" + _PASSWORD_NAME + _GAP + r")(?!" + REDACTED + r")" + _VALUE
    + r"|(?P<idby>\bidentified\s+by\s+" + _GAP + r")(?!" + REDACTED + r")" + _VALUE.replace("qd", "qd2"),
    re.IGNORECASE)


def redact(text: str | None) -> str | None:
    """``text`` with every credential-shaped part replaced by <redacted>; the rest stays."""
    if not text:
        return text
    return _CREDENTIAL.sub(lambda m: (m.group("name") or m.group("idby") or "") + REDACTED, text)
