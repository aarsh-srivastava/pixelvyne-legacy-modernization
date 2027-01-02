"""A package body is one unit in Oracle: what a failure during the run means for the other routines of a package.

Before the run, migration/package_checks.py finds what Oracle would refuse. A routine can also fail later, when
it is converted, deployed or tested, in a way that may come from invalid Oracle code: PostgreSQL refuses the
statement or misses a name, or the converter cannot read it. That cannot be told apart from a gap of PixelVyne,
so then no routine of its package passes either. A routine that fails for a reason that says nothing against
its Oracle code (a construct without a rule, a different result in a test) stops only what depends on it.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Iterable

from app.contracts import (
    FailureCategory,
    IRObject,
    ObjectType,
    RepairOutcome,
    RepairRun,
    ReadinessReport,
    parse_object_id,
)
from app.migration.package_checks import used_at_first

#: Failure codes that may come from invalid Oracle code ("gemini." is dropped first).
_MAYBE_INVALID = frozenset({"translator_gap", "deploy_failed", "deploy_refused", "refused", "converter_error"})


def may_be_invalid(repair: RepairRun | None) -> bool:
    """Whether a failed object's Oracle source may be what is wrong. None: the engine itself failed on it."""
    if repair is None or repair.category in (FailureCategory.HARNESS_ERROR, FailureCategory.CONVERTER_ERROR,
                                             FailureCategory.DEPLOY_FAILED, FailureCategory.DEPLOY_REFUSED):
        return True
    if any((a.failure_code or "").removeprefix("gemini.") in _MAYBE_INVALID for a in repair.attempts[-1:]):
        return True
    tests = repair.last_validation.tests if repair.last_validation is not None else []
    return any(t.target is not None and t.target.error is not None and (t.target.error.code or "").startswith("42")
               for t in tests)                                # SQLSTATE class 42: syntax error or unknown name


class PackageUnits:
    """The packages of an upload and their routines."""

    def __init__(self, objects: Iterable[IRObject], graph, paths_from: Callable[[object, str], dict[str, list[str]]]):
        """``paths_from``: pipeline.failure_paths."""
        objects = list(objects)
        self.graph, self.paths_from = graph, paths_from
        ids = {(parse_object_id(o.object_id).schema, o.name): o.object_id for o in objects
               if o.type is ObjectType.PACKAGE}
        self.package_of = {o.object_id: ids[key] for o in objects if o.package is not None
                           and (key := (parse_object_id(o.object_id).schema, o.package)) in ids}
        self.members: dict[str, list[str]] = defaultdict(list)
        for member, package in sorted(self.package_of.items()):
            self.members[package].append(member)
        self.starts: dict[str, list[str]] = defaultdict(list)           # object id -> the packages that start with it
        for package, used in used_at_first(objects, graph, self.members).items():
            for object_id in used:
                self.starts[object_id].append(package)
        self.triggers = {o.object_id for o in objects if o.type is ObjectType.TRIGGER}

    def first_use(self, root: str, paths: dict[str, list[str]]) -> dict[str, list[str]]:
        """``paths`` from ``root``, and with a package whose start values or BEGIN block use something in them every
        routine of that package: Oracle runs those before any of its routines."""
        if not any(self.starts.get(i) for i in (root, *paths)):
            return paths                               # nothing to add: keep the paths unread, a chain can be long
        paths, queue, opened = dict(paths), [root, *paths], set()
        while queue:
            node = queue.pop(0)
            for package in self.starts.get(node, ()):
                if package in opened:
                    continue
                opened.add(package)
                for member in self.members[package]:
                    for hit, rest in {member: [member], **self.paths_from(self.graph, member)}.items():
                        if hit != root and hit not in paths:
                            paths[hit] = [*paths.get(node, [root]), package, *rest]
                            queue.append(hit)
        return paths

    def reach(self, root: str) -> tuple[dict[str, list[str]], list[str]]:
        """What else stops when ``root`` failed and its Oracle code may be invalid, each with the path from it;
        and the packages that become invalid.

        A view or routine that uses invalid code is invalid too, and one invalid routine makes its whole package
        body invalid. Code outside a package that calls its routines still compiles: it is stopped by
        failure_paths, but does not make its own package invalid."""
        users: dict[str, set[str]] = defaultdict(set)
        for link in self.graph.links:
            users[link.target].add(link.source)
        found: dict[str, list[str]] = {}
        packages: set[str] = set()
        queue: deque[tuple[str, list[str]]] = deque([(root, [root])])
        seen = {root}
        while queue:
            node, path = queue.popleft()
            package = self.package_of.get(node, node if node in self.members else None)
            if package is None:
                nexts = [(u, [*path, u]) for u in sorted(users[node]) if u not in self.triggers]
            else:
                nexts = []
                packages.add(package)
                for member in self.members[package]:
                    if member == root:
                        continue
                    through = [*path, member] if node == package else [*path, package, member]
                    found.setdefault(member, through)
                    for hit, rest in self.paths_from(self.graph, member).items():
                        if hit != root:
                            found.setdefault(hit, [*through, *rest[1:]])
            for user, reached in nexts:
                if user not in seen:
                    seen.add(user)
                    queue.append((user, reached))
        return found, sorted(packages)


def withdrawn(repair: RepairRun, roots: list[str], packages: list[str]) -> RepairRun:
    """The repair run of an object that passed before ``roots`` failed. Its evidence stays, but its pass does not
    count, so a person decides: needs_human, not not_converted (the contract: that one never reached the
    converter)."""
    ran = repair.final_validation is not None and repair.final_validation.tests
    unit = f" ({', '.join(packages)}: Oracle compiles a package body as one unit)" if packages else ""
    return repair.model_copy(update={"outcome": RepairOutcome.NEEDS_HUMAN, "reason": (
        f"{'Its tests passed, but' if ran else 'No test ran for it, and'} it cannot work without {', '.join(roots)}, "
        f"which failed after it was converted{unit}: test it again once that is fixed.")})


def incomplete_note(readiness: ReadinessReport, package_id: str) -> str | None:
    """What the readiness report says about a package that Oracle would refuse, or None."""
    return next((f.detail for f in readiness.findings_for(package_id) if f.detail.startswith("package ")
                 and " is incomplete: " in f.detail), None)
