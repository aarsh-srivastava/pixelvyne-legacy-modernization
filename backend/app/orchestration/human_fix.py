"""The human-fix loop (G10 part 2): an expert's fix for a ticket, checked like the engine's own.

``verify_fix(run, ticket_id, fixed_code, ...)``:

1. **Same input.** The sources must be the run's own (same names and sha256): a fix is
   verified against the code the ticket was written for, never a later upload.
   The ticket's object must still be found when those sources are read again (FixRefused if not).
2. **Same checks.** The fix is deployed through the same restricted deployer (it must
   create exactly the object the ticket is about, nothing else) and judged by the same
   tests, once: a human's code gets no automatic repair.
3. **Connected objects re-tested.** Everything that depends on the object, as G5 reaches it
   (uses links backwards, and the writers that fire a trigger), in the run's plan order:
   * an object that passed in the run is tested again against the fixed object; so is one whose
     pass the run withdrew only because this object failed after it (a dependency cycle);
   * an object the failure blocked is now converted, deployed and tested by the engine's
     own converter, as the run would have done;
   * anything else (its own needs_human, error or readiness stop) is listed, not touched.
4. **The verdict** is a ticket status (contract TicketStatus):
   * ``verified``: the fix passed and every connected object re-tested passed;
   * ``verified_impact_incomplete``: the fix passed, but the ticket says its impact
     analysis is incomplete (dynamic SQL and the like), or a connected object could not be
     re-tested (for example it is also blocked by another failure): someone must check what
     the analysis cannot see;
   * ``still_needs_intervention``: the fix was refused, did not compile, failed a test, or
     broke a connected object.

The run itself is never changed (its tickets stay ``open``: contract 0.8). The verification
is its own record; storing it and showing it (who fixed it, when) is the API's and the
screens' (Aarsh), and needs logins for "who".
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.contracts import (
    ConversionResult,
    ConversionTool,
    IRObject,
    MigrationOptions,
    MigrationRun,
    ObjectStatus,
    RepairRun,
    SourceFile,
    TargetEnvironment,
    parse_object_id,
    status_for_repair,
)
from app.contracts.readiness import RepairTicket, TicketStatus, redact
from app.orchestration.repair_loop import RepairDeps

#: Statuses of a connected object that mean it was deployed and worked in the run.
_WORKED = (ObjectStatus.PASSED, ObjectStatus.PASSED_NEEDS_REVIEW)


class FixRefused(ValueError):
    """The fix cannot be checked at all (wrong run, wrong ticket, other sources)."""


@dataclass
class Retest:
    object_id: str
    before: str                 # its status in the run
    after: str | None           # its status now; None when it was not re-tested
    how: str                    # "tested again", "converted and tested", or why it was left alone


@dataclass
class FixVerification:
    ticket: RepairTicket        # the run's ticket with its new status
    status: TicketStatus
    reason: str
    fix: RepairRun | None
    retested: list[Retest] = field(default_factory=list)
    submitted_by: str | None = None
    verified_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class HumanFix:
    """A converter that returns the human's code, deployed through the run's own deployer."""

    def __init__(self, base, obj: IRObject, code: str):
        self.base, self.obj, self.code = base, obj, code
        self.calls = 0
        from app.migration.features import invoker_rights, package_symbols

        # An invoker-rights routine is tested with the owner as the caller only: it keeps its sign-off
        self.invoker = invoker_rights(obj, package_symbols(getattr(base, "objects", {}).values()))

    def convert(self, obj, feedback=None, *, context=None, run_id=None) -> ConversionResult:
        self.calls += 1
        if obj.object_id != self.obj.object_id:
            raise FixRefused(f"the fix is for {self.obj.object_id}, not {obj.object_id}")
        target, why = self.base.target_for(obj)
        if target is None:
            return ConversionResult(object_id=obj.object_id, version=self.calls, tool=ConversionTool.MANUAL,
                                    target_code=self.code, compiled_ok=False, compile_error=why,
                                    failure_code="no_target", needs_review=True)
        result = self.base.deployer.deploy(self.code, target)
        return ConversionResult(object_id=obj.object_id, version=self.calls, tool=ConversionTool.MANUAL,
                                target_code=self.code, compiled_ok=result.ok, compile_error=result.error,
                                failure_code=None if result.ok else ("refused" if result.refused else "compile_error"),
                                needs_review=self.invoker)


def verify_fix(run: MigrationRun, ticket_id: str, fixed_code: str, *, sources: list[SourceFile],
               env: TargetEnvironment, engine, options: MigrationOptions | None = None,
               submitted_by: str | None = None,
               fixed_object_cases: Callable[[str], list] | None = None) -> FixVerification:
    """Check ``fixed_code`` for the ticket's object, re-test what depends on it, give a verdict.

    ``engine``: the PipelineEngine the run came from (its dialect, stages and tests). Gemini
    is never used here. Raises FixRefused when the fix cannot be checked at all."""
    from app.orchestration.pipeline import (
        analyse, failure_paths, plan_order, sign_offs, status_before_withdrawal, with_sign_off)

    options = options or run.options.model_copy(update={"gemini": False, "gemini_request_budget": 0})
    ticket = next((t for t in run.tickets if t.ticket_id == ticket_id), None)
    if ticket is None:
        raise FixRefused(f"run {run.run_id} has no ticket {ticket_id}")
    if not fixed_code.strip():
        raise FixRefused("the fix is empty")
    given = sorted((s.name, s.sha256) for s in sources)
    if given != sorted((s.name, s.sha256) for s in run.sources):
        raise FixRefused("the sources are not the run's own (names or sha256 differ): verify against the "
                         "upload the ticket was written for")

    analysis = analyse(sources, engine.dialect)
    objects = analysis.objects
    by_id = {o.object_id: o for o in objects}
    before = {o.object_id: o for o in run.objects}
    obj = by_id.get(ticket.object_id)
    if obj is None:   # same files, but reading them again does not find the object (e.g. parser changed)
        raise FixRefused(f"the ticket's object {ticket.object_id} is not found when the run's sources are read "
                         "again, so the fix cannot be checked against it; start a new run")
    unsafe = _quoted_reach(objects)
    if obj.object_id in unsafe:   # the harness cannot see "Emp" (it folds names): a check would prove nothing
        raise FixRefused(f"{obj.object_id} {unsafe[obj.object_id]}: a quoted, case-sensitive name, which PixelVyne "
                         "cannot test safely yet, so a fix for it cannot be verified")
    tests = {o.object_id: engine.tests_for(o.object_id, options.with_edge_cases) for o in objects}
    if fixed_object_cases is not None:   # the fix itself is judged by more than the run used (Option C);
        tests[obj.object_id] = fixed_object_cases(obj.object_id)   # objects re-tested keep the run's tests
    needs_sign_off = sign_offs(analysis)
    reach = analysis.reach                             # as the run blocks: also what fires a trigger indirectly
    connected = failure_paths(reach, obj.object_id)
    plan = [o for o in plan_order(objects, reach, lambda i: tests[i]) if o.object_id in connected]
    # Passes the run withdrew because something in the same cycle failed later: these objects failed nothing.
    withdrawn = {o.object_id: status for o in run.objects if (status := status_before_withdrawal(o)) is not None}
    causes = {o.object_id: failure_paths(reach, o.object_id) for o in run.objects
              if o.status in (ObjectStatus.NEEDS_HUMAN, ObjectStatus.ERROR)
              and o.object_id not in withdrawn and o.object_id != obj.object_id}
    unsound = sorted(i for i, paths in causes.items() if obj.object_id in paths)

    retested: list[Retest] = []
    with engine.stages(env, objects, options, None) as stages:
        if not hasattr(stages.converter, "target_for") or not hasattr(stages.converter, "deployer"):
            raise FixRefused("this engine's converter cannot deploy a human fix (no target_for / deployer)")
        fix = engine.repair_loop(RepairDeps(converter=HumanFix(stages.converter, obj, fixed_code),
                                            validate=stages.validate, max_attempts=1), obj, tests[obj.object_id])
        fix = with_sign_off(fix, needs_sign_off.get(obj.object_id))
        fixed = status_for_repair(fix)
        if fixed in _WORKED:
            broken: set[str] = set()          # connected objects that fail now: what they block stays blocked
            for other in plan:
                was = before.get(other.object_id)
                was_status = was.status if was else None
                upstream_broken = sorted(broken & set(connected_paths(connected, other.object_id)))
                if upstream_broken:
                    retested.append(Retest(other.object_id, _value(was_status), None,
                                           f"not re-tested: depends on {', '.join(upstream_broken)}, which fails now"))
                    continue
                if other.object_id in unsafe:     # a test of it would run against the folded name (21 Dec)
                    retested.append(Retest(other.object_id, _value(was_status), None,
                                           f"not re-tested: it {unsafe[other.object_id]}, a quoted, case-sensitive "
                                           "name PixelVyne cannot test safely"))
                    continue
                if other.object_id in withdrawn and (
                        remaining := sorted(i for i, paths in causes.items() if other.object_id in paths)):
                    retested.append(Retest(other.object_id, was_status.value, None,
                                           f"not re-tested: it passed before {', '.join(remaining)} failed, which this "
                                           "fix does not change"))
                    continue
                had = withdrawn.get(other.object_id, was_status)
                if had in _WORKED:
                    version = (was.repair.last_deployed_version or 1) if was and was.repair else 1
                    validation = stages.validate(other, tests[other.object_id], version)
                    now = (ObjectStatus.PASSED if validation.status.value == "passed" and had is ObjectStatus.PASSED
                           and other.object_id not in needs_sign_off
                           else ObjectStatus.PASSED_NEEDS_REVIEW if validation.status.value == "passed"
                           else ObjectStatus.NEEDS_HUMAN)
                    how = (f"tested again: the run withdrew its pass because {obj.object_id} failed"
                           if other.object_id in withdrawn else "tested again")
                    retested.append(Retest(other.object_id, was_status.value, now.value, how))
                elif was is not None and was_status is ObjectStatus.NOT_CONVERTED and obj.object_id in was.blocked_by \
                        and sorted(set(was.blocked_by) - {obj.object_id}):
                    others = sorted(set(was.blocked_by) - {obj.object_id})
                    retested.append(Retest(other.object_id, was_status.value, None,
                                           f"not re-tested: still blocked by {', '.join(others)}, which this fix "
                                           "does not change"))
                    continue
                elif was is not None and was_status is ObjectStatus.NOT_CONVERTED and obj.object_id in was.blocked_by:
                    repair = engine.repair_loop(RepairDeps(converter=stages.converter, validate=stages.validate,
                                                           max_attempts=options.max_repair_attempts),
                                                other, tests[other.object_id])
                    now = status_for_repair(with_sign_off(repair, needs_sign_off.get(other.object_id)))
                    retested.append(Retest(other.object_id, was_status.value, now.value, "converted and tested"))
                else:
                    retested.append(Retest(other.object_id, _value(was_status), None,
                                           f"left alone: it was {_value(was_status)} in the run for its own reasons"))
                    continue
                if now not in _WORKED:
                    broken.add(other.object_id)

    status, reason = _verdict(fixed, fix, retested, ticket, unsound)
    from app.migration.features import invoker_rights, package_symbols

    if status is not TicketStatus.STILL_NEEDS_INTERVENTION and invoker_rights(obj, package_symbols(objects)):
        # Tested with the owner as the caller only, as a converted one is: never a plain "verified" (21 Dec)
        from app.migration.plsql_translator import INVOKER_RIGHTS_REVIEW

        status = TicketStatus.VERIFIED_IMPACT_INCOMPLETE
        reason = f"{reason}; needs sign-off: {INVOKER_RIGHTS_REVIEW}"
    others = _broken_siblings(run, objects, obj)
    if status is TicketStatus.VERIFIED and others:
        status = TicketStatus.VERIFIED_IMPACT_INCOMPLETE
        reason = (f"{reason}; its package cannot be used yet: Oracle compiles a package body as one unit, and "
                  f"{', '.join(others)} failed in the run")
    if status is not TicketStatus.STILL_NEEDS_INTERVENTION and obj.object_id in needs_sign_off:
        status = TicketStatus.VERIFIED_IMPACT_INCOMPLETE      # tested against a definition that was not read completely
        reason = f"{reason}; {needs_sign_off[obj.object_id]}"
    # The record is shown and stored: no credential from the human's code in it (as for the run).
    from app.orchestration.run_result import _redact_strings

    fix = RepairRun.model_validate(_redact_strings(fix.model_dump(mode="python")))
    return FixVerification(ticket=ticket.model_copy(update={"status": status}), status=status,
                           reason=redact(reason), fix=fix, retested=retested, submitted_by=submitted_by)


def _broken_siblings(run: MigrationRun, objects, obj: IRObject) -> list[str]:
    """The other routines of ``obj``'s package that failed in the run and may make its body invalid in Oracle."""
    from app.orchestration.package_unit import may_be_invalid

    schema = parse_object_id(obj.object_id).schema
    siblings = {o.object_id for o in objects if obj.package is not None and o.package == obj.package
                and o.object_id != obj.object_id and parse_object_id(o.object_id).schema == schema}
    return sorted(o.object_id for o in run.objects if o.object_id in siblings and (
        o.status is ObjectStatus.ERROR or o.status is ObjectStatus.NEEDS_HUMAN and may_be_invalid(o.repair)))


def _quoted_reach(objects) -> dict[str, str]:
    """{object id: why} for every object that is, or reaches, a table, view or sequence declared with a
    quoted, case-sensitive name: through its dependencies, directly or not (a routine using a view of
    "Emp"), or through SQL run from text. With such names in the upload, a routine that can run SQL given
    as text (features.runs_sql_text: EXECUTE IMMEDIATE, OPEN ... FOR a string or variable, any DBMS_ / APEX_
    / UTL_ package outside SQL_SAFE_PACKAGES) is counted: what it runs cannot be told for sure ('"Em' ||
    'p"', DBMS_ASSERT.ENQUOTE_NAME), so a fix for it is never verified against the folded names. So is one
    with a string naming the object, quoted or bare, unless the string is passed straight to a message call
    (DBMS_OUTPUT.PUT_LINE, RAISE_APPLICATION_ERROR): code outside the upload could run it (21, 24 Dec).
    One walk back from those objects over the dependency graph: linear in its size."""
    from collections import deque

    from app.migration.features import quoted_case_names, quoted_names_in_strings, runs_sql_text

    quoted = quoted_case_names(objects)
    found: dict[str, str] = {i: f"is {i}, declared as {d}" for i, d in quoted.items()}
    if not quoted:
        return found
    users: dict[str, list[str]] = {}
    for obj in objects:
        for ref in obj.depends_on:
            users.setdefault(ref, []).append(obj.object_id)
        if obj.object_id in found:
            continue
        try:
            runs = runs_sql_text(obj.source_code)
            named = quoted_names_in_strings(obj.source_code, quoted, bare=True)
        except ValueError:                  # cannot be read: nothing can be ruled out (fails closed)
            found[obj.object_id] = "cannot be read to rule out a quoted, case-sensitive name in it"
            continue
        if named:      # code inside or outside the upload could run it (util_pkg.exec_sql('... "Emp"'), 24 Dec)
            found[obj.object_id] = (f"has a string naming {named[0]}, declared as {quoted[named[0]]}" +
                                    (f", and can run SQL given as text ({runs})" if runs else
                                     ", which SQL run from text (here or by code it calls) could reach"))
        elif runs:
            found[obj.object_id] = (f"has dynamic SQL ({runs}), and the upload declares quoted, case-sensitive "
                                    f"names ({', '.join(sorted(set(quoted.values())))}) whose use in it cannot be "
                                    "ruled out")
        # a string passed straight to a message call (DBMS_OUTPUT.PUT_LINE('Emp count')) is harmless (24 Dec)
    queue = deque(found)
    while queue:
        node = queue.popleft()
        for user in users.get(node, ()):
            if user not in found:
                found[user] = (f"uses or reaches {quoted[node]}, a quoted name with characters PixelVyne does not support"
                               if node in quoted.named_by else
                               f"uses {node}, declared as {quoted[node]}" if node in quoted
                               else f"uses {node}, which {found[node]}")
                queue.append(user)
    return found


def connected_paths(connected: dict[str, list[str]], object_id: str) -> list[str]:
    """The objects between the fixed one and ``object_id`` on its path (both ends excluded)."""
    return connected.get(object_id, [])[1:-1]


def _value(status) -> str:
    return status.value if status is not None else "not in the run"


def _verdict(fixed: ObjectStatus, fix: RepairRun, retested: list[Retest], ticket: RepairTicket,
             unsound: list[str]) -> tuple[TicketStatus, str]:
    if fixed not in _WORKED:
        return TicketStatus.STILL_NEEDS_INTERVENTION, f"the fix did not pass: {fix.reason}"
    failed = [r for r in retested if r.after is not None and r.after not in (s.value for s in _WORKED)]
    if failed:
        return (TicketStatus.STILL_NEEDS_INTERVENTION,
                "the fix passed its tests but breaks " + ", ".join(f"{r.object_id} ({r.after})" for r in failed))
    unchecked = [r for r in retested if r.after is None]
    if not ticket.impact.impact_complete or unchecked or unsound:
        why = list(ticket.impact.incomplete_reasons) + [f"{r.object_id}: {r.how}" for r in unchecked]
        why += [f"it relies on {i}, which failed in the run" for i in unsound]
        return (TicketStatus.VERIFIED_IMPACT_INCOMPLETE,
                "the fix passed and every re-tested object passed, but not everything could be checked: "
                + "; ".join(why))
    return (TicketStatus.VERIFIED,
            f"the fix passed its {len(fix.final_validation.tests) if fix.final_validation else 0} test(s) and "
            f"{len(retested)} connected object(s) passed again")
