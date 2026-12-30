"""Record Oracle's answers for the M2 generated tests (DRAFT prototype, not for merge).

Reads the Oracle .sql files, samples the source data the generator needs from Oracle (keys and
dates), generates the cases (app/validation/generic.py) and runs the whole set twice on Oracle,
each run in its own rolled-back transaction: nothing is committed. After a case that ends in an
error, the next one gets a fresh session. Writes the recording only
when every case gave the same result both times (sequence-fed columns aside, as in
run_edge_cases.py --record) and none hit a harness error.

ONLY EVER AGAINST A THROWAWAY ORACLE COPY, NEVER A PRODUCTION SOURCE DATABASE (decision 7). The
recorder refuses to start unless the schema holds the marker table PV_DISPOSABLE_COPY, which only
scripts/seed_oracle.py creates. It prints where it connected (host and service, no user or
password) before it runs anything.

From the repo root, after scripts/seed_oracle.py (Oracle running in Docker):
    python scripts/record_generic.py                         # samples/oracle -> reports/generic_corpus.json
    python scripts/record_generic.py path/to/sql -o reports/x.json

Connection from the environment, with run_repair.py's laptop defaults: ORACLE_DSN, ORACLE_USER,
ORACLE_PASSWORD. Never printed or written. No PostgreSQL, no Gemini.

Exit codes: 0 recorded; 1 not recorded (unstable or harness errors, listed); 2 nothing was run
(including: not a throwaway copy).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import os
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.migration.features import quoted_case_names  # noqa: E402
from app.migration.table_reach import with_unseen_uses  # noqa: E402
from app.migration.table_support import tables_that_cannot_migrate  # noqa: E402
from app.orchestration.pipeline import failure_paths  # noqa: E402
from app.orchestration.stages import _tables as watched_tables  # noqa: E402
from app.parsers.dependency_analyzer import analyze_dependencies  # noqa: E402
from app.parsers.oracle_parser import parse_sources  # noqa: E402
from app.schema.active import schema_map_in_use  # noqa: E402
from app.schema.cli import SchemaMapFileError, add_schema_map_argument, load_schema_map  # noqa: E402
from app.validation import edge_corpus, generic  # noqa: E402

HOST_DEFAULTS = {"ORACLE_DSN": "localhost:1521/FREEPDB1", "ORACLE_USER": "legacy", "ORACLE_PASSWORD": "legacy"}
ORACLE_CALL_TIMEOUT_MS = 30_000
#: Created only by scripts/seed_oracle.py (its MARKER_TABLE); Oracle stores the name upper case.
MARKER_TABLE = "PV_DISPOSABLE_COPY"


def is_disposable_copy(cursor) -> bool:
    """Whether the connected schema holds the throwaway-copy marker table (read-only check)."""
    cursor.execute("SELECT COUNT(*) FROM user_tables WHERE table_name = :t", t=MARKER_TABLE)
    return cursor.fetchone()[0] > 0


def where(dsn: str) -> str:
    """The DSN's host and service only: anything before an '@' (a user or password) is dropped."""
    return dsn.rsplit("@", 1)[-1]


def refused_cases(cases, first, second, objects) -> list[str]:
    """Cases whose two Oracle runs differ, leaving out the noise columns the run itself masks
    (sequence values, the clock: generic.noise_columns), as the comparison does (F12)."""
    from app.validation.triage import unstable_cases   # same check as run_edge_cases.py --record

    return sorted(unstable_cases(cases, first, second, masked_columns=generic.noise_columns(objects)))


PROBE_TIMEOUT_MS = 5_000
#: The error after which a repeat in the same session hung on 23 Nov (DPY-4024). The probe runs
#: only for a case ending in it; any other error says nothing about that hang.
PROBE_CODE = "ORA-01438"


def probe(conn, obj, case, tables, by_id) -> None:
    """Environment check, printed only: run the first case that ended in PROBE_CODE again in the
    same session, with a short timeout. On 23 Nov this repeat hung (DPY-4024) after ORA-01438
    in apply_raise, while a fresh session answered; this shows whether it still does."""
    from app.validation.harness import _guarded
    from app.validation.oracle_runner import run_oracle

    conn.call_timeout = PROBE_TIMEOUT_MS
    started = time.perf_counter()
    again = _guarded("oracle", run_oracle, conn, obj, case, tables, by_id)
    seconds = time.perf_counter() - started
    conn.call_timeout = ORACLE_CALL_TIMEOUT_MS
    code = again.error.code if again.error else "no error"
    print(f"  Probe: {case.test_id} again in the same session after its error: {code} in {seconds:.1f} s "
          f"({'the session is not usable after that error' if code.startswith('DPY-') else 'the session is fine'}).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", nargs="?", type=Path, default=ROOT / "samples" / "oracle")
    parser.add_argument("-o", "--out", type=Path, default=ROOT / "reports" / "generic_corpus.json")
    parser.add_argument("--seed", type=int, default=generic.DEFAULT_SEED)
    parser.add_argument("--per-object", type=int, default=generic.DEFAULT_PER_OBJECT)
    add_schema_map_argument(parser)
    args = parser.parse_args(argv)
    if not args.folder.is_dir():
        print(f"{args.folder} is not a folder. Nothing was run.")
        return 2
    try:
        schema_map = load_schema_map(args.schema_map)
    except SchemaMapFileError as exc:
        print(f"{exc} Nothing was run.")
        return 2
    with schema_map_in_use(schema_map):      # the watched tables, samples and keys follow it (D1, F3)
        return _record(args)


def _record(args) -> int:
    sources = {p.relative_to(args.folder).as_posix(): p.read_text(encoding="utf-8")
               for p in sorted(args.folder.rglob("*.sql"))}
    objects = parse_sources(sources)
    by_id = {o.object_id: o for o in objects}
    # By key (employees, hr.employees), mapped schemas only: never HR's table read as LEGACY's (F3).
    tables = watched_tables(objects)
    columns = generic.columns_of(objects)

    if str(ROOT / "scripts") not in sys.path:      # also when loaded by tests
        sys.path.insert(0, str(ROOT / "scripts"))
    from dev_only import require_non_production, require_oracle_user

    require_non_production("record_generic.py")      # before any Oracle connection (P1)
    require_oracle_user("record_generic.py")
    import oracledb

    from app.validation.harness import _guarded
    from app.validation.oracle_runner import run_oracle  # also makes Oracle numbers Decimal

    def env(name: str) -> str:
        return os.getenv(name, HOST_DEFAULTS[name])

    def reconnect():
        """A fresh session, two tries; None when Oracle cannot be reached (nothing is recorded)."""
        for _attempt in range(2):
            try:
                return connect()
            except oracledb.Error:
                continue
        return None

    def connect():
        conn = oracledb.connect(user=env("ORACLE_USER"), password=env("ORACLE_PASSWORD"), dsn=env("ORACLE_DSN"))
        conn.call_timeout = ORACLE_CALL_TIMEOUT_MS
        return conn

    try:
        ora = connect()
    except oracledb.Error as exc:
        print(f"Could not connect to Oracle ({type(exc).__name__}). Is the Oracle container running? Nothing was run.")
        return 2
    print(f"Connected to {where(env('ORACLE_DSN'))}.")
    try:
        if not is_disposable_copy(ora.cursor()):
            print(f"REFUSED: this schema has no {MARKER_TABLE} table, so it is not known to be a throwaway "
                  "copy. The recorder never runs against a real source database. Load a throwaway copy "
                  "with scripts/seed_oracle.py first. Nothing was run.")
            return 2
        data = generic.sample_data(ora.cursor(), generic.sample_columns(objects),
                                   templates=generic.templates_for(objects))
        ora.rollback()
        # A routine using a table declared with a quoted, case-sensitive name ("Emp") is not recorded: the
        # harness cannot watch or seed that table safely, so its answers would be incomplete (17 Dec).
        quoted = quoted_case_names(objects)
        skipped = {o.object_id: next(d for d in o.depends_on if d in quoted) for o in objects
                   if o.object_id not in quoted and any(d in quoted for d in o.depends_on)}
        for object_id, table in sorted(skipped.items()):
            print(f"  Not recorded: {object_id} uses {table}, declared as {quoted[table]} (quoted, case-sensitive "
                  "names are not supported yet).")
        # The same for what uses any other table that cannot be migrated, or reaches one through other
        # objects, a trigger, a %ROWTYPE or a cascading delete (28 Dec): the run blocks it, by the same reach.
        unusable = tables_that_cannot_migrate(objects)
        reach = with_unseen_uses(objects, analyze_dependencies(objects)) if unusable else None
        schema_kinds = {o.object_id for o in objects if o.type.value in ("table", "sequence")}
        for table, why in sorted(unusable.items()):
            for object_id, path in sorted(failure_paths(reach, table).items()):
                if object_id in skipped or object_id in schema_kinds:
                    continue
                skipped[object_id] = table
                through = f" (through {', '.join(path[1:-1])})" if path[1:-1] else ""
                print(f"  Not recorded: {object_id} uses {table}{through}, which cannot be migrated: {why}.")
        generated = generic.generate([o for o in objects if o.object_id not in skipped], columns, data,
                                     seed=args.seed, per_object=args.per_object)
        cases = generic.all_cases(generated)
        version = ora.version

        def exists(table: str, column: str, value) -> bool:
            from app.validation.table_diff import check_identifier
            from app.validation.table_names import oracle_table

            cur = ora.cursor()
            cur.execute(f"SELECT 1 FROM {oracle_table(table)} WHERE {check_identifier(column)} = :v "
                        "FETCH FIRST 1 ROWS ONLY", v=value)
            return cur.fetchone() is not None

        clash = generic.keys_in_use(objects, generated, data, exists)
        ora.rollback()
        if clash:
            print("NOT recorded: these cases would not test what they say:")
            for test_id, why in sorted(clash.items()):
                print(f"  {test_id}: {why}")
            return 1
        for object_id, why in sorted(generic.coverage_gaps(objects, generated, columns).items()):
            print(f"  Coverage gap: {object_id}: {why}")
        print(f"Oracle {version}, python-oracledb {oracledb.__version__} "
              f"({'thin' if ora.thin else 'thick'} mode): {len(cases)} generated case(s) for {len(generated)} object(s).")
        results: list[dict] = [{}, {}]
        probed = False
        # Two passes over the whole set, each case in its own rolled-back transaction. After a
        # case that ended in an error the session is replaced, so no case runs in a session an
        # earlier error left behind (see the probe below for why).
        for pass_no, found in enumerate(results, 1):
            for n, case in enumerate(cases, 1):
                obj = by_id[case.object_id]
                found[case.test_id] = result = _guarded("oracle", run_oracle, ora, obj, case, tables, by_id)
                if result.error and not probed and result.error.code == PROBE_CODE:
                    probed = True
                    probe(ora, obj, case, tables, by_id)
                if result.error:
                    with contextlib.suppress(oracledb.Error):
                        ora.close()
                    ora = reconnect()
                    if ora is None:
                        print(f"\nNOT recorded: Oracle could not be reached again after case {case.test_id} "
                              f"(pass {pass_no}). Is the Oracle container still running?")
                        return 1
                if n % 40 == 0:
                    print(f"  pass {pass_no}: {n}/{len(cases)}", flush=True)
        first, second = results
        if not probed:
            print(f"  Probe: no case ended in {PROBE_CODE}; the session hang was not checked.")
    finally:
        if ora is not None:
            with contextlib.suppress(oracledb.Error):
                ora.close()

    unstable = refused_cases(cases, first, second, objects)
    # a harness error, or an error from the driver (DPY-: timeouts, lost connections) rather than
    # from Oracle, is never recorded as Oracle's answer
    from app.validation.errors import is_harness_error   # the shared taxonomy, as the run uses

    harness = sorted({k for run in (first, second) for k, r in run.items() if is_harness_error("oracle", r.error)})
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
            why = same_oracle_result(by_case[k], first[k], second[k], generic.noise_columns(objects))[1]
            print(f"  {k} inputs {by_case[k].inputs}: {why[:300]}")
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
