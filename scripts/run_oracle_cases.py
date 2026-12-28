"""Run the Oracle case collection (backend/tests/oracle_cases) and report what PixelVyne does with each object.

Diagnostic only: it fixes nothing and changes no product code. Every case goes through the real analysis
(orchestration.pipeline.analyse); with --pipeline, also through PipelineEngine.run_migration on a throwaway
PostgreSQL database per case (rules only, Gemini off, Oracle's answers written by hand in the case). Each
database is dropped afterwards. No Oracle, no Gemini, no network.

From the repo root:
    PV_ENV=development PV_TEST_ADMIN_URL=postgresql://user:pw@localhost:5440/postgres \\
        python scripts/run_oracle_cases.py --pipeline -o oracle-cases.json
    python scripts/run_oracle_cases.py --only dn-001,dn-002 --pipeline
    python scripts/run_oracle_cases.py --pipeline --no-hand-tests   # as an ordinary upload: no object has tests
    python scripts/run_oracle_cases.py --pipeline --markdown   # the per-case table for the findings document
    python scripts/run_oracle_cases.py --manifest          # rewrite backend/tests/oracle_cases/manifest.json

The output is deterministic: the same code and cases give the same JSON (no times, no random names).
PV_TEST_ADMIN_URL must be a superuser on a throwaway PostgreSQL 16 server: the restricted roles' passwords are
reset there, as the test suite does. Run it only when no test suite uses the same server.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("PV_ENV", "development")

from tests.oracle_cases import runner  # noqa: E402
from tests.oracle_cases.catalogue import CATEGORIES, MANIFEST, load_cases, manifest  # noqa: E402

_DATABASE = re.compile(r"pv_oc_[0-9a-f]{10}")


def _scrub(value):
    """The throwaway database's random name replaced, so the output does not change from run to run."""
    if isinstance(value, str):
        return _DATABASE.sub("<target>", value)
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    return value


def run(cases, *, pipeline: bool, admin_url: str | None, hand_tests: bool = True, progress=None) -> dict:
    results = {}
    for i, case in enumerate(cases, start=1):
        if progress:
            progress(f"[{i}/{len(cases)}] {case.id}")
        seen = runner.observe_analysis(case)
        entry = {"category": case.category, "title": case.title, "uncertain": bool(case.uncertain),
                 "expect": dict(case.expect), "analysis": seen,
                 "analysis_verdicts": [list(v) for v in runner.judge_analysis(case, seen)]}
        if pipeline:
            observed = _scrub(runner.observe_pipeline(case, admin_url, hand_tests=hand_tests))
            entry["pipeline"] = observed
            entry["pipeline_verdicts"] = [list(v) for v in runner.judge_pipeline(case, observed)]
        verdicts = [runner.Verdict(*v) for v in entry["analysis_verdicts"] + entry.get("pipeline_verdicts", [])]
        entry["worst"] = runner.worst(verdicts)
        results[case.id] = entry
    return results


def summary(results: dict) -> dict:
    by_category = {k: Counter() for k in CATEGORIES}
    statuses, no_rule, unproven = Counter(), [], []
    for case_id, entry in results.items():
        by_category[entry["category"]]["cases"] += 1
        by_category[entry["category"]][entry["worst"] or "as_expected"] += 1
        for object_id, outcome in (entry.get("pipeline") or {}).get("objects", {}).items():
            statuses[outcome["status"]] += 1
            if runner.no_rule_refusal(outcome):
                no_rule.append(f"{case_id} {object_id}")
            if outcome["status"] == "passed_needs_review":
                unproven.append(f"{case_id} {object_id}")
    return {"cases": len(results), "by_category": {k: dict(sorted(v.items())) for k, v in by_category.items()},
            "verdicts": dict(sorted(Counter(e["worst"] or "as_expected" for e in results.values()).items())),
            "object_statuses": dict(sorted(statuses.items())),
            "stopped_for_a_missing_rule": len(no_rule), "ended_passed_needs_review": unproven}


def markdown(results: dict) -> str:
    lines = ["| Case | Category | Expected | Observed | Verdict |", "| --- | --- | --- | --- | --- |"]
    for case_id, entry in results.items():
        observed = (entry.get("pipeline") or {}).get("objects", {})
        expected = ", ".join(f"{o.split(':', 1)[1]}={c}" for o, c in entry["expect"].items()) or "upload refused"
        got = ", ".join(f"{o.split(':', 1)[1]}={v['status']}" for o, v in observed.items())
        if not got:
            got = entry["analysis"].get("input", "") or "crash"
            if "pipeline" in entry and "crash" in entry["pipeline"]:
                got = "crash"
        lines.append(f"| {case_id} | {entry['category']} | {expected} | {got} | {entry['worst'] or 'as expected'} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pipeline", action="store_true", help="also run each case through the pipeline on PostgreSQL")
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--no-hand-tests", action="store_true",
                        help="run the pipeline without the cases' tests, as an ordinary upload runs (nothing can pass)")
    parser.add_argument("-o", "--output", type=Path, help="write the JSON results here")
    parser.add_argument("--markdown", action="store_true", help="print the per-case table instead of the summary")
    parser.add_argument("--manifest", action="store_true", help="rewrite oracle_cases/manifest.json from the case files")
    args = parser.parse_args(argv)

    cases = load_cases()
    if args.manifest:
        MANIFEST.write_text(json.dumps(manifest(cases), indent=1) + "\n", encoding="utf-8")
        print(f"{MANIFEST.name}: {len(cases)} cases")
        return 0
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c.id in wanted]
    admin_url = os.environ.get("PV_TEST_ADMIN_URL")
    if args.pipeline and not admin_url:
        parser.error("--pipeline needs PV_TEST_ADMIN_URL (a superuser on a throwaway PostgreSQL server)")
    results = run(cases, pipeline=args.pipeline, admin_url=admin_url, hand_tests=not args.no_hand_tests,
                  progress=lambda text: print(text, file=sys.stderr, flush=True))
    report = {"summary": summary(results), "cases": results}
    if args.output:
        args.output.write_text(json.dumps(report, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    if args.markdown:
        print(markdown(results), end="")
    else:
        print(json.dumps(report["summary"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
