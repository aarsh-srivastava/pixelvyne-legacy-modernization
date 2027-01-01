"""Oracle behind the source-dialect boundary (decision 14).

Each method wraps today's code without changing it: oracle_parser (parse), features.py
through routes_for, references_by_line and build_readiness (detect), the converter
(translator), oracledb and oracle_runner (source_session), validation/errors.py
(categorize). Behaviour is exactly as before the boundary existed.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Mapping
from typing import Any

from app.contracts import ExecutionError, IRObject, MigrationInputError, ObjectIdCollisionError, TargetEnvironment
from app.orchestration.dialect import Detection, ParsedSources, SourceRunner


class OracleDialect:
    """``driver``: the oracledb module to connect with (None: import oracledb). Tests pass a
    stand-in, as run_repair.py's tests always have."""

    name = "oracle"

    def __init__(self, driver=None):
        self.driver = driver

    # 1 ------------------------------------------------------------------ parse
    def parse(self, sources: Mapping[str, str]) -> ParsedSources:
        from app.migration.package_ddl import changes
        from app.parsers.oracle_parser import (
            DuplicateDefinitionError,
            AmbiguousSchemaError,
            parse_sources_detailed,
        )

        try:
            parsed = parse_sources_detailed(dict(sources))
        except (DuplicateDefinitionError, AmbiguousSchemaError, ObjectIdCollisionError) as exc:
            raise MigrationInputError(str(exc)) from exc
        if parsed.unread and not parsed.objects:
            # A finding needs an object to stand on, and a run of no object would look like a success.
            listed = "; ".join(f"{u.file} line {u.lines[0]}: {u.what}" for u in parsed.unread[:10])
            more = f"; and {len(parsed.unread) - 10} more" if len(parsed.unread) > 10 else ""
            raise MigrationInputError("the upload holds no table, view, sequence, routine, package or trigger, only "
                                      f"statements PixelVyne does not read: {listed}{more}")
        return ParsedSources(parsed.objects, parsed.locations, parsed.declared_names, parsed.declared_schemas,
                             parsed.reference_notes, parsed.joined_words, parsed.unread,
                             parsed.reenabled_triggers, changes(sources, parsed.objects, parsed.locations))

    # 2 ------------------------------------------------------------------ detect
    def detect(self, parsed: ParsedSources, graph) -> Detection:
        from app.migration.null_uniqueness import nullable_unique_keys
        from app.migration.number_read_back import read_back
        from app.migration.unverified import changed_by_unread, later_keys
        from app.migration.table_reach import with_unseen_uses
        from app.orchestration.readiness import build_readiness
        from app.orchestration.run_result import routes_for
        from app.parsers.references import references_by_line

        references = references_by_line(parsed.objects, graph, parsed.locations, parsed.declared_names,
                                        parsed.declared_schemas)
        routes = routes_for(parsed.objects)
        readiness = build_readiness(parsed.objects, routes, graph, references, parsed.locations,
                                    reference_notes=parsed.reference_notes, joined_words=parsed.joined_words,
                                    unread=parsed.unread, reenabled_triggers=parsed.reenabled_triggers,
                                    changes=parsed.changes)
        keys = later_keys(parsed.unread, parsed.objects)
        return Detection(routes=routes, references=references, readiness=readiness,
                         reach=with_unseen_uses(parsed.objects, graph, parsed.joined_words, [key for key, _ in keys]),
                         changed=changed_by_unread(parsed.unread, parsed.objects, parsed.locations, parsed.reenabled_triggers),
                         later_keys=keys,
                         looser_keys=nullable_unique_keys(parsed.objects), read_back=read_back(parsed.objects))

    # 3 ------------------------------------------------------------------ translate
    def translator(self, deployer, objects: list[IRObject], llm):
        from app.migration.converter import OracleToPostgresConverter

        return OracleToPostgresConverter(deployer, objects, llm=llm)

    # 4 ------------------------------------------------------------------ run on the source
    @contextlib.contextmanager
    def source_session(self, env: TargetEnvironment) -> Iterator[SourceRunner]:
        from app.validation.oracle_runner import run_oracle

        with self.source_connection(env) as conn:
            def run(obj, case, watch_tables, objects=None):
                return run_oracle(conn, obj, case, watch_tables, objects)
            yield run

    @contextlib.contextmanager
    def source_connection(self, env: TargetEnvironment) -> Iterator[Any]:
        """A connection to the throwaway copy, with the time limits; refused without the marker table."""
        driver = self.driver
        if driver is None:
            import oracledb as driver
        from app.orchestration.source_guard import require_disposable_copy

        connect_seconds, call_ms = oracle_time_limits()
        with driver.connect(user=env.oracle_user, password=env.oracle_password.get_secret_value(),
                            dsn=env.oracle_dsn, tcp_connect_timeout=connect_seconds) as conn:
            conn.call_timeout = call_ms      # one round-trip; a hung call fails its test (never passes)
            require_disposable_copy(conn)    # before any code runs on this connection

            yield conn

    # 5 ------------------------------------------------------------------ classify errors
    def categorize(self, error: ExecutionError | None) -> str | None:
        from app.validation.errors import categorize

        return categorize("oracle", error)


def oracle_time_limits() -> tuple[float, int]:
    """Oracle time limits of live runs (P0): connecting (s) and each round-trip of a test (ms).

    Settings ORACLE_CONNECT_TIMEOUT_SECONDS (10) and ORACLE_CALL_TIMEOUT_SECONDS (60). Without them a
    stuck procedure (a loop, a lock wait) held the run until the worker's 900 s hard stop.
    python-oracledb: ``tcp_connect_timeout`` in seconds, ``Connection.call_timeout`` in milliseconds."""
    from app.config import settings

    return float(settings.ORACLE_CONNECT_TIMEOUT_SECONDS), int(settings.ORACLE_CALL_TIMEOUT_SECONDS * 1000)

#: The one Oracle dialect the engine uses by default.
ORACLE = OracleDialect()
