"""Many small objects: dependency extraction stays linear (perf/parser-many-tables, 28 Dec).

About 1,500 small tables took over a minute to analyse while 400 took under a second.
extract_dependencies searched each object's text once per uploaded name, building a new pattern
for every name. Python's re module keeps only 512 compiled patterns, so past about 512 names every
search compiled its pattern again: 600 tables compiled 373,812 patterns (27 now), 800 tables took
29 s (0.7 s now). The guard counts compilations, not seconds, so a slow or busy machine cannot
make it fail and a fast one cannot hide the problem.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from re import _compiler

import pytest

from app.parsers.oracle_parser import extract_dependencies, parse_sources_detailed

ROOT = Path(__file__).resolve().parents[2]


def _tables(count: int) -> dict[str, str]:
    """``count`` small tables in one file, each with a primary key, a unique key and (but the first)
    a foreign key to table i // 2."""
    statements = []
    for i in range(count):
        parent = f",\n  parent_id NUMBER(10) REFERENCES t_{i // 2:05d}(id)" if i else ""
        statements.append(f"CREATE TABLE t_{i:05d} (\n  id NUMBER(10) PRIMARY KEY,\n  name VARCHAR2(50) NOT NULL,\n"
                          f"  code VARCHAR2(10) UNIQUE{parent}\n);\n")
    return {"tables.sql": "\n".join(statements)}


def _compilations(call) -> tuple[object, int]:
    """call()'s value and how many regular expressions it compiled, from an empty re cache."""
    real, count = _compiler.compile, [0]

    def counting(*args, **kwargs):
        count[0] += 1
        return real(*args, **kwargs)

    re.purge()
    _compiler.compile = counting
    try:
        value = call()
    finally:
        _compiler.compile = real
    return value, count[0]


def test_parsing_many_tables_compiles_a_bounded_number_of_patterns():
    """600 tables, more names than the re cache holds. 233623f compiled 373,812 patterns here (about
    one per object and name); now the count does not grow with the number of tables."""
    parsed, compiled = _compilations(lambda: parse_sources_detailed(_tables(600)))
    _, compiled_small = _compilations(lambda: parse_sources_detailed(_tables(50)))

    assert len(parsed.objects) == 600
    assert compiled < 1_000, compiled
    assert compiled <= compiled_small + 50, (compiled, compiled_small)
    by_id = {o.object_id: o for o in parsed.objects}
    assert by_id["table:legacy.t_00599"].depends_on == ["table:legacy.t_00299"]
    assert by_id["table:legacy.t_00000"].depends_on == []


@pytest.mark.parametrize(("source", "known", "found"), [
    ("select * from emp", {"emp"}, ["emp"]),
    ("select * from EMP", {"emp"}, ["emp"]),                     # the text is compared in lower case
    ("select * from emp_hist, emp$x, emp#2, xemp", {"emp"}, []),  # part of a longer name: not a use
    ("select * from hr.emp e", {"emp", "hr"}, ["emp", "hr"]),    # a dot separates two names
    ('select * from "EMP"', {"emp"}, ["emp"]),
    ("x := pay$calc(1) + n#1;", {"pay$calc", "n#1", "pay"}, ["n#1", "pay$calc"]),
    ("select 1 from dual", {"emp", "dual"}, ["dual"]),
    ("emp", {"emp"}, []),                                          # the object itself is never its dependency
])
def test_dependencies_are_whole_names(source, known, found):
    assert extract_dependencies(source, known, "emp" if source == "emp" else "me") == found


def test_a_name_that_is_not_one_word_is_still_searched_as_written():
    """Parser names are always one word; any other name keeps the old search, unchanged."""
    assert extract_dependencies("select hr.emp from x", {"hr.emp", "r.em"}, "me") == ["hr.emp"]
    assert extract_dependencies('select "emp\n" from x', {"emp\n"}, "me") == ["emp\n"]


def test_the_benchmark_script_runs_on_small_inputs(capsys):
    spec = importlib.util.spec_from_file_location("bench_parser", ROOT / "scripts" / "bench_parser.py")
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)

    assert bench.sources("mixed", 12, "one") == bench.sources("mixed", 12, "one")     # deterministic
    assert len(bench.sources("tables", 7, "many")) == 7
    assert bench.main(["--sizes", "6", "--layout", "both", "--backend", str(ROOT / "backend")]) == 0
    rows = [line for line in capsys.readouterr().out.splitlines() if not line.startswith(("#", "workload"))]
    assert len(rows) == len(bench.WORKLOADS) * 2
