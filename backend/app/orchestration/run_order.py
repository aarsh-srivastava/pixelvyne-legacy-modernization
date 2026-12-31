"""The order to convert and test objects in, so every test finds what it relies on (step 7b).

Dependency order (the analyzer's) is not enough for behaviour:

* a test's **setup** calls another object (pk-04 runs monthly_payroll before close_month),
  so that object must be converted and deployed first;
* a **trigger** fires on its table, so a routine whose tests write that table (apply_raise
  updates employees, which fires emp_salary_audit_trg) must be tested after the trigger is
  deployed; otherwise the missing audit row looks like apply_raise's fault.

Only objects with tests are returned; everything else keeps the analyzer's order. Objects in a dependency
cycle, and all that relies on one, are in no analyzer order: they follow it, each after what it relies on
as far as the cycle allows (FK-6: two tables whose keys reference each other, and a routine that reads one).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Callable, Iterable, Iterator, Mapping

from app.contracts import IRObject, ObjectType, TestCase, parse_object_id
from app.parsers.dependency_analyzer import DependencyGraph, analyze_dependencies


def needs(graph: DependencyGraph) -> dict[str, set[str]]:
    """{object id: what must be converted before it}: what it uses, and the triggers on a table it writes.

    Followed any number of steps this is failure_paths read the other way round: whatever a failed object
    blocks comes after it. Only a cycle can keep that from being possible.
    """
    fired: dict[str, set[str]] = defaultdict(set)
    for link in graph.fires:
        fired[link.source].add(link.target)
    found: dict[str, set[str]] = defaultdict(set)
    for link in graph.links:
        found[link.source].add(link.target)
        if link.kind == "writes":
            found[link.source] |= fired[link.target]
    return found


def needs_first(ids: Iterable[str], needed: Mapping[str, Iterable[str]]) -> list[str]:
    """``ids`` in their order, each moved after everything it needs, directly or not. Only members of one
    cycle can come before something they need, and then only another member: what the cycle as a whole needs
    comes before all of it (Tarjan's strongly connected components, which end in that order)."""
    ids = list(ids)
    position = {i: n for n, i in enumerate(ids)}

    def before(object_id: str):
        return iter(sorted(needed.get(object_id, ()), key=lambda i: (position.get(i, len(ids)), i)))

    placed: list[str] = []
    number: dict[str, int] = {}                        # when each object was first reached
    lowest: dict[str, int] = {}                        # the earliest object of its cycle seen from it
    finished: list[str] = []                           # done, but their cycle may not be complete
    is_open: set[str] = set()
    for start in ids:
        if start in number:
            continue
        path = []
        following: str | None = start
        while path or following is not None:           # depth first, without recursion: chains can be long
            if following is not None:
                number[following] = lowest[following] = len(number)
                is_open.add(following)
                path.append((following, before(following), len(finished)))
            object_id, waiting, size = path[-1]
            following = None
            for other in waiting:
                if other not in number:
                    following = other
                    break
                if other in is_open:
                    lowest[object_id] = min(lowest[object_id], number[other])
            if following is not None:
                continue
            path.pop()
            finished.append(object_id)
            if path:
                lowest[path[-1][0]] = min(lowest[path[-1][0]], lowest[object_id])
            if lowest[object_id] == number[object_id]:  # the cycle (often one object) is complete
                placed += finished[size:]
                is_open.difference_update(finished[size:])
                del finished[size:]
    return [i for i in placed if i in position]


def every_object(graph: DependencyGraph) -> list[str]:
    """Every object once: the analyzer's order, then those a cycle keeps out of it."""
    left_out = sorted(set(graph.nodes) - set(graph.execution_order))
    return [*graph.execution_order, *needs_first(left_out, needs(graph))]


def _written(obj: IRObject, reference: str) -> tuple[str, str]:
    """(schema, table) of a table ``obj`` writes: ``hr.employees`` is HR's, ``employees`` its own schema's."""
    from app.schema.schema_map import quoted_lookalike

    raw = [p.strip() for p in reference.split(".")]
    parts = [p.strip('"').lower() for p in raw]
    if len(raw) >= 2:          # "Hr".emp keeps its quotes: never HR's emp (F1)
        return (raw[-2] if quoted_lookalike(raw[-2]) else parts[-2], parts[-1])
    return (parse_object_id(obj.object_id).schema, parts[-1])


def in_test_order(objects: Iterable[IRObject], tests_for: Callable[[str], list[TestCase]]) -> list[IRObject]:
    """Objects that have tests, each after the objects its tests rely on."""
    objects = list(objects)
    by_id = {o.object_id: o for o in objects}
    triggers_on: dict[tuple[str, str], list[IRObject]] = {}     # (schema, table) -> its triggers
    for obj in objects:
        if obj.type == ObjectType.TRIGGER and obj.trigger is not None:
            table = parse_object_id(obj.trigger.table)
            triggers_on.setdefault((table.schema, table.name), []).append(obj)

    def before(obj: IRObject) -> Iterator[IRObject]:
        """What the tests of ``obj`` rely on: what their setup calls, and the tested triggers it can fire."""
        for case in tests_for(obj.object_id):
            for step in case.setup_steps():
                if step.object_id in by_id:
                    yield by_id[step.object_id]
        for table in obj.writes_tables:
            for trigger in triggers_on.get(_written(obj, table), []):
                if trigger is not obj and tests_for(trigger.object_id):
                    yield trigger

    placed: list[IRObject] = []
    reached: set[str] = set()                          # placed, or waiting on the path for what it relies on

    def place(first: IRObject) -> None:
        """Place ``first`` after what it relies on; without recursion, since setups can form a long chain."""
        if first.object_id in reached:
            return
        reached.add(first.object_id)
        path = [(first, before(first))]
        while path:
            obj, waiting = path[-1]
            following = next((o for o in waiting if o.object_id not in reached), None)
            if following is None:
                path.pop()
                placed.append(obj)
            else:
                reached.add(following.object_id)
                path.append((following, before(following)))

    for object_id in every_object(analyze_dependencies(objects)):
        if object_id in by_id and tests_for(object_id):
            place(by_id[object_id])
    return placed
