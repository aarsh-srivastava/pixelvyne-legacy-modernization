"""Build the readiness report and repair tickets (contract 0.8) from the analysis.

First version, written for the contract 0.8 fixture; M1 steps C and D build on it. Nothing
here converts, deploys or runs anything: the report comes from the parser, the dependency
graph, references.py and features.py, and a ticket from an object's outcome plus the same
analysis.

* ``build_readiness``: one entry per object, every finding with its file line. Missing and
  external references stop the object and everything that depends on it (G5: a dependent's
  ``blocked_by`` names the root, not the objects in between).
* ``build_tickets``: one ticket per needs_human outcome. Hints come from the fixed rules in
  ``HINT_RULES`` only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from app.contracts import (
    SEVERITY_OF,
    Cause,
    CauseLabel,
    Dependent,
    FindingCode,
    FiringLine,
    Hint,
    ImpactReference,
    IRObject,
    LocationBasis,
    ObjectOutcome,
    ObjectStatus,
    ObjectType,
    ReadinessFinding,
    ReadinessObject,
    ReadinessReport,
    RepairTicket,
    Reproduce,
    Route,
    RouteReason,
    TicketEvidence,
    TicketImpact,
    TicketLocation,
    parse_object_id,
)
from app.migration.caught_errors import RoutineEffects
from app.migration.features import (
    OUTSIDE_SCHEMA_MAP,
    QUOTED_NAME,
    UNKNOWN_CONSTRUCT,
    Handling,
    package_symbols,
    column_types,
    detect_features,
    known_names,
    quoted_case_names,
    quoted_name_reason,
    schema_map_findings,
    semantic_risks,
)
from app.migration.package_checks import check_packages, unresolved_id
from app.migration.sequence_flow import generated_columns
from app.migration.table_reach import with_unseen_uses
from app.migration.table_support import outside_schema_map, tables_that_cannot_migrate, unclear_keys, unresolved_reference_kinds
from app.parsers.dependency_analyzer import DependencyGraph
from app.parsers.references import ObjectReferences
from app.parsers.unsupported_names import has_stand_in
from app.contracts.object_ids import normalize_identifier
from app.contracts.readiness import redact

#: Unresolved-reference kinds that stop an object, and their finding codes.
_STOPPING_KINDS = {"missing": FindingCode.UNRESOLVED_REFERENCE, "external": FindingCode.EXTERNAL_REFERENCE}


def _file_line(location, object_line: int | None) -> int | None:
    """The 1-based file line of an object's own line ``object_line``."""
    if location is None or object_line is None:
        return None
    return location.line + object_line - 1


#: A path or cycle of more names than this is shortened in a message; ``blocked_by`` and the findings are not.
LISTED = 20


def listed(names: list[str], separator: str) -> str:
    """The names joined; of a long list the first and last ones, and how many are left out. Each object of a
    long chain or cycle gets such a message, so naming all of them in each would be n * n names."""
    if len(names) <= LISTED:
        return separator.join(names)
    half = LISTED // 2
    return separator.join([*names[:half], f"... ({len(names) - 2 * half} more) ...", *names[-half:]])


def _finding(code: FindingCode, obj: IRObject, location, object_line: int | None, text: str | None,
             detail: str, blocks: list[str] | None = None) -> ReadinessFinding:
    line = _file_line(location, object_line)
    return ReadinessFinding(
        severity=SEVERITY_OF[code], code=code, object_id=obj.object_id,
        source_file=location.file if location else obj.source_file,
        line=line, text=redact(text) if line is not None else None, detail=redact(detail), blocks=blocks or [])


def _map_note(path: str) -> str:
    """Where the schema map in force puts an external reference's schema (decision 3, 16 Dec)."""
    from app.contracts.object_ids import normalize_identifier
    from app.schema.active import active_schema_map

    schema = normalize_identifier(path.split(".", 1)[0])
    target = active_schema_map().get(schema)
    if target is None:
        return f"schema {schema} is not in the project's schema map, so nothing says where it goes in PostgreSQL"
    return f"the schema map sends {schema} to {target}, but no uploaded file defines this object"


def _noted(why: str, written: str, detail: str, path: str) -> str:
    """The real problem with a reference whose unresolved id cannot say it (ParseResult.reference_notes)."""
    if why == "quoted_schema":       # F1, 17 Dec
        schema = written.split(".", 1)[0]
        return (f"refers to {written}, in Oracle schema {schema}: a quoted, case-sensitive name, which Oracle keeps "
                f"apart from {schema.strip(chr(34)).upper()}. PixelVyne cannot tell the two apart, so it never maps "
                "one to the other")
    if why == "schema_or_package":
        head = written.split(".", 1)[0]
        return (f"refers to {written}: {head} is both an uploaded schema and a package here, and which one Oracle "
                "takes is not verified, so PixelVyne does not guess")
    if why == "other_spelling":
        return (f"refers to {written}, but the upload declares {detail}: to Oracle a quoted, case-sensitive name and "
                "an unquoted one are different objects, so PixelVyne does not link them")
    return (f"refers to {path}, which the upload defines as a synonym for {written}: synonyms are not supported, "
            "so PixelVyne does not follow it to its target")


def feature_reports(objects: list[IRObject]) -> dict[str, object]:
    """features.py's report for each routine, view and trigger, as the converter makes it."""
    packages = package_symbols(objects)
    names = known_names(objects)
    columns = column_types(objects)
    unsupported, generated = quoted_case_names(objects), generated_columns(objects)
    effects = RoutineEffects(objects)
    return {o.object_id: detect_features(o.source_code, package=o.package, packages=packages, names=names,
                                         columns=columns, references=[o.object_id, *o.depends_on],
                                         unsupported=unsupported, effects=effects, generated=generated)
            for o in objects if o.type not in (ObjectType.TABLE, ObjectType.SEQUENCE, ObjectType.PACKAGE)}


def incomplete_package(name: str, broken_by: Iterable[str]) -> str:
    """Why no routine of a package can pass, naming the routines that break it."""
    which = ", ".join(i.split(":", 1)[0] + " " + i.split(".", 1)[1] for i in broken_by) or "its own declarations"
    return (f"package {name} is incomplete: Oracle compiles a package body as one unit, and {which} cannot be shown to "
            "compile, so no routine of the package can pass")


#: The finding's name for a table that cannot be migrated for a reason of its own or of a table it references.
UNSUPPORTED_TABLE = "UNSUPPORTED_TABLE"


def _stopped_with(graph: DependencyGraph, root: str, tables: frozenset[str]) -> list[str]:
    """What ``root`` stops: everything that relies on it, except a table or view (``tables``) reached only
    because its trigger is stopped. The trigger and the code that fires it are stopped; the table is created
    and checked without it (review of PR 58, findings 1 and 5). Return ``sorted(graph.downstream(root))`` to
    stop the table too."""
    reached = set(graph.downstream(root)) - {root}
    waiting, stopped = reached & tables, reached - tables
    users: dict[str, list[str]] = {}                   # each link is looked at once, however long the chain
    for link in graph.links if waiting else ():
        if link.source in waiting:
            users.setdefault(link.target, []).append(link.source)
    queue = [root, *stopped]
    while queue:
        by_use = waiting.intersection(users.get(queue.pop(), ()))
        stopped |= by_use
        waiting -= by_use
        queue.extend(by_use)
    return sorted(stopped)


def _root_causes(stops: Mapping[str, list[str]], unmapped_refs: Mapping[str, list[str]],
                 downstream: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """{object id: the root objects that stop it}, for each object another object stops.

    ``stops``: tables and routines with an unresolved reference of their own; each is a root for what uses
    it. ``unmapped_refs``: tables whose foreign keys lead to an uploaded table of an unmapped schema; that
    table is the root, for them and for what uses them. A root is never itself stopped by another object
    (the run's contract refuses it), so one that is gives way to its own roots; in a cycle, where each stops
    the other, neither gives way.
    """
    causes: dict[str, set[str]] = {}
    for root in stops:
        for object_id in downstream[root]:
            causes.setdefault(object_id, set()).add(root)
    for table, refs in unmapped_refs.items():
        for object_id in [table, *downstream[table]]:
            causes.setdefault(object_id, set()).update(refs)
    possible = {*stops, *(ref for refs in unmapped_refs.values() for ref in refs)}
    above = {r: {c for c in causes.get(r, ()) if c != r and r not in causes.get(c, ())} for r in possible}

    def roots(found: set[str]) -> set[str]:
        seen, result, queue = set(), set(), list(found)
        while queue:
            cause = queue.pop()
            if cause in seen:
                continue
            seen.add(cause)
            if above[cause]:
                queue.extend(above[cause])
            else:
                result.add(cause)
        return result

    final = {o: roots(above[o] if o in possible else found) - {o} for o, found in causes.items()}
    return {o: sorted(found) for o, found in final.items() if found}


#: Starts the finding of a statement in the upload that became no object.
STATEMENT_NOT_READ = "STATEMENT_NOT_READ"


def _unread_findings(unread: Iterable, objects: list[IRObject]) -> list[ReadinessFinding]:
    """A warning for each statement the parser did not read, on the object it names; else on the first object
    of its file, else on the first of all, because a finding must stand on one. It stops nothing: the object is
    migrated as its own CREATE says, without what this statement adds."""
    order = {kind: i for i, kind in enumerate((ObjectType.TABLE, ObjectType.VIEW))}
    ranked = sorted((o for o in objects if not o.package), key=lambda o: (order.get(o.type, 2), o.object_id))
    named: dict[tuple[str, str], IRObject] = {}
    in_file: dict[str | None, IRObject] = {}
    for obj in ranked:
        named.setdefault((parse_object_id(obj.object_id).schema, obj.name), obj)
        in_file.setdefault(obj.source_file, obj)
    from app.schema.schema_map import upload_schema

    findings = []
    for u in unread:
        try:
            path = [normalize_identifier(n) for n in u.names]
        except ValueError:
            path = []
        own = named.get((path[-2] if len(path) > 1 else upload_schema(), path[-1])) if path else None
        lines = ", ".join(map(str, u.lines[:20])) + (f" and {len(u.lines) - 20} more" if len(u.lines) > 20 else "")
        many = f" ({len(u.lines)} statements, on lines {lines})" if len(u.lines) > 1 else ""
        if u.dash:
            said = ("this command ends in a dash, so SQL*Plus takes the next line as part of it and never runs that "
                    "line; PixelVyne reads the line as a statement of its own")
        elif u.skipped:
            said = ("this command ends in a dash, so PixelVyne takes the text after it as part of the command, as "
                    "SQL*Plus does, and does not read it")
        elif u.partly:
            said = "PixelVyne read this statement only in part, so its result cannot be relied on"
        else:
            said = "PixelVyne does not read this statement, so nothing it does is migrated or checked"
        if own is None and not (u.dash or u.skipped):
            said += ". It names no object of this upload that PixelVyne knows; it is listed here because a finding needs one"
        findings.append(ReadinessFinding(
            severity=SEVERITY_OF[FindingCode.ANALYSIS_INCOMPLETE], code=FindingCode.ANALYSIS_INCOMPLETE,
            object_id=(own or in_file.get(u.file) or ranked[0]).object_id, source_file=u.file, line=u.lines[0],
            text=redact(u.text), detail=redact(f"{STATEMENT_NOT_READ}: {u.what}{many}: {said}")))
    return findings


def build_readiness(
    objects: Iterable[IRObject],
    routes: Mapping[str, Route],
    graph: DependencyGraph,
    references: Mapping[str, ObjectReferences],
    locations: Mapping[str, object] | None = None,
    *,
    reference_notes: Mapping[str, Mapping[str, tuple[str, str, str]]] | None = None,
    joined_words: frozenset[str] | None = None,
    unread: Iterable = (),
    reenabled_triggers: Iterable[str] = (),
    changes=None,
) -> ReadinessReport:
    """G9: the report, from the analysis alone. ``routes`` is run_result.routes_for(objects);
    ``references`` is references_by_line(...); ``locations`` is ParseResult.locations."""
    objects, locations = list(objects), locations or {}
    by_id = {o.object_id: o for o in objects}
    findings: list[ReadinessFinding] = []

    # Missing and external references: each stops its object and everything downstream.
    stops: dict[str, list[str]] = {}       # object_id -> its own stopping references
    kinds = unresolved_reference_kinds(objects, graph)
    for (object_id, reference), kind in kinds.items():
        # system objects never block; "My Table": a QUOTED_NAME finding on each object it reaches
        if kind in _STOPPING_KINDS and not has_stand_in(reference):
            stops.setdefault(object_id, []).append(reference)
    # A table whose foreign key leads to an uploaded table of an unmapped schema is stopped the same way, with
    # all that uses it: that schema has no place in PostgreSQL until someone decides (FK-7, 28 Dec audit).
    unmapped = outside_schema_map(by_id)
    unmapped_refs = {o.object_id: refs for o in objects if o.type is ObjectType.TABLE and o.object_id not in unmapped
                     and (refs := sorted(unmapped.intersection(o.depends_on)))}
    # Oracle compiles a package body as one unit: what breaks one routine stops the whole package.
    checks = check_packages(objects, graph, stops, changes)
    for problem in checks.problems:
        obj = by_id[problem.object_id]
        package = obj.package or obj.name
        reference = unresolved_id(problem, package, parse_object_id(obj.object_id).schema)
        owners = {obj.object_id, *(p for p, ids in checks.members.items() if obj.object_id in ids)}
        for owner in sorted(owners):
            if reference not in stops.setdefault(owner, []):
                stops[owner].append(reference)
    # And a table with a foreign key that does not tell which table it means: every one it may be is named.
    unclear = unclear_keys(o for o in objects if o.type is ObjectType.TABLE)
    said = {table: {ref for refs in reasons.values() for ref in refs} for table, reasons in unclear.items()}
    for table, refs in said.items():
        if refs:
            stops[table] = sorted({*stops.get(table, ()), *refs})
    roots = {*stops, *unmapped_refs}
    tables = frozenset(o.object_id for o in objects if o.type in (ObjectType.TABLE, ObjectType.VIEW))
    reach = with_unseen_uses(objects, graph, joined_words) if roots else graph
    downstream = {root: sorted(checks.reach(lambda i: _stopped_with(reach, i, tables), root)) for root in roots}
    stopped_by = _root_causes(stops, unmapped_refs, downstream)

    def blocks(root: str) -> list[str]:
        return [root, *(o for o in downstream[root] if o in stopped_by or o in stops)]

    for root, refs in stops.items():
        obj, location = by_id[root], locations.get(root)
        for ref in sorted(refs):
            if (root, ref) not in kinds and ref not in said.get(root, ()):
                continue                       # a problem of a package, reported below
            hit = next((r for r in references[root].references if r.target == ref), None) if root in references else None
            path = ref.split(":", 1)[1]
            if ref in said.get(root, ()):
                continue                     # which table the key means is the problem: said below, for every such key
            note = (reference_notes or {}).get(root, {}).get(ref)
            if note is not None:             # what the id cannot say: never "in no uploaded file" for these
                findings.append(_finding(
                    FindingCode.EXTERNAL_REFERENCE, obj, location, hit.line if hit else None,
                    hit.text if hit else None, "requires a decision: " + _noted(*note, path), blocks(root)))
                continue
            kind = kinds[root, ref]
            detail = (f"refers to {path}, which is in no uploaded file" if kind == "missing"
                      else f"requires a decision: refers to {path}, in another schema ({_map_note(path)})")
            findings.append(_finding(_STOPPING_KINDS[kind], obj, location, hit.line if hit else None,
                                     hit.text if hit else None, detail, blocks(root)))
    for table, refs in unmapped_refs.items():
        for ref in refs:
            hit = next((r for r in references[table].references if r.target == ref), None) if table in references else None
            detail = (f"requires a decision: refers to {ref.split(':', 1)[1]}, in Oracle schema "
                      f"{parse_object_id(ref).schema}, which is not in the project's schema map, so nothing says "
                      "where it goes in PostgreSQL")
            findings.append(_finding(FindingCode.EXTERNAL_REFERENCE, by_id[table], locations.get(table),
                                     hit.line if hit else None, hit.text if hit else None, detail, blocks(table)))

    for table, reasons in unclear.items():
        for why, refs in reasons.items():
            if not refs:
                continue                     # no id can hold the name: the table's own finding below says it
            named = {*refs, *(f"table:{ref.split(':', 1)[1]}" for ref in refs)}
            hit = next((r for r in references[table].references if r.target in named), None) if table in references else None
            findings.append(_finding(FindingCode.EXTERNAL_REFERENCE, by_id[table], locations.get(table),
                                     hit.line if hit else None, hit.text if hit else None,
                                     f"requires a decision: {why}", blocks(table)))

    for problem in checks.problems:
        obj = by_id[problem.object_id]
        owners = {problem.object_id, *(p for p, ids in checks.members.items() if problem.object_id in ids)}
        findings.append(_finding(FindingCode.UNRESOLVED_REFERENCE, obj, locations.get(problem.object_id), problem.line,
                                 problem.text, problem.detail,
                                 sorted({i for owner in owners for i in blocks(owner)})))
    for package_id, broken_by in sorted(checks.broken.items()):
        findings.append(_finding(
            FindingCode.ANALYSIS_INCOMPLETE, by_id[package_id], locations.get(package_id), None, None,
            incomplete_package(by_id[package_id].name, [i for i in broken_by if i != package_id])))

    # Tables and sequences of a schema the map leaves out: nothing says where they go (decision 3);
    # and those declared with a quoted, case-sensitive name, which nothing downstream can check safely.
    quoted, unusable = quoted_case_names(objects), tables_that_cannot_migrate(objects)
    for obj in objects:
        if obj.type in (ObjectType.TABLE, ObjectType.SEQUENCE):
            for detail in schema_map_findings([obj.object_id]):
                findings.append(_finding(FindingCode.REVIEW_FEATURE, obj, locations.get(obj.object_id), None, None,
                                         f"{OUTSIDE_SCHEMA_MAP}: {detail}"))
            if obj.object_id in quoted:
                findings.append(_finding(FindingCode.REVIEW_FEATURE, obj, locations.get(obj.object_id), None, None,
                                         f"{QUOTED_NAME}: "
                                         + quoted_name_reason(obj.object_id, quoted[obj.object_id], own=True)))
            elif obj.object_id in unusable and obj.object_id not in stops and obj.object_id not in stopped_by:
                findings.append(_finding(FindingCode.REVIEW_FEATURE, obj, locations.get(obj.object_id), None, None,
                                         f"{UNSUPPORTED_TABLE}: {unusable[obj.object_id]}"))
            for reached in obj.depends_on:
                if reached in quoted.named_by and obj.object_id not in quoted and obj.object_id not in unusable:
                    findings.append(_finding(
                        FindingCode.REVIEW_FEATURE, obj, locations.get(obj.object_id), None, None, f"{QUOTED_NAME}: "
                        + quoted_name_reason(reached, quoted[reached], own=False, named_by=quoted.named_by[reached])))

    # Constructs, from the same feature report the converter routes by.
    for object_id, report in feature_reports(objects).items():
        obj, location = by_id[object_id], locations.get(object_id)
        for f in report.findings:
            if f.handling is Handling.RULE:
                continue
            code = (FindingCode.UNKNOWN_CONSTRUCT if f.feature == UNKNOWN_CONSTRUCT
                    else FindingCode.UNSUPPORTED_CONSTRUCT if f.handling is Handling.LLM
                    else FindingCode.REVIEW_FEATURE)
            findings.append(_finding(code, obj, location, f.line, f.text, f"{f.feature}: {f.detail}"))
        for risk in semantic_risks(obj.source_code):
            findings.append(_finding(FindingCode.SEMANTIC_RISK, obj, location, risk.line, risk.source_line,
                                     risk.warning(object_id)))

    # What the impact analysis cannot see (dynamic SQL), and dependency cycles.
    for object_id, refs in references.items():
        for reason in refs.incomplete_reasons:
            if not reason.startswith("refers to "):
                findings.append(_finding(FindingCode.ANALYSIS_INCOMPLETE, by_id[object_id], locations.get(object_id),
                                         None, None, reason))
    # OC-35: an ENABLE after a DISABLE counts, but nothing here shows that the script got that far.
    for object_id in sorted(reenabled_triggers):
        findings.append(_finding(
            FindingCode.ANALYSIS_INCOMPLETE, by_id[object_id], locations.get(object_id), None, None,
            "this script disables and re-enables the trigger. It is created enabled, assuming the script ran "
            "without errors"))
    findings += _unread_findings(unread, objects) if objects else []
    # Decision D2 (17 Dec): an upload with no object in the upload schema (ORACLE_USER) is not
    # reinterpreted: every schema keeps its name and its own entry in the map. Say so once.
    from app.schema.schema_map import upload_schema

    upload = upload_schema()
    schemas = sorted({parse_object_id(o.object_id).schema for o in objects})
    if objects and upload not in schemas:
        first = min(objects, key=lambda o: o.object_id)
        findings.append(_finding(
            FindingCode.ANALYSIS_INCOMPLETE, first, locations.get(first.object_id), None, None,
            f"no uploaded object is in the upload schema {upload.upper()} (from ORACLE_USER); every object is in "
            f"{', '.join(s.upper() for s in schemas)}. PixelVyne does not treat another schema as the upload "
            "schema: check ORACLE_USER, or map those schemas in the project's schema map"))

    for cycle in graph.cycles:                 # each member has its own finding, so a long cycle names them all
        detail = "in a dependency cycle: " + listed([*cycle, cycle[0]], " -> ")
        for object_id in cycle:
            findings.append(_finding(FindingCode.DEPENDENCY_CYCLE, by_id[object_id], locations.get(object_id),
                                     None, None, detail))

    entries = []
    for obj in objects:
        blocked_by = sorted(stops.get(obj.object_id, [])) + stopped_by.get(obj.object_id, [])
        location = locations.get(obj.object_id)
        entries.append(ReadinessObject(
            object_id=obj.object_id, type=obj.type, route=routes[obj.object_id],
            source_file=obj.source_file, line=location.line if location else None,
            can_proceed=not blocked_by, blocked_by=blocked_by))
    return ReadinessReport.of(entries, findings)


# ---------------------------------------------------------------- tickets

def _tests_ran(outcome: ObjectOutcome) -> bool:
    """A test run is recorded: the last validation, or an attempt that was tested."""
    repair = outcome.repair
    return repair is not None and (repair.last_validation is not None
                                   or any(a.status is not None for a in repair.attempts))


#: Fixed diagnostic rules: (rule, applies, text). Never AI-written.
HINT_RULES = [
    ("GEMINI_OFF",
     lambda outcome, findings, gemini: outcome.route is Route.GEMINI and not gemini,
     "This object takes the Gemini route and Gemini was off for this run: run it again with Gemini on "
     "(within the request budget), or convert it by hand."),
    ("CONNECT_BY",
     lambda outcome, findings, gemini: any(f.detail.startswith("CONNECT_BY") for f in findings),
     "Hierarchical query (CONNECT BY): PostgreSQL needs a WITH RECURSIVE query; LEVEL becomes a depth "
     "column and SYS_CONNECT_BY_PATH a concatenated path column."),
    ("NO_TEST_RAN",
     lambda outcome, findings, gemini: not _tests_ran(outcome),
     "No test ran on this object, so nothing shows how PostgreSQL behaves: the golden tests in reproduce "
     "are the first thing to run after a fix."),
]


def _literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def reproduce_calls(obj: IRObject, tests) -> Reproduce:
    """The calls a test makes, as Oracle SQL and PostgreSQL SQL (no connection details)."""
    oracle, postgres = [], []
    for test in tests:
        if obj.type == ObjectType.VIEW:
            order = f" ORDER BY {', '.join(test.order_by)}" if test.order_by else ""
            oracle.append(f"SELECT * FROM {obj.name}{order}")
            postgres.append(f"SELECT * FROM {obj.name}{order}")
        elif obj.type in (ObjectType.FUNCTION, ObjectType.PROCEDURE):
            # A package becomes a PostgreSQL schema, so payroll_pkg.net_pay has one name on both sides.
            name = f"{obj.package}.{obj.name}" if obj.package else obj.name
            args = ", ".join(f"{k} => {_literal(v)}" for k, v in test.inputs.items())
            if obj.type == ObjectType.FUNCTION:
                oracle.append(f"SELECT {name}({args}) FROM dual")
                postgres.append(f"SELECT {name}({args})")
            else:
                oracle.append(f"BEGIN {name}({args}); END;")
                postgres.append(f"CALL {name}({args})")
        elif obj.type == ObjectType.TRIGGER and test.action:
            oracle.append(test.action)
            postgres.append(test.action)
    # Built from the test's inputs only (never its fixture rows); credentials are blanked.
    return Reproduce(oracle_sql=[redact(q) for q in oracle], postgres_sql=[redact(q) for q in postgres])


def _firing_lines(trigger_id: str, references, by_id) -> list[FiringLine]:
    """The lines in other objects whose writes fire this trigger (references.py's fires links)."""
    lines = []
    for owner, refs in sorted(references.items()):
        for ref in refs.references:
            if ref.kind == "fires" and ref.target == trigger_id and owner != trigger_id:
                source = by_id[owner].source_code.splitlines()
                text = " ".join(source[ref.line - 1].split()) if ref.line <= len(source) else ref.text
                lines.append(FiringLine(object_id=owner, line=ref.line, file_line=ref.file_line, text=redact(text)))
    # A write inside a package member is found on the member and again on the whole package body.
    # The member's entry is the precise one (its own line and file line); the package's is dropped
    # (review of 25 Nov). A write in the package's own initialisation section has no member, so it stays.
    # Matched by count, not just by text: the package body lists every write in it, its members'
    # first and its initialisation section's last, so for each statement it drops as many copies as
    # its members hold and keeps the rest (an identical write in the initialisation section stays).
    from collections import Counter
    member_writes = Counter((f.text, by_id[f.object_id].package) for f in lines
                            if by_id[f.object_id].type != ObjectType.PACKAGE and by_id[f.object_id].package)
    kept = []
    for f in sorted(lines, key=lambda f: (f.object_id, f.line)):
        key = (f.text, by_id[f.object_id].name)
        if by_id[f.object_id].type == ObjectType.PACKAGE and member_writes[key] > 0:
            member_writes[key] -= 1
            continue
        kept.append(f)
    order = {id(f): i for i, f in enumerate(lines)}
    return sorted(kept, key=lambda f: order[id(f)])


def _signature(obj: IRObject | None) -> str | None:
    if obj is None or obj.type not in (ObjectType.FUNCTION, ObjectType.PROCEDURE):
        return None
    params = ", ".join(f"{p.name} {p.mode.value} {p.oracle_type}" for p in obj.params)
    returns = f" RETURN {obj.return_type}" if obj.return_type else ""
    return f"{obj.name}({params}){returns}"


def build_tickets(
    *,
    run_id: str,
    outcomes: list[ObjectOutcome],
    objects: Iterable[IRObject],
    readiness: ReadinessReport,
    graph: DependencyGraph,
    references: Mapping[str, ObjectReferences],
    tests_for,
    gemini: bool,
) -> list[RepairTicket]:
    """One open ticket per needs_human outcome. ``tests_for(object_id)`` gives its golden tests."""
    by_id = {o.object_id: o for o in objects}
    statuses = {o.object_id: o.status for o in outcomes}
    tables = frozenset(i for i, o in by_id.items() if o.type in (ObjectType.TABLE, ObjectType.VIEW))
    blocked_by = {o.object_id: o.blocked_by for o in outcomes}
    tickets = []
    for outcome in outcomes:
        if outcome.status is not ObjectStatus.NEEDS_HUMAN:
            continue
        obj, entry = by_id[outcome.object_id], readiness.entry(outcome.object_id)
        # A statement elsewhere that PixelVyne did not read is no line of this object.
        findings = [f for f in readiness.findings_for(outcome.object_id) if not f.detail.startswith(STATEMENT_NOT_READ)]
        refs = references.get(outcome.object_id)

        # Where: the failing statement is not mapped back yet (M1), so the first finding with a
        # line, else the CREATE line; the basis says which.
        lined = next((f for f in findings if f.line is not None), None)
        if lined is not None:
            file_line, basis, text = lined.line, LocationBasis.FINDING, lined.text
        else:
            file_line, basis = entry.line, LocationBasis.CREATE_LINE
            text = " ".join(obj.source_code.splitlines()[0].split())
        object_line = file_line - entry.line + 1

        attempts = outcome.repair.attempts if outcome.repair else []
        last = attempts[-1] if attempts else None
        last_error = (last.compile_error or last.feedback_summary) if last else None
        tests = tests_for(outcome.object_id)
        relying = {*_stopped_with(graph, outcome.object_id, tables),              # and what the run stopped by other paths
                   *(i for i, roots in blocked_by.items() if outcome.object_id in roots)}
        failing = set(last.failing_tests) if last else set()

        on_line = refs.on_line(object_line) if refs else ()
        upstream = sorted({link.target for link in graph.links if link.source == outcome.object_id}
                          | {d for d in obj.depends_on if d.startswith("unresolved:")})
        # Linked objects: what it uses (unresolved, suspected when that failed too, else related)
        # and what its failure blocks (blocked). Nothing is confirmed without evidence.
        blocks = sorted(o.object_id for o in outcomes if outcome.object_id in o.blocked_by)
        causes = []
        for linked in upstream:
            if parse_object_id(linked).kind == "unresolved":
                label = CauseLabel.UNRESOLVED
            elif statuses.get(linked) in (ObjectStatus.NEEDS_HUMAN, ObjectStatus.ERROR):
                label = CauseLabel.SUSPECTED
            else:
                label = CauseLabel.RELATED
            causes.append(Cause(object_id=linked, label=label))
        causes += [Cause(object_id=b, label=CauseLabel.BLOCKED) for b in blocks if b not in upstream]

        tickets.append(RepairTicket(
            ticket_id=f"{run_id}/{outcome.object_id}", object_id=outcome.object_id,
            location=TicketLocation(source_file=entry.source_file, file_line=file_line, object_line=object_line,
                                    text=redact(text), basis=basis),
            route_reason=RouteReason(route=outcome.route, reason=redact(outcome.reason),
                                     finding_lines=sorted({f.line for f in findings if f.line is not None})),
            evidence=TicketEvidence(attempts=len(attempts), failing_tests=list(last.failing_tests) if last else [],
                                    last_error=redact(last_error)),
            blocks=blocks,
            reproduce=reproduce_calls(obj, [t for t in tests if not failing or t.test_id in failing]),
            impact=TicketImpact(
                references=[ImpactReference(
                    line=r.line, file_line=r.file_line, target=r.target, kind=r.kind, text=redact(r.text),
                    target_status=statuses.get(r.target), target_signature=_signature(by_id.get(r.target)))
                    for r in on_line],
                fired_by=_firing_lines(outcome.object_id, references, by_id),
                dependents=[Dependent(object_id=d, distance=n)
                            for d, n in sorted(graph.downstream(outcome.object_id).items()) if d in relying],
                impact_complete=refs.impact_complete if refs else True,
                incomplete_reasons=[redact(r) for r in refs.incomplete_reasons] if refs else []),
            causes=causes,
            hints=[Hint(rule=rule, text=text) for rule, applies, text in HINT_RULES
                   if applies(outcome, findings, gemini)],
        ))
    return tickets
