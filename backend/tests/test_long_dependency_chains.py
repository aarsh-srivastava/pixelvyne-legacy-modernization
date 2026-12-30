"""Uploads whose objects form a very long chain or cycle of dependencies (defect 8, 28 Dec).

About 1,000 tables that each reference the one before crashed the analysis with a RecursionError, before any
report existed. A chain can be any length, so nothing on the way from the analysis to the report may use
Python's call stack once per object, nor compare every object with every other one through the whole chain.

The large tests build the parsed objects themselves: reading 5,000 objects as text is the parser's own cost.
No test here measures time. No database.
"""

from __future__ import annotations

import os
import random
import subprocess
import sys
from collections import defaultdict
from types import SimpleNamespace

import pytest

from app.contracts import IRObject, MigrationOptions, ObjectStatus, ObjectType, RunStatus, SourceFile, TestCase
from app.orchestration import readiness
from app.orchestration.dialect import ParsedSources
from app.orchestration.oracle_dialect import OracleDialect
from app.orchestration.pipeline import analyse, failure_paths, plan_order
from app.orchestration.run_order import in_test_order
from app.parsers.dependency_analyzer import analyze_dependencies
from app.reporting.run_report import render_run_report
from tests.contract_fakes import FakeSchemaMigrator
from tests.test_pipeline_engine import ENV, FakeStages, engine, one_test, statuses

LARGE = 5000            # several times Python's default recursion limit (1,000)
RUN = 1500              # objects of each kind in a whole run, which also converts, tests and reports them
KINDS = ["table", "view", "function"]


def name(kind: str, i: int) -> str:
    return f"{kind[0]}{i:05}"


def source(kind: str, i: int, used: int | None) -> str:
    own, other = name(kind, i), None if used is None else name(kind, used)
    if kind == "table":
        return (f"CREATE TABLE {own} (id NUMBER(9) PRIMARY KEY"
                + (f", up NUMBER(9) REFERENCES {other} (id)" if other else "") + ");")
    if kind == "view":
        return f"CREATE OR REPLACE VIEW {own} AS SELECT id FROM {other or 'base'};"
    return (f"CREATE OR REPLACE FUNCTION {own}(p IN NUMBER) RETURN NUMBER IS\nBEGIN\n"
            f"  RETURN {f'{other}(p) + 1' if other else 'p'};\nEND {own};\n/")


def used_by(i: int, size: int, cycle: bool) -> int | None:
    return i - 1 if i else (size - 1 if cycle else None)


def text(kind: str, size: int, cycle: bool = False) -> str:
    first = ["CREATE TABLE base (id NUMBER(9) PRIMARY KEY);"] if kind == "view" else []
    return "\n".join(first + [source(kind, i, used_by(i, size, cycle)) for i in range(size)])


def oid(kind: str, i: int) -> str:
    return f"{kind}:legacy.{name(kind, i)}"


def chain(kind: str, size: int, cycle: bool = False, missing: bool = False) -> list[IRObject]:
    """The objects the parser makes of ``text(kind, size, cycle)`` (see the test that compares them).
    ``missing``: the first one uses an object that is in no file."""
    found = []
    if kind == "view":
        found.append(IRObject(object_id="table:legacy.base", name="base", type=ObjectType.TABLE,
                              source_code="CREATE TABLE base (id NUMBER(9) PRIMARY KEY);", source_file="a.sql"))
    for i in range(size):
        used = used_by(i, size, cycle)
        uses = [oid(kind, used)] if used is not None else ["table:legacy.base"] if kind == "view" else []
        if missing and i == 0:
            uses = ["unresolved:legacy.gone"]
        reads = [] if kind == "function" else [d.split(".")[1] for d in uses]       # a key counts as a read
        found.append(IRObject(object_id=oid(kind, i), name=name(kind, i), type=ObjectType(kind), depends_on=uses,
                              reads_tables=reads, source_code=source(kind, i, used), source_file="a.sql"))
    return found


class Prebuilt(OracleDialect):
    """The Oracle dialect with the parsing already done."""

    def __init__(self, objects: list[IRObject]):
        super().__init__()
        self.objects = objects

    def parse(self, sources) -> ParsedSources:
        lines = {o.object_id: SimpleNamespace(file="a.sql", line=n) for n, o in enumerate(self.objects, start=1)}
        return ParsedSources(self.objects, lines)


UPLOAD = [SourceFile.of("a.sql", "-- the objects are built by the test\n")]


def every_dependency_is_kept(objects: list[IRObject], graph) -> None:
    """Exactly the uploaded objects and exactly the dependencies they state, none lost and none invented."""
    ids = {o.object_id for o in objects}
    assert set(graph.nodes) == ids and len(graph.nodes) == len(ids)
    stated = {(o.object_id, d) for o in objects for d in o.depends_on if d in ids and d != o.object_id}
    assert {(e.dependent, e.dependency) for e in graph.edges} == stated and len(graph.edges) == len(stated)
    assert {(x.source, x.target) for x in graph.links} == stated


# ------------------------------------------------------------------ small: through the parser

@pytest.mark.parametrize("cycle", [False, True], ids=["chain", "cycle"])
@pytest.mark.parametrize("kind", KINDS)
def test_the_stack_used_does_not_grow_with_the_chain(kind, cycle):
    """300 objects as text, with room for 150 more calls: half a call per object would already fail."""
    small = [SourceFile.of("a.sql", text(kind, 3, cycle))]
    large = [SourceFile.of("a.sql", text(kind, 300, cycle))]
    analyse(small)                                     # imports, which need more calls, are done
    depth, frame = 0, sys._getframe()
    while frame is not None:
        depth, frame = depth + 1, frame.f_back
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(depth + 150)                 # lower than normal, never higher
    try:
        found = analyse(large)
        plan = plan_order(found.objects, found.reach, lambda i: [])
    finally:
        sys.setrecursionlimit(limit)
    every_dependency_is_kept(found.objects, found.graph)
    assert [len(c) for c in found.graph.cycles] == ([300] if cycle else [])
    assert len(plan) == (0 if kind == "table" else 300)


@pytest.mark.parametrize("cycle", [False, True], ids=["chain", "cycle"])
@pytest.mark.parametrize("kind", KINDS)
def test_the_built_objects_are_the_parsers(kind, cycle):
    """The large tests skip the parser, so what they build must be what it gives, where the analysis looks."""
    def seen(objects):
        return [(o.object_id, o.type, o.depends_on, o.reads_tables, o.writes_tables) for o in objects]

    parsed = analyse([SourceFile.of("a.sql", text(kind, 4, cycle))]).objects
    assert seen(sorted(parsed, key=lambda o: o.object_id)) == seen(chain(kind, 4, cycle))


# ------------------------------------------------------------------ large: the analysis

@pytest.mark.parametrize("cycle", [False, True], ids=["chain", "cycle"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_large_graph_keeps_every_dependency(kind, cycle):
    objects = chain(kind, LARGE, cycle)
    random.Random(8).shuffle(objects)
    graph = analyze_dependencies(objects)
    every_dependency_is_kept(objects, graph)
    in_chain = [oid(kind, i) for i in range(LARGE)]
    if cycle:
        assert graph.cycles == (tuple(in_chain),)
        assert not set(graph.execution_order) & set(in_chain)
    else:
        assert graph.cycles == ()
        assert [i for i in graph.execution_order if i != "table:legacy.base"] == in_chain
    reached = graph.downstream(in_chain[0])
    assert len(reached) == LARGE - 1 and max(reached.values()) == LARGE - 1
    paths = failure_paths(graph, in_chain[0])
    assert set(paths) == set(in_chain[1:]) and paths[in_chain[-1]] == in_chain


# ------------------------------------------------------------------ large: the whole run

def large_run(objects, stages=None, tests_for=one_test):
    stages = stages or FakeStages()
    result = engine(stages, dialect=Prebuilt(objects), tests_for=tests_for).run_migration(
        UPLOAD, MigrationOptions(), ENV, schema=FakeSchemaMigrator(), run_id="t1")
    assert result.status is RunStatus.COMPLETED
    assert sorted(result.discovered) == sorted(o.object_id for o in objects)
    return result, stages


def test_a_large_chain_of_tables_and_functions_runs_to_its_report():
    objects = chain("table", RUN) + chain("function", RUN)
    result, stages = large_run(objects)
    assert set(statuses(result).values()) == {"passed"}
    assert stages.converted == [oid("function", i) for i in range(RUN)]
    page = render_run_report(result)
    assert all(o.object_id.split(".")[1] in page for o in objects)


def test_a_large_cycle_runs_and_each_member_says_so():
    objects = chain("function", RUN, cycle=True)
    result, _ = large_run(objects)
    findings = [f for f in result.readiness.findings if f.code.value == "DEPENDENCY_CYCLE"]
    assert sorted(f.object_id for f in findings) == sorted(o.object_id for o in objects)
    assert all(f"({RUN + 1 - readiness.LISTED} more)" in f.detail for f in findings)


def test_one_failure_at_the_start_of_a_large_chain_blocks_all_of_it():
    objects = chain("function", RUN)
    result, stages = large_run(objects, FakeStages(fail={oid("function", 0)}))
    assert set(stages.converted) == {oid("function", 0)}
    for o in result.objects[1:]:
        assert (o.status, o.blocked_by) == (ObjectStatus.NOT_CONVERTED, [oid("function", 0)])
    assert result.outcome(oid("function", 2)).reason == (
        "Not attempted: depends on function:legacy.f00000 (needs_human) through function:legacy.f00001.")
    assert f"({RUN - 2 - readiness.LISTED} more)" in result.outcome(oid("function", RUN - 1)).reason
    [ticket] = result.tickets
    assert len(ticket.blocks) == len(ticket.impact.dependents) == RUN - 1


@pytest.mark.parametrize("kind", ["view", "table"])
def test_a_missing_object_at_the_start_of_a_large_chain_stops_all_of_it(kind):
    """Each table of the chain is stopped only through the one before it: a step per table, not a pass over
    all that are left."""
    objects = chain(kind, LARGE, missing=True)
    report = analyse(UPLOAD, Prebuilt(objects)).readiness
    entries = {o.object_id: o for o in report.objects}
    assert entries[oid(kind, 0)].blocked_by == ["unresolved:legacy.gone"]
    assert all(entries[oid(kind, i)].blocked_by == [oid(kind, 0)] for i in range(1, LARGE))


def test_a_large_chain_of_test_setups_is_ordered():
    """The tests of f(i) first call f(i + 1), so the last one is placed first."""
    size = LARGE
    objects = [o.model_copy(update={"depends_on": [], "source_code": source("function", 0, None)})
               for o in chain("function", size)]
    following = {oid("function", i): oid("function", i + 1) for i in range(size - 1)}

    def tests_for(object_id):
        setup = [{"object_id": following[object_id]}] if object_id in following else []
        return [TestCase(test_id="t", object_id=object_id, description="", setup=setup)]

    expected = [oid("function", i) for i in reversed(range(size))]
    assert [o.object_id for o in in_test_order(objects, tests_for)] == expected
    assert [o.object_id for o in plan_order(objects, analyze_dependencies(objects), tests_for)] == expected


# ------------------------------------------------------------------ the same answers as before

def recursive_cycles(edges: set[tuple[str, str]], nodes: list[str]) -> tuple:
    """The recursive search that was replaced, kept here to compare with (small graphs only)."""
    after, number, low, stack, found = defaultdict(list), {}, {}, [], []
    for dependent, dependency in edges:
        after[dependency].append(dependent)

    def visit(node):
        number[node] = low[node] = len(number)
        stack.append(node)
        for other in after[node]:
            if other not in number:
                visit(other)
                low[node] = min(low[node], low[other])
            elif other in stack:
                low[node] = min(low[node], number[other])
        if low[node] == number[node]:
            at = stack.index(node)
            if len(stack) - at > 1:
                found.append(tuple(sorted(stack[at:])))
            del stack[at:]

    for node in sorted(nodes):
        if node not in number:
            visit(node)
    return tuple(sorted(found))


def random_objects(rng: random.Random) -> list[IRObject]:
    size = rng.randint(1, 14)
    ids = [oid("function", i) for i in range(size)]
    return [IRObject(object_id=i, name=i.split(".")[1], type=ObjectType.FUNCTION, source_code="x",
                     depends_on=rng.sample(ids, min(size, rng.choice([0, 1, 1, 2, 3])))) for i in ids]


def test_random_graphs_have_the_cycles_the_recursive_search_found():
    rng, cyclic = random.Random(20281229), 0
    for _ in range(1500):
        objects = random_objects(rng)
        graph = analyze_dependencies(objects)
        every_dependency_is_kept(objects, graph)
        edges = {(e.dependent, e.dependency) for e in graph.edges}
        assert graph.cycles == recursive_cycles(edges, list(graph.nodes))
        cyclic += graph.has_cycles
        paths = {i: failure_paths(graph, i) for i in graph.nodes}
        for i, found in paths.items():
            assert {o: len(p) - 1 for o, p in found.items()} == graph.downstream(i)
            for path in found.values():                # each step is a dependency
                assert all((user, used) in edges for used, user in zip(path, path[1:]))
    assert 300 < cyclic < 1400


ORDERS = """
import random, sys
from app.orchestration.pipeline import failure_paths, plan_order
from app.parsers.dependency_analyzer import analyze_dependencies
from tests.test_long_dependency_chains import random_objects
rng = random.Random(5)
for _ in range(150):
    objects = random_objects(rng)
    graph = analyze_dependencies(objects)
    plan = [o.object_id for o in plan_order(objects, graph, lambda i: [])]
    print(graph, plan, [list(failure_paths(graph, i).items()) for i in graph.nodes])
"""


def test_the_result_does_not_depend_on_the_hash_seed():
    def output(seed: str) -> str:
        done = subprocess.run([sys.executable, "-c", ORDERS], env={**os.environ, "PYTHONHASHSEED": seed},
                              capture_output=True, text=True, timeout=300)
        assert done.returncode == 0, done.stderr[-2000:]
        return done.stdout

    first = output("0")
    assert len(first) > 10_000 and output("1") == first and output("4242") == first


def test_a_short_list_is_written_in_full():
    names = [str(i) for i in range(readiness.LISTED)]
    assert readiness.listed(names, " -> ") == " -> ".join(names)
    assert readiness.listed([*names, "last"], ", ") == (
        "0, 1, 2, 3, 4, 5, 6, 7, 8, 9, ... (1 more) ..., 11, 12, 13, 14, 15, 16, 17, 18, 19, last")
