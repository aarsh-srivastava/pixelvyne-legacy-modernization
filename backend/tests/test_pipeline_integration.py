"""M1 with the real converter and deployer on PostgreSQL, judged against Oracle's recorded answers.

M1-7: breaking the sample trigger gives one ticket, on the trigger; apply_raise (whose UPDATE
fires it) is blocked by it; the ticket names that UPDATE line. Everything that only reads
employees still passes. Needs the test database (PV_TEST_ADMIN_URL); skipped without it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from app.contracts import MigrationRun, ObjectStatus, SourceFile

ROOT = Path(__file__).resolve().parents[2]
TRIGGER = "trigger:legacy.emp_salary_audit_trg"
APPLY_RAISE = "procedure:legacy.apply_raise"


def _fixture_script():
    spec = importlib.util.spec_from_file_location("build_run_fixture_it", ROOT / "scripts" / "build_run_fixture.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def broken_trigger_run() -> MigrationRun:
    import psycopg

    script = _fixture_script()
    try:
        psycopg.connect(script.ADMIN_URL, connect_timeout=5).close()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    sources = []
    for path in sorted((ROOT / "samples" / "oracle").glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        if path.name == "06_triggers.sql":   # dynamic SQL: no rule converts it, so the trigger needs a human
            text = text.replace("BEGIN\n  INSERT INTO salary_audit", "BEGIN\n  EXECUTE IMMEDIATE 'SELECT 1 FROM dual';\n"
                                "  INSERT INTO salary_audit", 1)
            assert "EXECUTE IMMEDIATE" in text
        sources.append(SourceFile.of(path.name, text))
    return MigrationRun.model_validate(script.build(script.ADMIN_URL, sources))


def test_db_a_broken_trigger_gets_the_one_ticket_and_blocks_its_writer(broken_trigger_run):
    run = broken_trigger_run
    assert run.outcome(TRIGGER).status is ObjectStatus.NEEDS_HUMAN
    # the trigger's ticket, beside org_chart's (Gemini off), and no ticket for what it blocks
    assert sorted(t.object_id for t in run.tickets) == [TRIGGER, "view:legacy.org_chart"]
    blocked = run.outcome(APPLY_RAISE)
    assert blocked.status is ObjectStatus.NOT_CONVERTED and blocked.blocked_by == [TRIGGER]
    assert blocked.reason == f"Not attempted: depends on {TRIGGER} (needs_human) through table:legacy.employees."
    for reader in ("procedure:legacy.calc_bonus", "function:legacy.get_emp_grade", "function:legacy.top_earners"):
        assert run.outcome(reader).status is ObjectStatus.PASSED, reader


def test_db_the_trigger_ticket_names_the_update_line_that_fires_it(broken_trigger_run):
    ticket = next(t for t in broken_trigger_run.tickets if t.object_id == TRIGGER)
    assert ticket.blocks == [APPLY_RAISE]
    (firing,) = ticket.impact.fired_by
    assert (firing.object_id, firing.file_line) == (APPLY_RAISE, 52)
    assert firing.text.startswith("UPDATE employees")
    assert ticket.location.source_file == "06_triggers.sql" and "EXECUTE IMMEDIATE" in ticket.location.text
    assert [(c.object_id, c.label.value) for c in ticket.causes if c.label.value == "blocked"] == [(APPLY_RAISE, "blocked")]
    codes = {f.code.value for f in broken_trigger_run.readiness.findings_for(TRIGGER)}
    assert {"REVIEW_FEATURE", "ANALYSIS_INCOMPLETE"} <= codes
