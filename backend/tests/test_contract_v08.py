"""Contract 0.8: ReadinessReport and RepairTicket in every MigrationRun (M1 proposal, section 5).

The rules: one readiness entry per discovered object; each finding code has one severity;
blocker and requires_decision findings stop their objects (and only those cannot proceed);
findings sorted by file and line; exactly one open ticket per needs_human object and none for
any other; a ticket's evidence, blocks, location and impact agree with the run; no secrets.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.contracts import (
    CONTRACT_VERSION,
    SEVERITY_OF,
    Cause,
    ConversionTool,
    FindingCode,
    Hint,
    MigrationRun,
    ReadinessFinding,
    ReadinessObject,
    ReadinessReport,
    RepairTicket,
    Severity,
    TicketImpact,
)
from tests.contract_fakes import load_sample_run

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "migration_run_sample.json"
ORG_CHART = "view:legacy.org_chart"
CALC_BONUS = "procedure:legacy.calc_bonus"
APPLY_RAISE = "procedure:legacy.apply_raise"
MONTHLY = "procedure:legacy.monthly_payroll"


def sample() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def refused(data: dict, message: str) -> None:
    with pytest.raises(ValidationError) as info:
        MigrationRun.model_validate(data)
    assert message in str(info.value), str(info.value)


def entry(data: dict, object_id: str) -> dict:
    return next(o for o in data["readiness"]["objects"] if o["object_id"] == object_id)


def stop(data: dict, object_id: str, code: str = "UNRESOLVED_REFERENCE", blocks=None, reference="unresolved:legacy.x"):
    """Make object_id cannot-proceed in the readiness report, consistently."""
    report = data["readiness"]
    finding = {"severity": SEVERITY_OF[FindingCode(code)].value, "code": code, "object_id": object_id,
               "source_file": None, "line": None, "text": None, "detail": "refers to legacy.x",
               "blocks": blocks or [object_id]}
    report["findings"] = sorted([*report["findings"], finding],
                                key=lambda f: (f["source_file"] or "", f["line"] or 0, f["object_id"], f["code"]))
    for blocked in finding["blocks"]:
        e = entry(data, blocked)
        e["can_proceed"] = False
        e["blocked_by"] = [reference] if blocked == object_id else [object_id]
    report["can_proceed"] = [o["object_id"] for o in report["objects"] if o["can_proceed"]]
    report["cannot_proceed"] = [o["object_id"] for o in report["objects"] if not o["can_proceed"]]


# --- the version and the fixture ------------------------------------------------------------


def test_this_is_contract_0_8_and_the_fixture_round_trips():
    run = load_sample_run()
    assert CONTRACT_VERSION == run.contract_version == "0.10"
    assert MigrationRun.model_validate_json(run.model_dump_json()) == run


def test_ora2pg_is_no_longer_a_conversion_tool():
    # Agreed with Aarsh (G8): the project builds its own conversion and does not use Ora2Pg.
    assert [t.value for t in ConversionTool] == ["sqlglot", "gemini", "manual"]


def test_the_fixture_readiness_report_is_the_sample_as_analysed():
    report = load_sample_run().readiness
    assert len(report.objects) == 16 and report.cannot_proceed == [] and len(report.can_proceed) == 16
    assert [(f.severity, f.code, f.object_id, f.source_file, f.line) for f in report.findings] == [
        # the seed rows, which PixelVyne does not read (one warning for each table)
        (Severity.WARNING, FindingCode.ANALYSIS_INCOMPLETE, "table:legacy.departments", "02_seed_data.sql", 4),
        (Severity.WARNING, FindingCode.ANALYSIS_INCOMPLETE, "table:legacy.employees", "02_seed_data.sql", 10),
        (Severity.WARNING, FindingCode.SEMANTIC_RISK, MONTHLY, "05_procedures.sql", 81),
        (Severity.REVIEW_REQUIRED, FindingCode.UNSUPPORTED_CONSTRUCT, ORG_CHART, "07_views.sql", 9),
    ]
    assert report.entry(ORG_CHART).line == 4 and report.entry(ORG_CHART).route.value == "gemini"


def test_the_fixture_has_one_ticket_for_org_chart():
    run = load_sample_run()
    (ticket,) = run.tickets
    assert ticket.ticket_id == f"{run.run_id}/{ORG_CHART}" and ticket.status.value == "open"
    assert (ticket.location.source_file, ticket.location.file_line, ticket.location.basis.value) == \
        ("07_views.sql", 9, "finding")
    assert ticket.evidence.attempts == 1 and ticket.evidence.failing_tests == []
    assert ticket.reproduce.oracle_sql == ["SELECT * FROM org_chart ORDER BY emp_id"]
    assert [h.rule for h in ticket.hints] == ["GEMINI_OFF", "CONNECT_BY", "NO_TEST_RAN"]
    assert ticket.blocks == [] and ticket.impact.impact_complete


# --- ReadinessFinding ------------------------------------------------------------------------


def _finding(**changes) -> ReadinessFinding:
    values = {"severity": "warning", "code": "SEMANTIC_RISK", "object_id": MONTHLY, "source_file": "05.sql",
              "line": 3, "text": "GREATEST(a, b)", "detail": "GREATEST", "blocks": []}
    return ReadinessFinding(**(values | changes))


def test_every_code_has_exactly_one_severity():
    assert set(SEVERITY_OF) == set(FindingCode)
    assert {c.value for c, s in SEVERITY_OF.items() if s is Severity.WARNING} == {
        "ANALYSIS_INCOMPLETE", "DEPENDENCY_CYCLE", "SEMANTIC_RISK"}
    with pytest.raises(ValidationError, match="SEMANTIC_RISK is a warning finding, not blocker"):
        _finding(severity="blocker", blocks=[MONTHLY])


def test_a_stopping_finding_stops_its_own_object_and_a_warning_stops_nothing():
    with pytest.raises(ValidationError, match="a blocker finding stops its own object"):
        _finding(severity="blocker", code="UNRESOLVED_REFERENCE", blocks=[CALC_BONUS])
    with pytest.raises(ValidationError, match="a warning stops nothing"):
        _finding(blocks=[MONTHLY])
    with pytest.raises(ValidationError, match="blocks lists an object more than once"):
        _finding(severity="requires_decision", code="EXTERNAL_REFERENCE", blocks=[MONTHLY, MONTHLY])


def test_a_finding_names_discovered_objects_and_gives_line_and_text_together():
    with pytest.raises(ValidationError, match="expected a discovered object, got the unresolved reference"):
        _finding(object_id="unresolved:legacy.x")
    with pytest.raises(ValidationError, match="give line and text together"):
        _finding(text=None)
    with pytest.raises(ValidationError, match="a line needs its source_file"):
        _finding(source_file=None)
    assert _finding(line=None, text=None).line is None   # a cycle has no single line
    with pytest.raises(ValidationError, match="must not be blank"):
        _finding(detail=" ")


# --- ReadinessObject and ReadinessReport -----------------------------------------------------


def test_an_object_can_proceed_exactly_when_nothing_blocks_it():
    with pytest.raises(ValidationError, match="can proceed exactly when nothing blocks it"):
        ReadinessObject(object_id=CALC_BONUS, type="procedure", route="rules", can_proceed=False)
    with pytest.raises(ValidationError, match="can proceed exactly when nothing blocks it"):
        ReadinessObject(object_id=CALC_BONUS, type="procedure", route="rules", can_proceed=True,
                        blocked_by=["unresolved:legacy.x"])
    with pytest.raises(ValidationError, match="cannot block itself"):
        ReadinessObject(object_id=CALC_BONUS, type="procedure", route="rules", can_proceed=False,
                        blocked_by=[CALC_BONUS])
    with pytest.raises(ValidationError, match="is not a function"):
        ReadinessObject(object_id=CALC_BONUS, type="function", route="rules", can_proceed=True)


def test_the_report_agrees_with_its_findings():
    data = sample()
    stop(data, CALC_BONUS)
    report = data["readiness"]
    ReadinessReport.model_validate(report)
    # an object stopped by a finding that still says it can proceed
    e = entry(data, CALC_BONUS)
    e.update(can_proceed=True, blocked_by=[])
    with pytest.raises(ValidationError, match=f"{CALC_BONUS} can proceed, but the blocker and requires_decision"):
        ReadinessReport.model_validate(report)


def test_an_object_cannot_be_stopped_without_a_finding_that_says_so():
    report = sample()["readiness"]
    e = next(o for o in report["objects"] if o["object_id"] == CALC_BONUS)
    e.update(can_proceed=False, blocked_by=["unresolved:legacy.x"])
    report["can_proceed"].remove(CALC_BONUS)
    report["cannot_proceed"] = [CALC_BONUS]
    with pytest.raises(ValidationError, match=f"{CALC_BONUS} cannot proceed, but the blocker and requires_decision"):
        ReadinessReport.model_validate(report)


def test_the_report_lists_are_derived_and_findings_sorted():
    report = sample()["readiness"]
    report["can_proceed"] = list(reversed(report["can_proceed"]))
    with pytest.raises(ValidationError, match="can_proceed must list the objects that can proceed"):
        ReadinessReport.model_validate(report)
    report = sample()["readiness"]
    report["findings"].reverse()
    with pytest.raises(ValidationError, match="findings must be sorted by file and line"):
        ReadinessReport.model_validate(report)
    report = sample()["readiness"]
    report["objects"].append(report["objects"][0])
    with pytest.raises(ValidationError, match="more than one readiness entry for"):
        ReadinessReport.model_validate(report)


def test_a_finding_names_objects_in_the_report():
    report = sample()["readiness"]
    report["findings"][0]["object_id"] = "procedure:legacy.ghost"
    with pytest.raises(ValidationError, match="names objects not in the report: procedure:legacy.ghost"):
        ReadinessReport.model_validate(report)


def test_a_dependent_is_blocked_by_a_root_in_the_report():
    data = sample()
    stop(data, CALC_BONUS, blocks=[CALC_BONUS, MONTHLY])
    report = data["readiness"]
    ReadinessReport.model_validate(report)
    entry(data, MONTHLY)["blocked_by"] = ["procedure:legacy.ghost"]
    with pytest.raises(ValidationError, match="is blocked by procedure:legacy.ghost, which is not in the report"):
        ReadinessReport.model_validate(report)


# --- the run: readiness against the outcomes -------------------------------------------------


def test_the_readiness_report_covers_exactly_the_discovered_objects():
    data = sample()
    report = data["readiness"]
    report["objects"] = [o for o in report["objects"] if o["object_id"] != CALC_BONUS]
    report["can_proceed"].remove(CALC_BONUS)
    refused(data, f"the readiness report must cover exactly the discovered objects: {CALC_BONUS}")


def test_the_readiness_report_names_no_object_that_was_not_discovered():
    data = sample()
    report = data["readiness"]
    report["objects"].append({"object_id": "procedure:legacy.ghost", "type": "procedure", "route": "rules",
                              "source_file": None, "line": None, "can_proceed": True, "blocked_by": []})
    report["can_proceed"].append("procedure:legacy.ghost")
    refused(data, "the readiness report must cover exactly the discovered objects: procedure:legacy.ghost")


def test_readiness_and_outcome_agree_on_route_and_file():
    data = sample()
    entry(data, CALC_BONUS)["route"] = "review"
    refused(data, f"{CALC_BONUS}: the readiness report and the outcome disagree")
    data = sample()
    entry(data, CALC_BONUS)["source_file"] = "04_functions.sql"
    refused(data, f"{CALC_BONUS}: the readiness report and the outcome disagree")


def test_an_object_that_cannot_proceed_is_not_converted_with_the_same_blocked_by():
    data = sample()
    stop(data, CALC_BONUS)
    refused(data, f"{CALC_BONUS} could not proceed (readiness), yet it ended passed")
    outcome = next(o for o in data["objects"] if o["object_id"] == CALC_BONUS)
    outcome.update(status="not_converted", reason="needs legacy.x", repair=None, blocked_by=[])
    data["metrics"] = _metrics(data)
    refused(data, f"{CALC_BONUS}: blocked_by must be the readiness report's (unresolved:legacy.x)")
    outcome["blocked_by"] = ["unresolved:legacy.x"]
    run = MigrationRun.model_validate(data)
    assert run.readiness.cannot_proceed == [CALC_BONUS]


def test_a_table_the_readiness_report_stops_is_judged_by_the_schema_migrator():
    data = sample()
    stop(data, "table:legacy.departments", reference="unresolved:hr.regions",
         code="EXTERNAL_REFERENCE")
    assert MigrationRun.model_validate(data).outcome("table:legacy.departments").status.value == "passed"


def _metrics(data: dict) -> dict:
    from app.contracts import ObjectOutcome, RunMetrics, SchemaMigrationResult

    outcomes = [ObjectOutcome.model_validate(o) for o in data["objects"]]
    schema = SchemaMigrationResult.model_validate(data["schema_result"])
    return RunMetrics.of(outcomes, schema, len(data["discovered"])).model_dump(mode="json")


# --- the run: tickets --------------------------------------------------------------------------


def test_exactly_one_ticket_per_needs_human_object():
    data = sample()
    data["tickets"] = []
    refused(data, f"exactly one ticket per needs_human object and none for any other; no ticket: {ORG_CHART}")
    data = sample()
    data["tickets"].append(data["tickets"][0])
    refused(data, f"two tickets: {ORG_CHART}")
    data = sample()
    extra = json.loads(json.dumps(data["tickets"][0]))
    extra.update(object_id=CALC_BONUS, ticket_id=f"{data['run_id']}/{CALC_BONUS}")
    data["tickets"].append(extra)
    refused(data, f"not needs_human: {CALC_BONUS}")


def test_a_ticket_id_is_the_run_and_the_object():
    data = sample()
    data["tickets"][0]["ticket_id"] = f"other-run/{ORG_CHART}"
    refused(data, f"ticket_id must be {data['run_id']}/{ORG_CHART}")
    data["tickets"][0]["ticket_id"] = "x/view:legacy.other"
    refused(data, f"ticket_id must be <run_id>/{ORG_CHART}")


def test_a_run_creates_open_tickets():
    data = sample()
    data["tickets"][0]["status"] = "verified"
    refused(data, "a run creates open tickets")


def test_a_ticket_agrees_with_its_outcome():
    data = sample()
    data["tickets"][0]["location"]["source_file"] = "04_functions.sql"
    refused(data, "located in 04_functions.sql, but the object is in 07_views.sql")
    data = sample()
    data["tickets"][0]["route_reason"]["route"] = "rules"
    refused(data, "route_reason is for rules, the outcome's route is gemini")
    data = sample()
    data["tickets"][0]["evidence"]["attempts"] = 2
    refused(data, "evidence must be the repair run's attempt count and the last attempt's failing tests")
    data = sample()
    data["tickets"][0]["evidence"]["failing_tests"] = ["oc-01"]
    refused(data, "evidence must be the repair run's attempt count")


def test_a_ticket_blocks_exactly_the_objects_blocked_by_it():
    data = sample()
    data["tickets"][0]["blocks"] = [CALC_BONUS]
    refused(data, f"ticket {ORG_CHART}: blocks must be the objects blocked_by it (none)")
    # an object blocked by org_chart that the ticket leaves out
    data = sample()
    outcome = next(o for o in data["objects"] if o["object_id"] == CALC_BONUS)
    outcome.update(status="not_converted", reason="blocked by org_chart", repair=None, blocked_by=[ORG_CHART])
    data["metrics"] = _metrics(data)
    refused(data, f"ticket {ORG_CHART}: blocks must be the objects blocked_by it ({CALC_BONUS})")
    data["tickets"][0]["blocks"] = [CALC_BONUS]
    MigrationRun.model_validate(data)


def test_a_tickets_impact_names_discovered_objects_with_their_status():
    data = sample()
    ref = {"line": 6, "file_line": 9, "target": "table:legacy.employees", "kind": "reads", "text": "employees",
           "target_status": "passed", "target_signature": None}
    data["tickets"][0]["impact"]["references"] = [ref]
    MigrationRun.model_validate(data)
    ref["target_status"] = "needs_human"
    refused(data, "table:legacy.employees is passed in this run, not what the impact says")
    ref.update(target="unresolved:hr.regions", target_status=None, kind="external")
    MigrationRun.model_validate(data)
    ref.update(target="table:legacy.ghost", target_status=None, kind="reads")
    refused(data, "impact names table:legacy.ghost, which was not discovered")
    data = sample()
    data["tickets"][0]["impact"]["dependents"] = [{"object_id": "view:legacy.ghost", "distance": 1}]
    refused(data, "view:legacy.ghost was not discovered")
    data = sample()
    data["tickets"][0]["causes"] = [{"object_id": "table:legacy.ghost", "label": "related"}]
    refused(data, "cause table:legacy.ghost was not discovered")


def test_only_a_trigger_ticket_lists_the_lines_that_fire_it_and_they_name_discovered_objects():
    data = sample()
    data["tickets"][0]["impact"]["fired_by"] = [{"object_id": APPLY_RAISE, "line": 16, "file_line": 52,
                                                 "text": "UPDATE employees SET base_salary = 1"}]
    refused(data, f"ticket {ORG_CHART}: only a trigger's ticket lists the lines that fire it")
    data = sample()
    trigger = "trigger:legacy.emp_salary_audit_trg"
    outcome = next(o for o in data["objects"] if o["object_id"] == trigger)
    org_chart = next(o for o in data["objects"] if o["object_id"] == ORG_CHART)
    outcome.update(status="needs_human", reason=org_chart["reason"], category=org_chart["category"],
                   repair={**org_chart["repair"], "object_id": trigger}, route="rules")
    ticket = json.loads(json.dumps(data["tickets"][0]))
    ticket.update(object_id=trigger, ticket_id=f"{data['run_id']}/{trigger}")
    ticket["location"]["source_file"] = outcome["source_file"]
    ticket["route_reason"]["route"] = "rules"
    ticket["impact"]["fired_by"] = [{"object_id": APPLY_RAISE, "line": 16, "file_line": 52, "text": "UPDATE ..."}]
    data["tickets"].append(ticket)
    data["metrics"] = _metrics(data)
    MigrationRun.model_validate(data)
    ticket["impact"]["fired_by"][0]["object_id"] = "procedure:legacy.ghost"
    refused(data, f"ticket {trigger}: fired by procedure:legacy.ghost, which was not discovered")


def test_impact_is_complete_exactly_without_reasons():
    with pytest.raises(ValidationError, match="impact is complete exactly when there is no reason"):
        TicketImpact(impact_complete=False)
    with pytest.raises(ValidationError, match="impact is complete exactly when there is no reason"):
        TicketImpact(impact_complete=True, incomplete_reasons=["dynamic SQL"])


def test_cause_labels():
    with pytest.raises(ValidationError, match="an unresolved reference, and only one, is labelled unresolved"):
        Cause(object_id="unresolved:legacy.x", label="related")
    with pytest.raises(ValidationError, match="an unresolved reference, and only one, is labelled unresolved"):
        Cause(object_id=CALC_BONUS, label="unresolved")
    ticket = load_sample_run().tickets[0].model_dump()
    ticket["causes"] = [{"object_id": CALC_BONUS, "label": "related"}, {"object_id": CALC_BONUS, "label": "blocked"}]
    with pytest.raises(ValidationError, match="each linked object takes one cause label"):
        RepairTicket.model_validate(ticket)
    ticket["causes"] = [{"object_id": ORG_CHART, "label": "suspected"}]
    with pytest.raises(ValidationError, match="the ticket's own object is not one of its causes"):
        RepairTicket.model_validate(ticket)


def test_hints_come_from_named_rules():
    with pytest.raises(ValidationError, match="String should match pattern"):
        Hint(rule="gemini says", text="try this")


@pytest.mark.parametrize("secret", [
    "postgresql://pv_deployer:hunter2@db:5432/target",
    "postgresql://pv_runner@db:5432/target",            # a user and host are connection details too
    "password=hunter2",
    "PASSWORD: hunter2",
])
def test_no_secret_in_the_readiness_report_or_a_ticket(secret):
    data = sample()
    data["tickets"][0]["reproduce"]["postgres_sql"] = [f"-- {secret}"]
    refused(data, "the readiness report or a ticket holds connection details or a password")
    data = sample()
    data["readiness"]["findings"][0]["detail"] = f"see {secret}"
    refused(data, "the readiness report or a ticket holds connection details or a password")


def test_a_url_without_credentials_is_not_a_secret():
    data = sample()
    data["tickets"][0]["reproduce"]["postgres_sql"] = ["-- https://www.postgresql.org/docs/current/queries-with.html"]
    MigrationRun.model_validate(data)
