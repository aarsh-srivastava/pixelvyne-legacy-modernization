"""Oracle behind the source-dialect boundary (decision 14).

Each method wraps today's code without changing it: oracle_parser (parse), features.py
through routes_for, references_by_line and build_readiness (detect), the converter
(translator), oracledb and oracle_runner (source_session), validation/errors.py
(categorize). Behaviour is exactly as before the boundary existed.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Mapping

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
        from app.parsers.oracle_parser import (
            DuplicateDefinitionError,
            ForeignSchemaDefinitionError,
            parse_sources_detailed,
        )

        try:
            parsed = parse_sources_detailed(dict(sources))
        except (DuplicateDefinitionError, ForeignSchemaDefinitionError, ObjectIdCollisionError) as exc:
            raise MigrationInputError(str(exc)) from exc
        return ParsedSources(parsed.objects, parsed.locations, parsed.declared_names)

    # 2 ------------------------------------------------------------------ detect
    def detect(self, parsed: ParsedSources, graph) -> Detection:
        from app.orchestration.readiness import build_readiness
        from app.orchestration.run_result import routes_for
        from app.parsers.references import references_by_line

        references = references_by_line(parsed.objects, graph, parsed.locations, parsed.declared_names)
        routes = routes_for(parsed.objects)
        readiness = build_readiness(parsed.objects, routes, graph, references, parsed.locations)
        return Detection(routes=routes, references=references, readiness=readiness)

    # 3 ------------------------------------------------------------------ translate
    def translator(self, deployer, objects: list[IRObject], llm):
        from app.migration.converter import OracleToPostgresConverter

        return OracleToPostgresConverter(deployer, objects, llm=llm)

    # 4 ------------------------------------------------------------------ run on the source
    @contextlib.contextmanager
    def source_session(self, env: TargetEnvironment) -> Iterator[SourceRunner]:
        driver = self.driver
        if driver is None:
            import oracledb as driver
        from app.validation.oracle_runner import run_oracle

        with driver.connect(user=env.oracle_user, password=env.oracle_password.get_secret_value(),
                            dsn=env.oracle_dsn, tcp_connect_timeout=ORACLE_CONNECT_TIMEOUT_SECONDS) as conn:
            conn.call_timeout = ORACLE_CALL_TIMEOUT_MS      # one round-trip; a hung call fails its test
            def run(obj, case, watch_tables, objects=None):
                return run_oracle(conn, obj, case, watch_tables, objects)
            yield run

    # 5 ------------------------------------------------------------------ classify errors
    def categorize(self, error: ExecutionError | None) -> str | None:
        from app.validation.errors import categorize

        return categorize("oracle", error)


#: Oracle time limits for live runs (P0, 10 Dec): connecting, and each round-trip of a test. Without
#: them a stuck procedure (a loop, a lock wait) held the run until the worker's 900 s hard stop.
#: python-oracledb: ``tcp_connect_timeout`` in seconds, ``Connection.call_timeout`` in milliseconds.
ORACLE_CONNECT_TIMEOUT_SECONDS = 10
ORACLE_CALL_TIMEOUT_MS = 60_000

#: The one Oracle dialect the engine uses by default.
ORACLE = OracleDialect()
