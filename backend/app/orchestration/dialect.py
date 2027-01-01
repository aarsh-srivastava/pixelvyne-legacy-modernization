"""The source-dialect boundary (decision 14): what the engine needs from a source language.

The engine (pipeline.py) and its stages (stages.py) reach the source language only through
these five methods. Oracle is the only implementation (oracle_dialect.py), and the only
name ``dialect_for`` accepts: there is no registry and no plugin loading until a second
language exists (decision 14).

    1  parse      the uploaded files -> IR objects, where each starts, the names as declared
    2  detect     the source-specific constructs -> each object's route, its references by
                  line, and the readiness report (G9)
    3  translator the converter that turns one object into PostgreSQL and deploys it
    4  source_session  a session on the source database, as a function that runs one test
    5  categorize a source error -> the shared category the comparator uses: HARNESS (the
                  session failed), an object category (raised inside a stored object), or a
                  behaviour category (what the code did)

What stays dialect-neutral and outside the boundary: the contract (object ids, MigrationRun,
readiness, tickets), the dependency graph, the run order, the repair loop, the PostgreSQL
side, the comparison and the tickets.

Known Oracle assumptions outside the boundary, to move in when a second language arrives
(not before, decision 14): a ticket's ``reproduce`` snippet is written as a PL/SQL call;
the dependency analyser's list of system objects (DUAL, SYS.*) is Oracle's; the contract
calls the source side of an ExecutionResult ``engine="oracle"``; the M2 generated tests
(validation/generic.py, triage.py) are Oracle-only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, ContextManager, Protocol, runtime_checkable

from app.contracts import (
    Converter,
    ExecutionError,
    ExecutionResult,
    IRObject,
    ReadinessReport,
    Route,
    TargetEnvironment,
    TestCase,
)

#: Runs one test case on the source database: (object, case, tables to watch, all objects by id).
SourceRunner = Callable[[IRObject, TestCase, list[str], Mapping[str, IRObject] | None], ExecutionResult]


@dataclass(frozen=True)
class ParsedSources:
    """Step 1's result. ``locations``: object_id -> where it starts, anything with ``file`` and
    ``line`` (1-based); every object needs one, because a ticket points at a file line.
    ``declared_names``: object_id -> the name as the source declared it. ``declared_schemas``: each
    schema in the upload (as in object ids) -> as declared. ``joined_words``: the words the parser made out
    of two by removing the comment between them; None when it cannot say, and then any word may be one.
    ``unread``: the statements of the upload that became no object (oracle_parser.UnreadStatement)."""

    objects: list[IRObject]
    locations: Mapping[str, Any] = field(default_factory=dict)
    declared_names: Mapping[str, str] = field(default_factory=dict)
    declared_schemas: Mapping[str, str] = field(default_factory=dict)
    reference_notes: Mapping[str, Mapping[str, tuple[str, str, str]]] = field(default_factory=dict)
    joined_words: frozenset[str] | None = None
    unread: tuple[Any, ...] = ()
    reenabled_triggers: frozenset[str] = frozenset()
    changes: Any = None                    # package_ddl.Changes: what scripts do to objects after their CREATE


@dataclass(frozen=True)
class Detection:
    """Step 2's result: what the source language's constructs mean for each object. ``reach``: the
    dependency graph with the uses only the language's own rules show (Oracle: a delete that cascades
    and fires a trigger). It decides what a failed object blocks; None: the graph shows them all."""

    routes: dict[str, Route]
    references: Mapping[str, Any]          # object_id -> parsers.references.ObjectReferences
    readiness: ReadinessReport
    #: object_id -> the statements nobody read that can change it: neither it nor what uses it may end passed.
    changed: Mapping[str, str] = field(default_factory=dict)
    #: The foreign keys that such statements give a table: ((migration.table_reach.LaterKey, the statement), ...).
    later_keys: tuple[tuple[Any, str], ...] = ()
    #: table id -> its unique keys that PostgreSQL checks in another way, in words: the same limit as ``changed``.
    looser_keys: Mapping[str, str] = field(default_factory=dict)
    #: routine or trigger id -> the columns whose sequence numbers it reads back: the same limit as ``changed``.
    read_back: Mapping[str, str] = field(default_factory=dict)
    reach: Any = None                      # parsers.dependency_analyzer.DependencyGraph


@runtime_checkable
class SourceDialect(Protocol):
    """The five things the engine asks of a source language, and nothing else."""

    name: str

    def parse(self, sources: Mapping[str, str]) -> ParsedSources:
        """Parse the uploaded files. Raises MigrationInputError for input that cannot be
        migrated (a duplicate definition, a CREATE in another schema)."""

    def detect(self, parsed: ParsedSources, graph) -> Detection:
        """Find the source-specific constructs: routes, references by line, readiness."""

    def translator(self, deployer, objects: list[IRObject], llm) -> Converter:
        """The converter for this run (``llm``: the Gemini fallback, or None)."""

    def source_session(self, env: TargetEnvironment) -> ContextManager[SourceRunner]:
        """A session on the source database for the run; closed when the block ends."""

    def categorize(self, error: ExecutionError | None) -> str | None:
        """A source error's shared category (None for no error); HARNESS for the session."""


def dialect_for(name: str) -> SourceDialect:
    """The dialect a project's ``source_dialect`` names. Only "oracle" exists."""
    if (name or "").strip().lower() != "oracle":
        raise ValueError(f"unsupported source dialect {name!r}: only 'oracle' is supported")
    from app.orchestration.oracle_dialect import ORACLE

    return ORACLE
