"""org_chart Option C (8 Dec): a human fix is also judged by its object's Oracle-recorded generated cases.

Before: the product's fix check used the run's tests, golden only in recorded mode, so a view that returns
rows where Oracle raises ORA-30004 (DEF-7c-1) was stored as "verified, passed its 1 test(s)". Now the
fixed object's golden tests plus its in-contract generated cases are run, the generated ones judged
against edge_corpus.json (recorded on Oracle 23.26.3, 16 Nov), when the upload is the recorded sample.
Runs, their results and the objects a fix re-tests are unchanged.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import psycopg
import pytest

from app.contracts import SourceFile, TestStatus, TicketStatus
from app.contracts.models import IRObject, ObjectType
from app.orchestration import stages
from app.validation import edge_corpus
from app.validation.edge_catalogue import KNOWN_NON_PASSES
from app.validation.golden_tests import ORG_CHART, golden_tests_for

ROOT = Path(__file__).resolve().parents[2]
DEF_7C_1 = "gen-oc-hierarchy-cef703cf"
#: My own earlier fix (7 Dec QA): a plain recursive CTE, no separator check. It was stored as "verified".
PLAIN_CTE = """CREATE OR REPLACE VIEW org_chart AS
WITH RECURSIVE t AS (
  SELECT emp_id, full_name, manager_id, 1 AS depth, ' > ' || full_name AS reporting_line
    FROM employees WHERE manager_id IS NULL
  UNION ALL
  SELECT e.emp_id, e.full_name, e.manager_id, t.depth + 1, t.reporting_line || ' > ' || e.full_name
    FROM employees e JOIN t ON e.manager_id = t.emp_id)
SELECT emp_id, full_name, manager_id, depth, reporting_line FROM t;"""


def _sample(change: str | None = None) -> list[SourceFile]:
    out = []
    for p in sorted((ROOT / "samples" / "oracle").glob("*.sql")):
        text = p.read_text(encoding="utf-8") + ("\n-- changed\n" if p.name == change else "")
        out.append(SourceFile(name=p.name, text=text, sha256=hashlib.sha256(text.encode()).hexdigest()))
    return out


# --- which cases a fix is judged by -------------------------------------------------------------------

def test_a_fix_of_the_sample_is_judged_by_golden_plus_recorded_generated_cases():
    cases = stages.fix_check_cases(ORG_CHART, _sample())
    ids = [c.test_id for c in cases]
    assert ids[: len(golden_tests_for(ORG_CHART))] == [c.test_id for c in golden_tests_for(ORG_CHART)]  # golden first
    assert DEF_7C_1 in ids                                    # a translation defect stays in: a fix must cure it
    assert all(c.generation.in_contract for c in cases if c.generation)
    corpus, why = stages._edge_recording()
    assert why is None and all(c.test_id in corpus.results for c in cases if c.generation)


def test_cases_no_fix_could_pass_are_left_out():
    gaps = [k for k, (kind, _) in KNOWN_NON_PASSES.items() if kind != "translation_defect"]
    assert gaps, "the catalogue lists at least one harness-side gap"
    for object_id in ("procedure:legacy.calc_bonus", "function:legacy.get_emp_grade", "procedure:legacy.apply_raise"):
        cases = stages.fix_check_cases(object_id, _sample())
        assert not {c.test_id for c in cases} & set(gaps)
        assert all(c.generation.in_contract for c in cases if c.generation)   # out-of-contract: not a fix's job


def test_any_other_upload_keeps_the_golden_tests_only():
    golden = [c.test_id for c in golden_tests_for(ORG_CHART)]
    assert [c.test_id for c in stages.fix_check_cases(ORG_CHART, _sample(change="07_views.sql"))] == golden
    assert [c.test_id for c in stages.fix_check_cases(ORG_CHART, _sample()[:-1])] == golden   # a file missing
    assert [c.test_id for c in stages.fix_check_cases(ORG_CHART, None)] == golden


def test_windows_line_endings_are_still_the_recorded_sample():
    crlf = [s.model_copy(update={"text": s.text.replace("\n", "\r\n")}) for s in _sample()]
    assert stages.recording_applies_to(crlf)


# --- a recording that cannot be trusted fails closed ----------------------------------------------------

def _tampered_corpus(tmp_path, monkeypatch):
    body = json.loads(edge_corpus.DEFAULT_CORPUS.read_text(encoding="utf-8"))
    body["results"][DEF_7C_1]["error"] = None          # "Oracle returned rows": not what was recorded
    path = tmp_path / "edge_corpus.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    monkeypatch.setattr(edge_corpus, "DEFAULT_CORPUS", path)


def test_a_changed_recording_is_not_used(tmp_path, monkeypatch):
    _tampered_corpus(tmp_path, monkeypatch)
    corpus, why = stages._edge_recording()
    assert corpus is None and "checksum" in why


def test_without_a_usable_recording_a_generated_case_is_an_error_never_a_pass(tmp_path, monkeypatch):
    _tampered_corpus(tmp_path, monkeypatch)

    class Runner:          # no database: the PostgreSQL side becomes a harness error, which is fine here
        def rollback(self):
            pass

    obj = IRObject.model_construct(object_id=ORG_CHART, type=ObjectType.VIEW, name="org_chart")
    case = next(c for c in stages.fix_check_cases(ORG_CHART, _sample()) if c.test_id == DEF_7C_1)
    result = stages.recorded_validate(Runner(), {ORG_CHART: obj}, ["employees"])(obj, [case], 1)
    [outcome] = result.tests
    assert outcome.status is TestStatus.ERROR and "no recorded Oracle answer" in outcome.source.error.message


# --- end to end on PostgreSQL: the product's fix check ---------------------------------------------------

def _admin_url() -> str:
    from tests.target_pg import ADMIN_URL, _admin_connect

    try:
        _admin_connect().close()
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    return ADMIN_URL


def _check(code: str):
    from app.orchestration.demo_engine import run_demo_migration, verify_demo_fix

    admin, sources, run_id = _admin_url(), _sample(), f"pv-optc-{uuid.uuid4().hex[:8]}"
    run = run_demo_migration(sources, admin_url=admin, pv_env="development", run_id=run_id)
    ticket = next(t for t in run.tickets if t.object_id == ORG_CHART)
    return verify_demo_fix(sources, run_id=run_id, ticket_id=ticket.ticket_id, fixed_code=code,
                           admin_url=admin, pv_env="development")


def test_db_the_plain_cte_fix_is_no_longer_verified():
    checked = _check(PLAIN_CTE)
    assert checked.status is TicketStatus.STILL_NEEDS_INTERVENTION, checked.reason
    outcomes = {o.test_id: o.status for o in checked.fix.final_validation.tests}
    assert outcomes["oc-01"] is TestStatus.PASSED            # the golden test alone would have said "verified"
    assert outcomes[DEF_7C_1] is TestStatus.FAILED            # Oracle raised ORA-30004; the CTE returns rows


def test_db_the_fix_using_the_separator_helper_is_verified_by_every_case():
    from tests.test_compat_7d import REFERENCE_VIEW

    checked = _check(REFERENCE_VIEW)
    assert checked.status is TicketStatus.VERIFIED, checked.reason
    tests = checked.fix.final_validation.tests
    assert {t.test_id for t in tests} == {c.test_id for c in stages.fix_check_cases(ORG_CHART, _sample())}
    assert len(tests) > len(golden_tests_for(ORG_CHART)) and all(t.status is TestStatus.PASSED for t in tests)
    assert f"passed its {len(tests)} test(s)" in checked.reason
