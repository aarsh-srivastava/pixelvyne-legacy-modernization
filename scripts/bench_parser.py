"""Time the analysis steps on generated Oracle sources of growing size (no database, no network).

From the repository root:
    python scripts/bench_parser.py                          # every workload at 100, 200, 400, 800
    python scripts/bench_parser.py --sizes 400,1500 --workloads tables --layout many
    python scripts/bench_parser.py --repeat 3 --json timings.json
    python scripts/bench_parser.py --backend /path/to/other/backend     # time another checkout

The inputs are generated from the size alone, so every run (and every checkout) reads the same text:

    tables      N small tables, each with a primary key, a unique key and foreign keys to two earlier ones
    views       N/2 tables and N/2 views, each joining two of them
    functions   N/2 tables and N/2 functions, each counting rows of one and calling an earlier one
    packages    N/2 tables and N/2 packages (spec and body), each inserting into one
    triggers    N/2 tables and N/2 triggers, each writing an audit row into another table
    mixed       N objects: tables, a sequence, views, functions, packages and triggers together

No input has a long dependency chain: the dependency analyser recurses along one, and about 1,000
links reach Python's recursion limit.

--layout one puts every statement in one file, many puts each in its own file. Steps timed, the ones
pipeline.analyse runs in order (parse, dependencies, references, routes, readiness), then the two DDL
readers a run uses on tables: schema planning (schema/ddl.plan_schema) and prepared_target's
oracle_tables_by_schema. Each time is the median of --repeat runs, in seconds. The numbers depend on
the machine and its load: compare two checkouts only in the same conditions, interleaved.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKLOADS = ("tables", "views", "functions", "packages", "triggers", "mixed")
STEPS = ("parse", "dependencies", "references", "routes", "readiness", "plan_schema", "ddl_reader")


def _table(i: int) -> str:
    keys = f",\n  parent_id NUMBER(10) REFERENCES t_{i // 2:05d}(id)" if i else ""
    if i > 1:
        keys += f",\n  other_id NUMBER(10),\n  CONSTRAINT fk_{i:05d}_other FOREIGN KEY (other_id) REFERENCES t_{i // 3:05d}(id)"
    return (f"CREATE TABLE t_{i:05d} (\n  id NUMBER(10) PRIMARY KEY,\n  name VARCHAR2(50) NOT NULL,\n"
            f"  code VARCHAR2(10) UNIQUE,\n  amount NUMBER(12,2) DEFAULT 0{keys}\n);\n")


def _view(i: int, tables: int) -> str:
    a, b = i % tables, (i * 3 + 1) % tables
    return (f"CREATE OR REPLACE VIEW v_{i:05d} AS\nSELECT a.id, a.name, b.code\n  FROM t_{a:05d} a\n"
            f"  JOIN t_{b:05d} b ON b.id = a.id\n WHERE a.amount > 0;\n/\n")


def _function(i: int, tables: int) -> str:
    call = f" + f_{i // 2:05d}(p_id)" if i else ""
    return (f"CREATE OR REPLACE FUNCTION f_{i:05d}(p_id IN NUMBER) RETURN NUMBER IS\n  v_count NUMBER;\nBEGIN\n"
            f"  SELECT COUNT(*) INTO v_count FROM t_{i % tables:05d} WHERE id = p_id;\n"
            f"  RETURN v_count{call};\nEND;\n/\n")


def _package(i: int, tables: int) -> str:
    t = f"t_{i % tables:05d}"
    return (f"CREATE OR REPLACE PACKAGE p_{i:05d} AS\n  PROCEDURE add_row(p_id IN NUMBER, p_name IN VARCHAR2);\n"
            f"  FUNCTION row_count RETURN NUMBER;\nEND p_{i:05d};\n/\n"
            f"CREATE OR REPLACE PACKAGE BODY p_{i:05d} AS\n"
            f"  PROCEDURE add_row(p_id IN NUMBER, p_name IN VARCHAR2) IS\n  BEGIN\n"
            f"    INSERT INTO {t} (id, name, code) VALUES (p_id, p_name, 'X');\n  END add_row;\n"
            f"  FUNCTION row_count RETURN NUMBER IS\n    v NUMBER;\n  BEGIN\n"
            f"    SELECT COUNT(*) INTO v FROM {t};\n    RETURN v;\n  END row_count;\nEND p_{i:05d};\n/\n")


def _trigger(i: int, tables: int) -> str:
    a, b = i % tables, (i + 1) % tables
    return (f"CREATE OR REPLACE TRIGGER trg_{i:05d}\nBEFORE INSERT OR UPDATE ON t_{a:05d}\nFOR EACH ROW\nBEGIN\n"
            f"  INSERT INTO t_{b:05d} (id, name, code) VALUES (:NEW.id + 1000000, :NEW.name, 'A');\nEND;\n/\n")


_MAKERS = {"views": _view, "functions": _function, "packages": _package, "triggers": _trigger}


def statements(workload: str, size: int) -> list[str]:
    """The workload's statements, in order; the same text for the same arguments."""
    if workload == "tables":
        return [_table(i) for i in range(size)]
    if workload in _MAKERS:
        tables = max(1, size // 2)
        return [_table(i) for i in range(tables)] + [_MAKERS[workload](i, tables) for i in range(size - tables)]
    if workload == "mixed":
        tables = max(1, size // 2)
        each = (size - tables - 1) // 4
        rest = size - tables - 1 - 3 * each
        out = [_table(i) for i in range(tables)]
        out.append("CREATE SEQUENCE s_ids START WITH 1 INCREMENT BY 1;\n")
        for kind, count in (("views", each), ("functions", each), ("packages", each), ("triggers", rest)):
            out += [_MAKERS[kind](i, tables) for i in range(count)]
        return out
    raise ValueError(f"unknown workload {workload!r}")


def sources(workload: str, size: int, layout: str) -> dict[str, str]:
    """{file name: text}: every statement in one file, or one file each."""
    items = statements(workload, size)
    if layout == "one":
        return {f"{workload}.sql": "\n".join(items)}
    return {f"{workload}_{n:05d}.sql": text for n, text in enumerate(items)}


def run_once(files: dict[str, str]) -> tuple[dict[str, float], int]:
    """Seconds for each step, run the way pipeline.analyse and the schema check run them, and the
    number of objects the parser found."""
    from app.contracts import ObjectType
    from app.migration.prepared_target import oracle_tables_by_schema
    from app.orchestration.oracle_dialect import ORACLE
    from app.orchestration.readiness import build_readiness
    from app.orchestration.run_result import routes_for
    from app.parsers.dependency_analyzer import analyze_dependencies
    from app.parsers.references import references_by_line
    from app.schema.ddl import plan_schema

    took: dict[str, float] = {}

    def timed(step, call):
        start = time.perf_counter()
        value = call()
        took[step] = time.perf_counter() - start
        return value

    parsed = timed("parse", lambda: ORACLE.parse(files))
    graph = timed("dependencies", lambda: analyze_dependencies(parsed.objects))
    refs = timed("references", lambda: references_by_line(parsed.objects, graph, parsed.locations,
                                                          parsed.declared_names, parsed.declared_schemas))
    routes = timed("routes", lambda: routes_for(parsed.objects))
    timed("readiness", lambda: build_readiness(parsed.objects, routes, graph, refs, parsed.locations,
                                               reference_notes=parsed.reference_notes))
    tables = [o.object_id for o in parsed.objects if o.type == ObjectType.TABLE]
    seqs = [o.object_id for o in parsed.objects if o.type == ObjectType.SEQUENCE]
    texts = list(files.values())
    timed("plan_schema", lambda: plan_schema(texts, expected_tables=tables, expected_sequences=seqs))
    timed("ddl_reader", lambda: oracle_tables_by_schema(texts))
    return took, len(parsed.objects)


def environment() -> dict[str, object]:
    cpu = platform.processor() or "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    load = os.getloadavg() if hasattr(os, "getloadavg") else None
    return {"python": platform.python_version(), "cpu": cpu, "cores": os.cpu_count(),
            "load_average": [round(x, 2) for x in load] if load else None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sizes", default="100,200,400,800", help="comma-separated object counts")
    parser.add_argument("--workloads", default=",".join(WORKLOADS), help=f"comma-separated, of {', '.join(WORKLOADS)}")
    parser.add_argument("--layout", default="one", choices=("one", "many", "both"))
    parser.add_argument("--repeat", type=int, default=1, help="runs per case; the median is printed")
    parser.add_argument("--backend", type=Path, default=ROOT / "backend", help="the backend directory to time")
    parser.add_argument("--json", type=Path, help="also write every run's timings here")
    args = parser.parse_args(argv)

    sizes = [int(s) for s in args.sizes.split(",") if s.strip()]
    workloads = [w.strip() for w in args.workloads.split(",") if w.strip()]
    unknown = sorted(set(workloads) - set(WORKLOADS))
    if unknown or not sizes or min(sizes) < 1 or args.repeat < 1:
        parser.error(f"unknown workload(s): {', '.join(unknown)}" if unknown else "sizes and --repeat must be >= 1")
    layouts = ("one", "many") if args.layout == "both" else (args.layout,)

    os.environ.setdefault("PV_ENV", "development")     # app.config is imported; nothing connects anywhere
    sys.path.insert(0, str(args.backend.resolve()))

    env = environment()
    print(f"# python {env['python']}, {env['cpu']}, {env['cores']} cores, load average {env['load_average']}")
    header = f"{'workload':<10} {'layout':<6} {'size':>6} {'objects':>7} " + " ".join(f"{s:>12}" for s in STEPS)
    print(header + f" {'total':>9}")
    results = []
    for workload in workloads:
        for layout in layouts:
            for size in sizes:
                files = sources(workload, size, layout)
                done = [run_once(files) for _ in range(args.repeat)]
                runs, objects = [took for took, _ in done], done[0][1]
                median = {s: statistics.median(r[s] for r in runs) for s in STEPS}
                total = statistics.median(sum(r.values()) for r in runs)
                print(f"{workload:<10} {layout:<6} {size:>6} {objects:>7} "
                      + " ".join(f"{median[s]:>12.3f}" for s in STEPS) + f" {total:>9.3f}", flush=True)
                results.append({"workload": workload, "layout": layout, "size": size, "objects": objects,
                                "runs": runs})
    if args.json:
        args.json.write_text(json.dumps({"environment": {**env, "load_average_end": environment()["load_average"]},
                                         "results": results}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
