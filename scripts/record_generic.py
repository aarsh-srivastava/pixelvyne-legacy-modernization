"""Record Oracle's answers for the M2 generated tests (DRAFT prototype, not for merge).

Reads the Oracle .sql files, samples the source data the generator needs from Oracle (keys and
dates), generates the cases (app/validation/generic.py) and runs each one twice on Oracle,
each run in its own rolled-back transaction: nothing is committed. Writes the recording only
when every case gave the same result both times (sequence-fed columns aside, as in
run_edge_cases.py --record) and none hit a harness error.

From the repo root, after scripts/seed_oracle.py (Oracle running in Docker):
    python scripts/record_generic.py                         # samples/oracle -> reports/generic_corpus.json
    python scripts/record_generic.py path/to/sql -o reports/x.json

Connection from the environment, with run_repair.py's laptop defaults: ORACLE_DSN, ORACLE_USER,
ORACLE_PASSWORD. Never printed or written. No PostgreSQL, no Gemini.

Exit codes: 0 recorded; 1 not recorded (unstable or harness errors, listed); 2 nothing was run.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.contracts import ObjectType  # noqa: E402
from app.parsers.oracle_parser import parse_sources  # noqa: E402
from app.validation import edge_corpus, generic  # noqa: E402

HOST_DEFAULTS = {"ORACLE_DSN": "localhost:1521/FREEPDB1", "ORACLE_USER": "legacy", "ORACLE_PASSWORD": "legacy"}
ORACLE_CALL_TIMEOUT_MS = 30_000


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", nargs="?", type=Path, default=ROOT / "samples" / "oracle")
    parser.add_argument("-o", "--out", type=Path, default=ROOT / "reports" / "generic_corpus.json")
    parser.add_argument("--seed", type=int, default=generic.DEFAULT_SEED)
    parser.add_argument("--per-object", type=int, default=generic.DEFAULT_PER_OBJECT)
    args = parser.parse_args(argv)
    if not args.folder.is_dir():
        print(f"{args.folder} is not a folder. Nothing was run.")
        return 2
    sources = {p.relative_to(args.folder).as_posix(): p.read_text(encoding="utf-8")
               for p in sorted(args.folder.rglob("*.sql"))}
    objects = parse_sources(sources)
    by_id = {o.object_id: o for o in objects}
    tables = sorted(o.name.lower() for o in objects if o.type == ObjectType.TABLE)
    columns = generic.columns_of(objects)

    import oracledb

    from app.validation.harness import _guarded
    from app.validation.oracle_runner import run_oracle  # also makes Oracle numbers Decimal

    def env(name: str) -> str:
        return os.getenv(name, HOST_DEFAULTS[name])

    try:
        ora = oracledb.connect(user=env("ORACLE_USER"), password=env("ORACLE_PASSWORD"), dsn=env("ORACLE_DSN"))
    except oracledb.Error as exc:
        print(f"Could not connect to Oracle ({type(exc).__name__}). Is the Oracle container running? Nothing was run.")
        return 2
    ora.call_timeout = ORACLE_CALL_TIMEOUT_MS
    try:
        data = generic.sample_data(ora.cursor(), generic.sample_columns(objects))
        ora.rollback()
        generated = generic.generate(objects, columns, data, seed=args.seed, per_object=args.per_object)
        cases = generic.all_cases(generated)
        print(f"Oracle {ora.version}: {len(cases)} generated case(s) for {len(generated)} object(s).")
        first, second = {}, {}
        for n, case in enumerate(cases, 1):
            obj = by_id[case.object_id]
            first[case.test_id] = _guarded("oracle", run_oracle, ora, obj, case, tables, by_id)
            second[case.test_id] = _guarded("oracle", run_oracle, ora, obj, case, tables, by_id)
            if n % 20 == 0:
                print(f"  {n}/{len(cases)}", flush=True)
        version = ora.version
    finally:
        ora.close()

    from app.validation.triage import unstable_cases   # same check as run_edge_cases.py --record

    unstable = sorted(unstable_cases(cases, first, second))
    harness = sorted(k for k, r in first.items() if r.error and r.error.code == "HARNESS")
    per_object = Counter(by_id[c.object_id].name for c in cases)
    errors = Counter(by_id[c.object_id].name for c in cases if first[c.test_id].error)
    print(f"\n{'object':22} {'cases':>5} {'Oracle errors':>14}")
    for name in sorted(per_object):
        print(f"{name:22} {per_object[name]:>5} {errors[name]:>14}")
    if unstable or harness:
        print(f"\nNOT recorded: {len(unstable)} case(s) differ between the two Oracle runs {unstable}; "
              f"{len(harness)} harness error(s) {harness}.")
        from app.validation.triage import same_oracle_result

        by_case = {c.test_id: c for c in cases}
        for k in unstable:
            print(f"  {k} inputs {by_case[k].inputs}: {same_oracle_result(by_case[k], first[k], second[k])[1][:300]}")
        for k in harness:
            print(f"  {k}: {first[k].error.message[:200]}")
        # both runs of every refused case, so the difference can be looked at (results only: no connection details)
        details = args.out.with_name(args.out.stem + ".not_recorded.json")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        import json

        body = {k: {"inputs": edge_corpus._encode(by_case[k].inputs),
                    "first": edge_corpus._encode(first[k].model_dump(exclude={"duration_ms"})),
                    "second": edge_corpus._encode(second[k].model_dump(exclude={"duration_ms"}))}
                for k in sorted({*unstable, *harness})}
        details.write_text(json.dumps(body, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"Both Oracle runs of each refused case: {details}")
        return 1
    header = generic.expected_header(cases, seed=args.seed, per_object=args.per_object, sources=sources, data=data)
    header.update({"oracle_version": version, "recorded_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    args.out.parent.mkdir(parents=True, exist_ok=True)
    edge_corpus.save(args.out, header, first)
    print(f"\nRecorded {len(first)} Oracle results (each run twice, stable) to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
