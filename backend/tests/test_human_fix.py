"""G10 part 2, the human-fix loop. Done when (plan, Phase 2): breaking and fixing the sample
trigger closes its ticket.

On a real PostgreSQL target built like the demo's (the sample's tables and data, the two
roles), with Oracle's recorded answers:

1. a run whose converter breaks the audit trigger (RAISE and CUT swapped) ends with the
   trigger needs_human, a ticket for it, and the procedures that fire it blocked (G5);
2. the correct trigger, submitted as the fix, passes the trigger's tests, the blocked
   procedures are converted and tested, and the ticket is verified;
3. a wrong fix, a fix that creates something else, and a fix against other sources are not.
"""

from __future__ import annotations

import contextlib
import json
import os
import uuid
from pathlib import Path

import pytest

from app.contracts import MigrationOptions, ObjectStatus, SourceFile, TargetEnvironment
from app.contracts.readiness import TicketStatus
from app.orchestration.human_fix import FixRefused, verify_fix
from app.orchestration.pipeline import PipelineEngine
from app.orchestration.stages import ObjectStages, recorded_stages
from tests.test_pipeline_engine import SAMPLE

ADMIN_URL = os.getenv("PV_TEST_ADMIN_URL", "postgresql://sandbox:sandbox@localhost:5433/postgres")
TRIGGER = "trigger:legacy.emp_salary_audit_trg"
FIXTURE = Path(__file__).with_name("fixtures") / "migration_run_sample.json"
GOOD = next(o for o in json.loads(FIXTURE.read_text(encoding="utf-8"))["objects"]
            if o["object_id"] == TRIGGER)["repair"]["final_conversion"]["target_code"]
SWAP = ("'RAISE' ELSE 'CUT'", "'CUT' ELSE 'RAISE'")
assert SWAP[0] in GOOD


class BreakTheTrigger:
    """The run's converter, except that the trigger it deploys records a raise as a cut."""

    def __init__(self, base):
        self.base = base

    def convert(self, obj, feedback=None, *, context=None, run_id=None):
        result = self.base.convert(obj, feedback, context=context, run_id=run_id)
        if obj.object_id != TRIGGER or not result.compiled_ok:
            return result
        broken = result.target_code.replace(*SWAP)
        deployed = self.base.deployer.deploy(broken, self.base.target_for(obj)[0])
        assert deployed.ok, deployed.error
        return result.model_copy(update={"target_code": broken})


@contextlib.contextmanager
def broken_stages(env, objects, options, llm):
    with recorded_stages(env, objects, options, llm) as stages:
        yield ObjectStages(converter=BreakTheTrigger(stages.converter), validate=stages.validate,
                           oracle_answers="recorded")


@pytest.fixture
def target():
    """A fresh target like the demo's: the sample's tables and rows, pv_deployer and pv_runner."""
    import psycopg

    from app.migration.target_roles import ensure_roles
    from app.orchestration.demo_engine import ROLE_PASSWORDS, SAMPLE_TARGET, TARGET_FILES, with_database

    try:
        server = psycopg.connect(with_database(ADMIN_URL, "postgres"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL not reachable ({type(exc).__name__})")
    name = f"pv_fix_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with psycopg.connect(with_database(ADMIN_URL, name), autocommit=True) as admin:
            for file in TARGET_FILES:
                admin.execute((SAMPLE_TARGET / file).read_text(encoding="utf-8"))
            admin.autocommit = False
            ensure_roles(admin, deployer_password=ROLE_PASSWORDS["pv_deployer"],
                         runner_password=ROLE_PASSWORDS["pv_runner"])
            admin.commit()

        def role(r):
            return with_database(ADMIN_URL, name, user=r, password=ROLE_PASSWORDS[r])
        yield TargetEnvironment(oracle_dsn="recorded-answers", oracle_user="legacy", oracle_password="not-used",
                                deployer_url=role("pv_deployer"), runner_url=role("pv_runner"), database_name=name)
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


def _sources():
    return [SourceFile.of(n, t) for n, t in SAMPLE.items()]


def _broken_run(env):
    from app.migration.prepared_target import PreparedTargetSchema

    engine = PipelineEngine(broken_stages, oracle_answers="recorded")
    return engine.run_migration(_sources(), MigrationOptions(max_repair_attempts=1), env,
                                schema=PreparedTargetSchema(), run_id="fixloop")


def _engine():
    return PipelineEngine(recorded_stages, oracle_answers="recorded")


def test_breaking_and_fixing_the_sample_trigger_closes_its_ticket(target):
    run = _broken_run(target)
    status = {o.object_id: o for o in run.objects}
    assert status[TRIGGER].status is ObjectStatus.NEEDS_HUMAN
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    assert ticket.status is TicketStatus.OPEN
    blocked = sorted(i for i, o in status.items() if TRIGGER in o.blocked_by)
    assert blocked, "the procedures that fire the trigger are blocked by it (G5)"

    result = verify_fix(run, ticket.ticket_id, GOOD, sources=_sources(), env=target, engine=_engine(),
                        submitted_by="expert@example.com")
    assert result.status in (TicketStatus.VERIFIED, TicketStatus.VERIFIED_IMPACT_INCOMPLETE), result.reason
    assert result.ticket.status is result.status and result.ticket.ticket_id == ticket.ticket_id
    assert result.fix.final_validation.failed == 0 and result.fix.final_conversion.tool.value == "manual"
    retested = {r.object_id: r for r in result.retested}
    for object_id in blocked:
        assert retested[object_id].how == "converted and tested"
        assert retested[object_id].after in ("passed", "passed_needs_review"), retested[object_id]
    assert result.submitted_by == "expert@example.com"
    assert run.tickets[0].status is TicketStatus.OPEN        # the run itself is never changed
    if result.status is TicketStatus.VERIFIED_IMPACT_INCOMPLETE:
        assert not ticket.impact.impact_complete or any(r.after is None for r in result.retested)


def test_a_wrong_fix_still_needs_intervention(target):
    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    result = verify_fix(run, ticket.ticket_id, GOOD.replace(*SWAP), sources=_sources(), env=target, engine=_engine())
    assert result.status is TicketStatus.STILL_NEEDS_INTERVENTION and "did not pass" in result.reason
    assert result.retested == []      # nothing downstream is touched for a failing fix


def test_a_fix_that_creates_something_else_is_refused_by_the_deployer(target):
    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    sneaky = GOOD + "\nCREATE TABLE stolen AS SELECT * FROM employees;\n"
    result = verify_fix(run, ticket.ticket_id, sneaky, sources=_sources(), env=target, engine=_engine())
    assert result.status is TicketStatus.STILL_NEEDS_INTERVENTION
    assert "Refused" in (result.fix.final_conversion.compile_error or result.fix.reason)


def test_a_fix_is_checked_only_against_the_runs_own_sources(target):
    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    other = [SourceFile.of(n, t + ("\n-- edited" if n.startswith("06") else "")) for n, t in SAMPLE.items()]
    with pytest.raises(FixRefused, match="not the run's own"):
        verify_fix(run, ticket.ticket_id, GOOD, sources=other, env=target, engine=_engine())
    with pytest.raises(FixRefused, match="no ticket"):
        verify_fix(run, "fixloop/procedure:legacy.nope", GOOD, sources=_sources(), env=target, engine=_engine())
    with pytest.raises(FixRefused, match="empty"):
        verify_fix(run, ticket.ticket_id, "  ", sources=_sources(), env=target, engine=_engine())


def test_a_connected_object_that_passed_is_tested_again_and_a_fix_that_breaks_it_is_not_verified(target):
    """In a run a dependent normally ends blocked (G5), but one converted before its root (a
    dependency cycle) has passed: it is tested again. Here apply_raise is said to have passed
    while it was never deployed, so testing it again fails: the fix breaks it."""
    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    from app.contracts import ObjectOutcome

    passed = ObjectOutcome.model_validate(next(o for o in fixture["objects"]
                                               if o["object_id"] == "procedure:legacy.apply_raise"))
    pretend = run.model_copy(update={"objects": [passed if o.object_id == passed.object_id else o
                                                 for o in run.objects]})
    result = verify_fix(pretend, ticket.ticket_id, GOOD, sources=_sources(), env=target, engine=_engine())
    (again,) = [r for r in result.retested if r.object_id == passed.object_id]
    assert again.how == "tested again" and again.before == "passed" and again.after == "needs_human"
    assert result.status is TicketStatus.STILL_NEEDS_INTERVENTION and "breaks procedure:legacy.apply_raise" in result.reason


def test_the_verification_record_carries_no_credential_from_the_fix(target):
    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    with_secret = GOOD.replace("BEGIN\n", "BEGIN\n  -- svc password = PlantedPw-Fix-45\n", 1)
    assert with_secret != GOOD
    result = verify_fix(run, ticket.ticket_id, with_secret, sources=_sources(), env=target, engine=_engine())
    assert result.status is TicketStatus.VERIFIED
    assert "PlantedPw-Fix-45" not in result.fix.model_dump_json() and "PlantedPw-Fix-45" not in result.reason


# ------------------------------------------------------------------ Aarsh's review of 30 Nov

def test_a_ticket_whose_object_is_not_in_the_sources_is_refused_cleanly(target):
    """Not a KeyError: the API shows the reason (fix_runs stores it as the check's error)."""
    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    gone = ticket.model_copy(update={"object_id": "trigger:legacy.not_in_the_sources"})
    pretend = run.model_copy(update={"tickets": [gone if t is ticket else t for t in run.tickets]})
    with pytest.raises(FixRefused, match="not found when the run's sources are read again"):
        verify_fix(pretend, ticket.ticket_id, GOOD, sources=_sources(), env=target, engine=_engine())


def test_a_good_fix_whose_impact_analysis_is_incomplete_is_verified_impact_incomplete(target):
    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    impact = ticket.impact.model_copy(update={"impact_complete": False,
                                              "incomplete_reasons": ["dynamic SQL in payroll_batch line 12"]})
    incomplete = ticket.model_copy(update={"impact": impact})
    pretend = run.model_copy(update={"tickets": [incomplete if t is ticket else t for t in run.tickets]})
    result = verify_fix(pretend, ticket.ticket_id, GOOD, sources=_sources(), env=target, engine=_engine())
    assert result.status is TicketStatus.VERIFIED_IMPACT_INCOMPLETE, result.reason
    assert "dynamic SQL in payroll_batch line 12" in result.reason
    assert result.fix.final_validation.failed == 0


def test_an_object_blocked_by_two_failures_is_not_retested_and_the_fix_is_not_fully_verified(target):
    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    status = {o.object_id: o for o in run.objects}
    blocked = sorted(i for i, o in status.items() if TRIGGER in o.blocked_by)
    twice = blocked[0]
    other_failure = "procedure:legacy.another_failure"
    pretend = run.model_copy(update={"objects": [
        o.model_copy(update={"blocked_by": [*o.blocked_by, other_failure]}) if o.object_id == twice else o
        for o in run.objects]})
    result = verify_fix(pretend, ticket.ticket_id, GOOD, sources=_sources(), env=target, engine=_engine())
    retested = {r.object_id: r for r in result.retested}
    assert retested[twice].after is None and retested[twice].before == "not_converted"
    assert f"still blocked by {other_failure}" in retested[twice].how
    for object_id in blocked[1:]:                   # the ones only the trigger blocked are converted and tested
        assert retested[object_id].how == "converted and tested"
    assert result.status is TicketStatus.VERIFIED_IMPACT_INCOMPLETE, result.reason
    assert twice in result.reason


# ------------------------------------------------------------------ 21 Dec: invoker rights keep their sign-off

def test_a_good_fix_for_an_invoker_rights_object_is_never_plainly_verified(target, monkeypatch):
    # The same good fix as above is "verified"; for an invoker-rights routine it keeps its sign-off caveat
    import app.migration.features as features
    from app.migration.plsql_translator import INVOKER_RIGHTS_REVIEW

    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    monkeypatch.setattr(features, "invoker_rights", lambda obj, packages=None: obj.object_id == TRIGGER)
    result = verify_fix(run, ticket.ticket_id, GOOD, sources=_sources(), env=target, engine=_engine())
    assert result.status is TicketStatus.VERIFIED_IMPACT_INCOMPLETE
    assert result.reason.endswith(f"needs sign-off: {INVOKER_RIGHTS_REVIEW}")
    assert result.fix.final_conversion.needs_review


# ------------------------------------------------------------------ 28 Dec: what fires the trigger indirectly (D3 PR B)

INDIRECT = SourceFile.of("zz_indirect.sql", """CREATE OR REPLACE VIEW emp_pay AS SELECT emp_id, base_salary FROM employees;
/
CREATE OR REPLACE PROCEDURE raise_through_view(p_emp_id IN NUMBER) AS
BEGIN
  UPDATE emp_pay SET base_salary = base_salary + 1 WHERE emp_id = p_emp_id;
END raise_through_view;
/
""")


def test_fixing_a_trigger_converts_what_only_fires_it_through_a_view(target):
    from app.migration.prepared_target import PreparedTargetSchema

    sources, through_view = [*_sources(), INDIRECT], "procedure:legacy.raise_through_view"
    run = PipelineEngine(broken_stages, oracle_answers="recorded").run_migration(
        sources, MigrationOptions(max_repair_attempts=1), target, schema=PreparedTargetSchema(), run_id="fixloop")
    assert run.outcome(through_view).blocked_by == [TRIGGER]
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    assert through_view in ticket.blocks
    result = verify_fix(run, ticket.ticket_id, GOOD, sources=sources, env=target, engine=_engine())
    retested = {r.object_id: r for r in result.retested}
    assert retested[through_view].how == "converted and tested" and retested[through_view].after == "passed_needs_review"
    assert result.status is TicketStatus.VERIFIED, result.reason


def test_a_fix_is_not_fully_verified_while_something_it_relies_on_failed(target):
    """Only a dependency cycle can bring this about: otherwise the object would have been blocked."""
    run = _broken_run(target)
    (ticket,) = [t for t in run.tickets if t.object_id == TRIGGER]
    table = "table:legacy.salary_audit"                # the trigger writes it
    pretend = run.model_copy(update={"objects": [
        o.model_copy(update={"status": ObjectStatus.NEEDS_HUMAN}) if o.object_id == table else o for o in run.objects]})
    result = verify_fix(pretend, ticket.ticket_id, GOOD, sources=_sources(), env=target, engine=_engine())
    assert result.status is TicketStatus.VERIFIED_IMPACT_INCOMPLETE
    assert f"it relies on {table}, which failed in the run" in result.reason
