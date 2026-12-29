"""Randomised (property-based) runs of the pipeline on generated Oracle uploads.

Each seed gives one valid Oracle upload (backend/tests/randomised/generator.py), maybe with controlled
faults; the upload runs through the real analysis and pipeline on throwaway databases on the
PostgreSQL server in PV_TEST_ADMIN_URL (backend/tests/randomised/harness.py), and four properties
are checked: no object passes with a missing, wrong or unchecked dependency; no run crashes; every
uploaded object has one outcome; the result is the same twice and in reversed file order. See docs/randomised-testing.md.

For every failure it prints the seed, the property and a minimised reproduction (the generated upload
shrunk, deterministically, to the smallest one that still fails the same way). Failures are grouped
by cause at the end. Development only: no live Oracle, no Gemini.

From the repo root:
    PV_ENV=development PV_TEST_ADMIN_URL=postgresql://USER:PASSWORD@localhost:PORT/postgres \
        python scripts/fuzz_pipeline.py --seeds 1..200
    python scripts/fuzz_pipeline.py --seeds 7,19 --show        # print the generated files
    python scripts/fuzz_pipeline.py --seeds 1..500 --no-shrink --json fuzz.json

Exit status: 0 when every property held, 1 when any failed, 2 for bad arguments.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))


def parse_seeds(text: str) -> list[int]:
    """'1..20', '3,9,12' or a mix ('1..5,40'); in the order given, without repeats."""
    seeds: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if ".." in part:
            low, high = (int(x) for x in part.split("..", 1))
            if high < low:
                raise ValueError(f"empty range {part!r}")
            values = range(low, high + 1)
        else:
            values = [int(part)]
        seeds.extend(v for v in values if v not in seeds)
    if not seeds:
        raise ValueError("no seeds")
    return seeds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", required=True, help="e.g. 1..200 or 3,9,12")
    parser.add_argument("--no-determinism", action="store_true", help="one run per seed (skip property 4)")
    parser.add_argument("--no-shrink", action="store_true", help="report failures without minimising them")
    parser.add_argument("--shrink-budget", type=int, default=300, help="most checks spent shrinking one failure")
    parser.add_argument("--show", action="store_true", help="print each generated upload")
    parser.add_argument("--routine-endings", action="store_true",
                        help="also write routines with a plain END; or on one line (loses package members until #68)")
    parser.add_argument("--json", type=Path, help="write every result to this file")
    args = parser.parse_args(argv)
    try:
        seeds = parse_seeds(args.seeds)
    except ValueError as exc:
        parser.error(str(exc))
    if os.getenv("PV_ENV") != "development":
        print("PV_ENV=development is required (throwaway databases with the test-suite role passwords).",
              file=sys.stderr)
        return 2
    if not os.getenv("PV_TEST_ADMIN_URL"):
        print("Set PV_TEST_ADMIN_URL to a superuser on a throwaway PostgreSQL server.", file=sys.stderr)
        return 2
    logging.getLogger("sqlglot").setLevel(logging.ERROR)

    from tests.randomised.generator import generate
    from tests.randomised.harness import check, fails_like, shrink

    started = time.monotonic()
    failures, results = [], []
    coverage, by_variant = Counter(), Counter()
    clean_misses: dict[tuple[str, str, str], list[int]] = defaultdict(list)   # not a property: false failures
    siblings: dict[int, list[str]] = {}         # an observation, not a property (see uncompilable_siblings)
    first_by_cause: dict[tuple[str, str], int] = {}
    for seed in seeds:
        upload = generate(seed, routine_endings=args.routine_endings)
        if args.show:
            print(f"===== seed {seed}")
            for name, text in upload.files():
                print(f"----- {name}\n{text}")
        found, facts = check(upload, determinism=not args.no_determinism)
        bad = facts["must_not_pass"]
        for object_id, step in upload.faults():
            if object_id in facts["statuses"]:
                reached = "reached validation" if facts["reached"].get(object_id) else "stopped before validation"
                by_variant[(step.variant, facts["statuses"][object_id], reached)] += 1
        for object_id, status in facts["statuses"].items():
            group = "bad" if object_id in bad else "clean"
            what = "tables and sequences" if object_id.split(":")[0] in ("table", "sequence") else \
                "packages" if object_id.startswith("package:") else "code"
            coverage[(group, what, status)] += 1
            if group == "clean" and status != "passed" and not object_id.startswith("package:"):
                why = re.sub(r"\b[a-z_]+:[\w.$#]+", "<object>", facts["reasons"].get(object_id, ""))
                why = re.sub(r"\d+", "N", why)[:150]
                clean_misses[(object_id.split(":")[0], status, why)].append(seed)
        passed = [o for o in facts["uncompilable_siblings"] if facts["statuses"].get(o) == "passed"]
        if passed:
            siblings[seed] = passed
        results.append({"seed": seed, "failures": [f.__dict__ for f in found], "run_status": facts["run_status"],
                        "crash": facts["crash"], "statuses": facts["statuses"], "must_not_pass": bad,
                        "plan_refused": facts["plan_refused"], "problems": facts["problems"],
                        "order_only": facts.get("order_only", False), "reached": facts.get("reached", {}),
                        "reasons": facts.get("reasons", {}), "digest": facts.get("digest"),
                        "uncompilable_siblings_passed": passed,
                        "faults": [[o, st.fault, st.variant] for o, st in upload.faults()]})
        mark = "ok" if not found else f"{len(found)} FAILED"
        print(f"seed {seed}: {mark} ({facts['run_status']}, {len(facts['statuses'])} objects, {len(bad)} must not pass)",
              flush=True)
        for failure in found:
            print(f"  {failure.line()}")
            failures.append(failure)
            key = (failure.property, failure.cause)
            if args.no_shrink or key in first_by_cause:
                first_by_cause.setdefault(key, seed)
                continue
            first_by_cause[key] = seed
            small, checks = shrink(upload, fails_like(failure), budget=args.shrink_budget)
            print(f"  minimised reproduction ({checks} checks; seed {seed}, property {failure.property}):")
            for name, text in small.files():
                print(f"  ----- {name}")
                print("\n".join(f"  | {line}" for line in text.rstrip().splitlines()))
            results[-1].setdefault("minimised", {})[failure.cause] = small.files()

    elapsed = time.monotonic() - started
    print(f"\n{len(seeds)} seeds in {elapsed:.0f} s ({elapsed / len(seeds):.1f} s a seed); "
          f"{len(failures)} failures in {len({f.seed for f in failures})} seeds")
    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for failure in failures:
        if failure.seed not in groups[(failure.property, failure.cause)]:
            groups[(failure.property, failure.cause)].append(failure.seed)
    for (prop, cause), group in sorted(groups.items(), key=lambda item: (item[0][0], -len(item[1]))):
        shown = ", ".join(map(str, group[:15])) + (" ..." if len(group) > 15 else "")
        print(f"  {prop} | {cause}: {len(group)} seeds ({shown})")
    for group, title in (("bad", "objects that must not pass"), ("clean", "the other objects")):
        print(f"outcomes of {title}:")
        for what in ("code", "packages", "tables and sequences"):
            print(f"  {what}: {dict(sorted((s, n) for (g, w, s), n in coverage.items() if (g, w) == (group, what)))}")
    print(f"passed, but in a package whose body Oracle would refuse because of a sibling (not a property): "
          f"{sum(map(len, siblings.values()))} in {len(siblings)} seeds ({', '.join(map(str, siblings))})")
    print("objects with a fault of their own, by fault variant:")
    for (variant, status, reached), n in sorted(by_variant.items()):
        print(f"  {variant}: {n} {status}, {reached}")
    print("objects without a fault that did not pass (not a property; packages left out), by reason:")
    for (kind, status, why), group in sorted(clean_misses.items(), key=lambda item: -len(item[1])):
        shown = ", ".join(map(str, sorted(set(group))[:10]))
        print(f"  {len(group)} {kind} {status}: {why} (seeds {shown})")
    if args.json:
        args.json.write_text(json.dumps({"seeds": seeds, "seconds": round(elapsed), "results": results},
                                        indent=1, default=str), encoding="utf-8")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
