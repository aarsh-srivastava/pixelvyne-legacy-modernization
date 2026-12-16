"""QA #9b (approved 11 Dec): what people read says the problem in plain words, without instructions
for Gemini, internal plan steps or script names. Gemini still receives exactly the same prompt
(its SHA-256 is pinned in test_compat_7d.py). Only reason text changes: routes, statuses and
counts stay as they were, and the not-ready instructions for the operator keep the script names.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.contracts.pipeline import MigrationRun
from app.migration.converter import GEMINI_STEP
from app.migration.features import CONNECT_BY_PATH_DETAIL, CONNECT_BY_PATH_HINT, Handling, detect_features
from app.migration.prepared_target import RESET_HINT, ROLES_HINT
from app.reporting.run_report import render_run_report

FIXTURE = Path(__file__).with_name("fixtures") / "migration_run_sample.json"
RUN = MigrationRun.model_validate(json.loads(FIXTURE.read_text(encoding="utf-8")))

#: Words that are for Gemini, for the plan or for the operator, never for a reader of a run.
NOT_FOR_PEOPLE = ("do not create any function", "has_sep", "connect_by_path_checked", "Stage 2, step 6",
                  "setup_target_roles.py", CONNECT_BY_PATH_HINT[:60])


def _user_facing(run: MigrationRun) -> list[tuple[str, str]]:
    texts = [("schema", o.reason or "") for o in run.schema_result.objects] if run.schema_result else []
    for o in run.objects:
        texts.append((o.object_id, o.reason or ""))
        if o.repair:
            texts.append((o.object_id, o.repair.reason or ""))
            texts += [(o.object_id, a.compile_error or "") for a in o.repair.attempts]
            if o.repair.final_conversion:
                texts.append((o.object_id, o.repair.final_conversion.compile_error or ""))
    texts += [("readiness", f.detail) for f in run.readiness.findings]
    for t in run.tickets:
        texts += [(t.object_id, t.route_reason.reason), (t.object_id, t.evidence.last_error or "")]
    return texts


@pytest.mark.parametrize("words", NOT_FOR_PEOPLE)
def test_no_reason_in_the_sample_run_carries_gemini_plan_or_script_words(words):
    found = [where for where, text in _user_facing(RUN) if words in text]
    assert not found, (words, found)


@pytest.mark.parametrize("words", NOT_FOR_PEOPLE)
def test_nor_does_the_downloadable_report(words):
    assert words not in render_run_report(RUN)


def test_the_connect_by_finding_reads_plainly_and_gemini_still_gets_its_hint():
    org = next(o for o in RUN.objects if o.object_id == "view:legacy.org_chart")
    from app.parsers.oracle_parser import parse_sources

    sources = {p.name: p.read_text(encoding="utf-8")
               for p in sorted((Path(__file__).resolve().parents[2] / "samples" / "oracle").glob("*.sql"))}
    view = next(o for o in parse_sources(sources) if o.object_id == org.object_id)
    [finding] = [f for f in detect_features(view.source_code).by_handling(Handling.LLM) if f.feature == "CONNECT_BY"]
    assert finding.detail == CONNECT_BY_PATH_DETAIL
    assert finding.prompt_text == f"hierarchical query (CONNECT BY); {CONNECT_BY_PATH_HINT}"
    assert CONNECT_BY_PATH_DETAIL in org.reason and "Needs the Gemini fallback." in org.reason


def test_a_connect_by_without_the_path_function_has_no_separate_prompt_line():
    report = detect_features("SELECT emp_id FROM employees START WITH manager_id IS NULL "
                             "CONNECT BY PRIOR emp_id = manager_id")
    [finding] = [f for f in report.findings if f.feature == "CONNECT_BY"]
    assert finding.prompt_text == finding.detail == "hierarchical query (CONNECT BY)"


def test_the_gemini_step_has_no_internal_plan_number():
    assert GEMINI_STEP == "the Gemini fallback"


def test_the_operator_still_gets_the_script_names_when_the_target_is_not_ready():
    assert "setup_target_roles.py" in ROLES_HINT and "setup_target_roles.py" in RESET_HINT


def test_routes_statuses_and_counts_are_as_before():
    # The sample's committed outcome: QA #9b changes words only.
    assert RUN.metrics.objects.model_dump() == {"passed": 13, "passed_needs_review": 1, "needs_human": 1, "not_converted": 1,
                                   "error": 0}
    routes = {o.object_id: o.route.value for o in RUN.objects}
    assert routes["view:legacy.org_chart"] == "gemini"
    assert sorted(routes.values()).count("rules") == 8 and sorted(routes.values()).count("schema") == 6
    assert sorted(routes.values()).count("none") == 1      # the package: never deployed on its own (D1)
