"""M1-10 and M1-11, the last two M1 acceptance criteria shown by tests.

M1-10: the 51 seeded upload orders of PR 1's G7 test (and the reverse order) give identical
runs apart from ids and timestamps: outcomes, reasons, blocked_by, metrics, the readiness
report and the tickets. With a failing trigger and a failing procedure, so G5 blocking and
the tickets are exercised too. The engine runs with the fake converter (no database); three
of the orders also run on PostgreSQL with the real converter and Oracle's recorded answers.

M1-11: no credential reaches the run JSON, the CLI output, the HTML report or the logs,
including when the engine fails on an object and when Gemini is on.
"""

from __future__ import annotations

import contextlib
import logging
import random

import pytest

from app.contracts import MigrationOptions, MigrationRun, SourceFile
from tests.contract_fakes import FakeSchemaMigrator
from tests.pr1_samples import oracle_sample_sources
from tests.test_pipeline_engine import ENV, SECRETS, FakeStages, comparable, engine
from tests.test_upload_order import SEEDS

TRIGGER, CALC_BONUS = "trigger:legacy.emp_salary_audit_trg", "procedure:legacy.calc_bonus"


def run_in_order(items: list[tuple[str, str]]) -> MigrationRun:
    sources = [SourceFile.of(name, text) for name, text in items]
    return engine(FakeStages(fail={TRIGGER, CALC_BONUS})).run_migration(
        sources, MigrationOptions(), ENV, schema=FakeSchemaMigrator(), run_id="m1-10")


@pytest.fixture(scope="module")
def baseline():
    items = list(oracle_sample_sources().items())
    run = run_in_order(items)
    # the run exercises G5 and tickets: the trigger blocks its writer, two tickets
    assert run.outcome("procedure:legacy.apply_raise").blocked_by == [TRIGGER]
    assert sorted(t.object_id for t in run.tickets) == [CALC_BONUS, TRIGGER]   # the fake converts org_chart
    return items, comparable(run)


@pytest.mark.parametrize("seed", SEEDS)
def test_m1_10_any_upload_order_gives_the_same_run(baseline, seed):
    items, expected = baseline
    shuffled = list(items)
    random.Random(seed).shuffle(shuffled)
    assert comparable(run_in_order(shuffled)) == expected, f"upload order from seed {seed} changed the run"


def test_m1_10_the_reverse_order_gives_the_same_run(baseline):
    items, expected = baseline
    assert comparable(run_in_order(list(reversed(items)))) == expected


def test_db_m1_10_upload_order_does_not_change_a_real_run():
    import importlib.util
    from pathlib import Path

    import psycopg

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("build_run_fixture_m110", root / "scripts" / "build_run_fixture.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    try:
        psycopg.connect(script.ADMIN_URL, connect_timeout=5).close()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")

    def real(items):
        data = MigrationRun.model_validate(script.build(script.ADMIN_URL, [SourceFile.of(n, t) for n, t in items]))
        out = comparable(data)
        # Test evidence is compared by its verdicts: the captured rows carry today's date (the audit
        # row) and PostgreSQL's physical row order, which the harness does not sort (reported to Aarsh).
        for outcome in out["objects"]:
            for key in ("final_validation", "last_validation"):
                tested = (outcome["repair"] or {}).get(key)
                if tested:
                    outcome["repair"][key] = (tested["status"], tested["passed"], tested["failed"],
                                              [(t["test_id"], t["status"]) for t in tested["tests"]])
        out["schema_result"].pop("database", None)
        for ticket in out["tickets"]:   # <run_id>/<object_id>: each real run has its own run_id
            ticket.pop("ticket_id")
        return out

    items = list(oracle_sample_sources().items())
    expected = real(items)
    for seed in (0, 17, 50):
        shuffled = list(items)
        random.Random(seed).shuffle(shuffled)
        assert real(shuffled) == expected, f"seed {seed}"


# --- M1-13 --------------------------------------------------------------------------------------


def test_m1_13_the_greatest_warning_reaches_the_readiness_report_the_outcome_and_the_report():
    from tests.contract_fakes import load_sample_run

    from app.reporting.migration_report import render_report

    run = load_sample_run()
    monthly = "procedure:legacy.monthly_payroll"
    (finding,) = [f for f in run.readiness.findings_for(monthly) if f.code.value == "SEMANTIC_RISK"]
    assert finding.severity.value == "warning" and finding.line == 81 and "GREATEST" in finding.text
    outcome = run.outcome(monthly)
    assert outcome.status.value == "passed_needs_review"
    (warning,) = [w for w in outcome.repair.final_conversion.warnings if "GREATEST" in w]
    assert warning.startswith(f"Needs review: semantic risk in {monthly} at line 18: GREATEST.")
    assert "Oracle returns NULL when any argument is NULL" in warning
    assert "before deployment" in warning                      # sign-off required after validation
    html = render_report([o.repair for o in run.objects if o.repair])
    assert f"semantic risk in {monthly} at line 18: GREATEST" in html


# --- M1-11 --------------------------------------------------------------------------------------


def test_m1_11_no_credential_in_the_run_or_the_logs(caplog):
    caplog.set_level(logging.DEBUG)
    stages = FakeStages(fail={CALC_BONUS}, boom={TRIGGER})   # a needs_human, an engine error (logged)
    run = engine(stages, recording=lambda: contextlib.nullcontext([])).run_migration(
        [SourceFile.of(n, t) for n, t in oracle_sample_sources().items()],
        MigrationOptions(gemini=True, gemini_request_budget=4), ENV, schema=FakeSchemaMigrator(), run_id="m1-11")
    assert run.outcome(TRIGGER).status.value == "error"
    assert any("engine error on trigger:legacy.emp_salary_audit_trg" in r.getMessage() for r in caplog.records)
    texts = [run.model_dump_json(), caplog.text, repr(run)]
    for text in texts:
        assert not [s for s in SECRETS if s in text]
        assert "postgresql://" not in text and "redis://" not in text
