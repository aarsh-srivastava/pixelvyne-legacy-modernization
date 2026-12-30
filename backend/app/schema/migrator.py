"""Creates the tables and sequences in an empty PostgreSQL, copies the rows and proves both sides equal.

``LiveSchemaMigrator`` is the SchemaMigrator behind PV_TARGET_PREPARATION=migrate. The rules are in
docs/oracle-copy.md. In short:

1. Refuse first. Oracle's own dictionary, the upload, the roles and the target are read; anything without a
   rule stops the whole migration before anything is created: every outcome is ``not_run``.
2. Then one PostgreSQL transaction as pv_schema_owner: sequences and tables, rows, foreign keys, rights, and
   every check. Any error or difference rolls all of it back: every outcome is ``failed``, never ``created``.
3. Commit. Only then is anything ``created``.

Oracle is only read, in one READ ONLY transaction on a schema marked as a throwaway copy. The two databases
do not share a transaction. Converted code never runs here, nor as pv_schema_owner.

A reason names tables, columns, constraints and error codes. It never holds a value of a row, a database's
own message or a connection's address: those can hold customer data or credentials.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import SecretStr

from app.contracts import (
    ParityCheck, SchemaMigrationResult, SchemaObjectOutcome, SchemaObjectStatus, SourceFile, TargetEnvironment,
    parse_object_id,
)
from app.contracts.pipeline import COMMIT_UNKNOWN
from app.migration.compat import COMPAT_SCHEMA, changed_helpers
from app.migration.features import mask_oracle
from app.migration.prepared_target import (
    DEPLOYER_TABLE_PRIVILEGES, RUNNER_SEQUENCE_PRIVILEGES, RUNNER_TABLE_PRIVILEGES, PreparedTargetSchema, preflight,
)
from app.migration.target_roles import DEPLOYER_ROLE, RUNNER_ROLE, SCHEMA_OWNER_ROLE, role_report, schema_owner_excess
from app.migration.sequence_flow import generated_columns, passed_on
from app.migration.target_settings import settings_problems
from app.schema.data_copy import CopyRefused, copy_problems, copy_rows, oracle_fingerprint, start_read_only, target_fingerprint
from app.schema.ddl import SchemaPlan, UnsafeTargetSchema, plan_schema
from app.schema.oracle_catalog import OracleCatalog, read_oracle_catalog
from app.schema.structure_check import (
    BIGINT_MAX, byte_lengths, inventory_differences, sequence_differences, table_differences, unsupported,
)

_PACKAGE_BODY = re.compile(r'\bPACKAGE\s+BODY\s+(?:"?[\w$#]+"?\s*\.\s*)?"?([\w$#]+)', re.I)
SETUP_HINT = "run scripts/setup_target_roles.py --schema-owner on an empty target"
#: Every catalogue whose objects live in a schema: (catalogue, schema column, name column, what it is).
_IN_A_SCHEMA = (
    ("pg_class", "relnamespace", "relname", "relation"),
    ("pg_proc", "pronamespace", "proname", "routine"), ("pg_type", "typnamespace", "typname", "type"),
    ("pg_operator", "oprnamespace", "oprname", "operator"), ("pg_opclass", "opcnamespace", "opcname", "operator class"),
    ("pg_opfamily", "opfnamespace", "opfname", "operator family"),
    ("pg_collation", "collnamespace", "collname", "collation"),
    ("pg_conversion", "connamespace", "conname", "conversion"),
    ("pg_ts_config", "cfgnamespace", "cfgname", "text search configuration"),
    ("pg_ts_dict", "dictnamespace", "dictname", "text search dictionary"),
    ("pg_ts_parser", "prsnamespace", "prsname", "text search parser"),
    ("pg_ts_template", "tmplnamespace", "tmplname", "text search template"),
    ("pg_statistic_ext", "stxnamespace", "stxname", "statistics object"),
)
#: Rows that only repeat another one: a table's indexes, the type of a table's row, the array of a type.
_REPEATS = {"pg_class": "x.relkind IN ('i', 'I')",
            "pg_type": "x.typrelid <> 0 OR EXISTS (SELECT FROM pg_type e WHERE e.typarray = x.oid)"}
#: What belongs to the whole database: it can act on new tables, or change who may use them.
_DATABASE_WIDE = (
    ("SELECT evtname FROM pg_event_trigger", "event trigger"),
    ("SELECT extname FROM pg_extension WHERE extname <> 'plpgsql'", "extension"),
    ("SELECT pubname FROM pg_publication", "publication"),
    ("SELECT srvname FROM pg_foreign_server", "foreign server"),
    ("SELECT oid::text FROM pg_largeobject_metadata", "large object"),
    # pv_deployer's own come from the setup script and act only on what pv_deployer creates
    ("SELECT 'for ' || pg_get_userbyid(defaclrole) FROM pg_default_acl WHERE defaclrole <> 'pv_deployer'::regrole",
     "default privileges"),
    # everything PostgreSQL installs itself has a smaller oid (FirstNormalObjectId)
    ("SELECT castsource::regtype || ' as ' || casttarget::regtype FROM pg_cast WHERE oid >= 16384", "cast"),
    ("SELECT lanname FROM pg_language WHERE oid >= 16384", "language"),
    # for everybody in this database, such as session_replication_role, which switches keys and triggers off
    ("SELECT split_part(s.setting, '=', 1) FROM pg_db_role_setting d, unnest(d.setconfig) s(setting) "
     " WHERE d.setrole = 0 AND d.setdatabase = (SELECT oid FROM pg_database WHERE datname = current_database())",
     "database setting"),
)


class _Refused(Exception):
    """Preconditions that are not met. Each problem is safe to show."""

    def __init__(self, problems: list[str]):
        super().__init__(f"{len(problems)} problem(s)")
        self.problems = problems


@dataclass
class _Ready:
    """What the preconditions found, for the transaction."""

    catalog: OracleCatalog
    plan: SchemaPlan
    tables: dict[str, tuple[str, str]]              # Oracle name -> (PostgreSQL schema, name), in creation order
    sequences: dict[str, tuple[str, str]]
    known: dict[str, list[str]]                     # object_id -> known differences


def _connect(url: str) -> Any:
    import psycopg

    return psycopg.connect(url, connect_timeout=10)


class LiveSchemaMigrator:
    """``owner_url``: pv_schema_owner's, kept apart from TargetEnvironment so that no later stage has it.
    ``dialect``: its ``source_connection`` opens the marked Oracle copy (tests pass a stand-in)."""

    name = "LiveSchemaMigrator"

    def __init__(self, owner_url: SecretStr, dialect, connect: Callable[[str], Any] | None = None):
        self._owner_url = owner_url
        self._dialect = dialect
        self._connect = connect or _connect
        self.committed = False          # the tables of the last migrate are in the target

    def refuse(self, env: TargetEnvironment, expected: list[str], problems: list[str]) -> SchemaMigrationResult:
        """The result when the run cannot go on for another reason, so that nothing is created for it."""
        return self._stopped(env, expected, problems, False)

    def migrate(self, sources: list[SourceFile], env: TargetEnvironment, *, expected_tables: list[str],
                expected_sequences: list[str]) -> SchemaMigrationResult:
        expected = [*expected_tables, *expected_sequences]
        began = self.committed = False
        try:
            with self._dialect.source_connection(env) as oracle, \
                    contextlib.closing(self._connect(self._owner_url.get_secret_value())) as owner:
                ready = self._preconditions(oracle, owner, sources, env, expected_tables, expected_sequences)
                began = True
                outcomes = _migrate(oracle, owner, sources, ready, expected_tables, expected_sequences)
                began = "commit"
                owner.commit()
                began, self.committed = "done", True
        except Exception as exc:  # noqa: BLE001 - every cause ends as an outcome with a safe reason
            if began != "done":         # only closing a connection failed: the tables are there
                return self._stopped(env, expected, _problems(exc), began)
        return SchemaMigrationResult(mode="migrated", migrator=self.name, database=env.database_name, objects=outcomes)

    def _stopped(self, env: TargetEnvironment, expected: list[str], problems: list[str], began) -> SchemaMigrationResult:
        status, reason = SchemaObjectStatus.NOT_RUN, "Not created: the migration was refused before it began."
        if began == "commit":
            status, reason = SchemaObjectStatus.FAILED, (f"{COMMIT_UNKNOWN}, so it is not known "
                                                         "whether this was created.")
            problems = [f"{COMMIT_UNKNOWN}: look whether the target is still empty before "
                        "running again", *problems]
        elif began:
            status, reason = SchemaObjectStatus.FAILED, "Not in the target: the migration failed and was rolled back."
        return SchemaMigrationResult(
            mode="migrated", migrator=self.name, database=env.database_name, problems=problems,
            objects=[SchemaObjectOutcome(object_id=i, status=status, reason=reason) for i in expected])

    # ------------------------------------------------------------------ 1: what must hold before anything is created

    def _preconditions(self, oracle, owner, sources: list[SourceFile], env: TargetEnvironment,
                       expected_tables: list[str], expected_sequences: list[str]) -> _Ready:
        from app.migration.table_support import tables_that_cannot_migrate
        from app.parsers.oracle_parser import parse_sources
        from app.schema.active import active_schema_map
        from app.schema.schema_map import target_for

        start_read_only(oracle)
        cursor = oracle.cursor()
        catalog = read_oracle_catalog(cursor)
        parsed = parse_sources({s.name: s.text for s in sources})
        schema = catalog.owner.lower()
        target = target_for(active_schema_map(), schema)
        others = sorted({parse_object_id(o.object_id).schema for o in parsed} - {schema})
        problems = []
        if target is None:
            problems.append(f"the connected Oracle schema {schema} is not in the project's schema map")
        if others:
            problems.append(f"the upload also holds objects of Oracle schema(s) {', '.join(others)}, but one run "
                            f"migrates only the connected schema, {schema}")
        if problems:
            raise _Refused(problems)

        problems += inventory_differences(catalog, [o.object_id for o in parsed])
        in_files = {name.upper() for s in sources for name in _PACKAGE_BODY.findall(mask_oracle(s.text))}
        problems += [f"Oracle has a body of package {name.lower()}, which is not in the upload"
                     for kind, name in sorted(catalog.objects) if kind == "PACKAGE BODY" and name not in in_files]
        for name, table in sorted(catalog.tables.items()):
            found = unsupported(table) + copy_problems(table, catalog.character_set)
            found += [f"foreign key ({', '.join(c.columns).lower()}) has ON DELETE {c.delete_rule}: PostgreSQL would "
                      f"run a converted trigger that it fires as {SCHEMA_OWNER_ROLE}, which must never run converted code"
                      for c in table.constraints if c.kind == "R" and c.delete_rule != "NO ACTION"]
            problems += [f"table {name.lower()}: {text}" for text in dict.fromkeys(found)]
        try:
            plan = plan_schema([s.text for s in sources], expected_tables=expected_tables,
                               expected_sequences=expected_sequences)
        except UnsafeTargetSchema as exc:
            raise _Refused([*problems, str(exc)]) from None
        refused = tables_that_cannot_migrate(parsed) | plan.refused
        problems += [f"{object_id}: {why}" for object_id, why in sorted(refused.items())]
        known = {f"table:{schema}.{name.lower()}": [
            f"{', '.join(columns)}: Oracle limits the length in bytes and PostgreSQL in characters, so PostgreSQL "
            "accepts some longer text that has multi-byte characters"]
            for name, table in catalog.tables.items() if (columns := byte_lengths(table))}
        for name, sequence in sorted(catalog.sequences.items()):
            unsafe, unknown = sequence_risks(cursor, catalog, sequence, parsed)
            problems += [f"sequence {name.lower()}: {text}" for text in unsafe]
            if unknown:
                known[f"sequence:{schema}.{name.lower()}"] = unknown
        problems += self._target_problems(owner, env, target)
        if problems:
            raise _Refused(problems)
        return _Ready(catalog, plan, {n: (target, n.lower()) for n in catalog.tables},
                      {n: (target, n.lower()) for n in catalog.sequences}, known)

    def _target_problems(self, owner, env: TargetEnvironment, target: str) -> list[str]:
        """The three roles, on one and the same database, which is empty. Leaves the owner's transaction open."""
        where = "SELECT pg_postmaster_start_time(), oid FROM pg_database WHERE datname = current_database()"
        problems = []
        user, database = owner.execute("SELECT current_user::text, current_database()::text").fetchone()
        if user != SCHEMA_OWNER_ROLE:
            return [f"the connection that creates the tables runs as {user}, not {SCHEMA_OWNER_ROLE}: check "
                    "TARGET_SCHEMA_OWNER_URL"]
        if database != env.database_name:
            problems.append(f"the {SCHEMA_OWNER_ROLE} connection is on database {database}, not {env.database_name}: "
                            "check TARGET_SCHEMA_OWNER_URL and TARGET_DATABASE_NAME")
        with contextlib.closing(self._connect(env.deployer_url.get_secret_value())) as deployer, \
                contextlib.closing(self._connect(env.runner_url.get_secret_value())) as runner:
            here = owner.execute(where).fetchone()
            if any(conn.execute(where).fetchone() != here for conn in (deployer, runner)):
                problems.append("the target connections do not reach the same database: check TARGET_SCHEMA_OWNER_URL, "
                                "TARGET_DEPLOYER_URL and TARGET_RUNNER_URL")
            problems += settings_problems(owner, SCHEMA_OWNER_ROLE, skip=("search_path",))    # its own: pg_catalog
            problems += preflight(deployer, runner, database=env.database_name, tables=[], sequences=[])
        for role in (SCHEMA_OWNER_ROLE, DEPLOYER_ROLE, RUNNER_ROLE):
            facts = role_report(owner, role)
            wrong = [k for k in ("superuser", "createdb", "createrole", "replication", "bypassrls") if facts[k]]
            if wrong or facts["member_of"]:
                problems.append(f"{role} has more rights than it may have ({', '.join(wrong + facts['member_of'])}): "
                                f"{SETUP_HINT}")
        members = owner.execute(
            "SELECT m.member::regrole::text FROM pg_auth_members m WHERE m.roleid = %s::regrole ORDER BY 1",
            (SCHEMA_OWNER_ROLE,)).fetchall()
        if members:
            problems.append(f"{', '.join(m for (m,) in members)} can act as {SCHEMA_OWNER_ROLE}: {SETUP_HINT}")
        problems += [f"{SCHEMA_OWNER_ROLE} {what}, which it may not: {SETUP_HINT}" for what in schema_owner_excess(owner, (target,))]
        problems += [f"{SCHEMA_OWNER_ROLE} has {right} on the database, which it may not: {SETUP_HINT}"
                     for right in ("CREATE", "TEMPORARY")
                     if owner.execute("SELECT has_database_privilege(current_database(), %s)", (right,)).fetchone()[0]]
        for role in (DEPLOYER_ROLE, RUNNER_ROLE):
            if owner.execute("SELECT NOT has_schema_privilege(%s, oid, 'USAGE') FROM pg_namespace WHERE nspname = %s",
                             (role, target)).fetchone() == (True,):
                problems.append(f"{role} may not use schema {target}: run scripts/setup_target_roles.py")
        allowed = owner.execute("SELECT has_schema_privilege(oid, 'CREATE') FROM pg_namespace WHERE nspname = %s",
                                (target,)).fetchone()
        if allowed is None:
            problems.append(f"schema {target} (in the schema map) does not exist in the target")
        elif not allowed[0]:
            problems.append(f"{SCHEMA_OWNER_ROLE} may not create in schema {target}: {SETUP_HINT}")
        return problems + contents(owner, target)


def contents(conn, target: str) -> list[str]:
    """What the target already holds besides PostgreSQL's own objects and the platform's unchanged helpers.

    Nothing is ever dropped or emptied: whoever owns the target has to give an empty one."""
    found = [f"schema {name}" for (name,) in conn.execute(
        "SELECT nspname FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> ALL(%s) ORDER BY 1",
        (["information_schema", "public", COMPAT_SCHEMA, target],)).fetchall()]
    for query, what in _DATABASE_WIDE:
        found += [f"{what} {name}" for (name,) in conn.execute(f"{query} ORDER BY 1").fetchall()]
    for catalogue, schema_column, name_column, what in _IN_A_SCHEMA:
        found += [f"{what} {name}" for (name,) in conn.execute(
            f"SELECT n.nspname || '.' || x.{name_column} FROM {catalogue} x JOIN pg_namespace n ON n.oid = x.{schema_column} "
            f"WHERE n.nspname IN ('pg_catalog', 'information_schema') AND x.oid >= 16384 "
            f"AND NOT ({_REPEATS.get(catalogue, 'false')}) ORDER BY 1").fetchall()]
        # pv_compat's routines are compared one by one below; anything else in it counts
        rows = conn.execute(
            f"SELECT n.nspname || '.' || x.{name_column} FROM {catalogue} x JOIN pg_namespace n "
            f"ON n.oid = x.{schema_column} WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' "
            f"AND NOT ({_REPEATS.get(catalogue, 'false')}) AND NOT (%s AND n.nspname = %s) ORDER BY 1",
            (catalogue == "pg_proc", COMPAT_SCHEMA)).fetchall()
        found += [f"{what} {name}" for (name,) in rows]
    problems = []
    if found:
        more = f" and {len(found) - 10} more" if len(found) > 10 else ""
        problems.append(f"the target is not empty, and nothing in it is dropped or changed: {', '.join(found[:10])}{more}")
    if changed := changed_helpers(conn):
        problems.append(f"the platform's helpers are not as this version installs them: {', '.join(changed)}")
    return problems


def _runs_text(obj) -> bool:
    from app.migration.features import runs_sql_text

    try:
        return runs_sql_text(obj.source_code) is not None
    except ValueError:              # cannot be read, so nothing is ruled out
        return True


def sequence_risks(cursor, catalog: OracleCatalog, sequence, objects) -> tuple[list[str], list[str]]:
    """(why its next number is not safe, what about it nobody could check).

    LAST_NUMBER is above every number Oracle gave out, so PostgreSQL goes on from there and may leave a gap.
    It is safe when it is in the sequence's range and above every value in the columns that the code fills
    with the plain ``seq.NEXTVAL``. Any other place that names the sequence (an expression, a variable, CURRVAL,
    a string) and any dynamic SQL can put a number where nobody looked: that is "not ruled out", never safe.
    That does not say which numbers Oracle gave out before."""
    from app.contracts import ObjectType
    from app.validation.generic import _code, filled_columns

    unsafe, unknown = [], []
    if not sequence.min_value <= sequence.last_number <= min(sequence.max_value, BIGINT_MAX):
        unsafe.append("its next number is outside its range, so it can give none")
    if sequence.min_value < -BIGINT_MAX - 1:
        unsafe.append("its MINVALUE is below PostgreSQL's smallest")
    # each place that names it, strings and comments too; only a value that is nothing but its next number names a column
    named = re.compile(rf"(?<![\w$#]){re.escape(sequence.name)}(?![\w$#])", re.I)
    plain = re.compile(rf"\A\s*(?:[\w$#]+\s*\.\s*)?{re.escape(sequence.name)}\s*\.\s*NEXTVAL\s*\Z", re.I)
    columns = filled_columns(objects, plain)
    code = [o for o in objects if o.type not in (ObjectType.TABLE, ObjectType.SEQUENCE)]
    uses = sum(len(named.findall(o.source_code)) for o in code)
    uses += sum(len(named.findall(c.default or "")) for t in catalog.tables.values() for c in t.columns)
    if not uses:
        unknown.append("no code in the upload uses it, so nothing shows which column its numbers must not collide with")
    elif len(columns) < uses:
        unknown.append("the code also uses it in another way than to fill a column with its plain next number, so a "
                       "collision there was not ruled out")
    if any(_runs_text(o) for o in code):
        unknown.append("the code runs dynamic SQL, which could use it too, so a collision there was not ruled out")
    generated = generated_columns(objects)
    if keeps := sorted(o.object_id for o in code if o.type is not ObjectType.PACKAGE
                       and passed_on(_code(o), generated)):
        unknown.append(f"{', '.join(keeps[:3])}{' and more' if len(keeps) > 3 else ''} keeps a sequence number and passes "
                       "it on, so a collision in another table was not ruled out")
    for table, column in sorted(set(columns)):
        found = catalog.tables.get(table.split(".")[-1].upper())
        source = next((c for c in found.columns if c.name == column.upper()), None) if found else None
        if source is None or source.data_type != "NUMBER":
            unknown.append(f"its numbers go to {table}.{column}, which could not be compared with them")
            continue
        cursor.execute(f'SELECT MAX("{source.name}") FROM "{found.name}"')
        [highest] = cursor.fetchone()
        if highest is not None and highest >= sequence.last_number:
            unsafe.append(f"{table}.{column} already holds a number that it would still give out")
    return unsafe, unknown


# ---------------------------------------------------------------------- 2: the one transaction

def _migrate(oracle, owner, sources: list[SourceFile], ready: _Ready, expected_tables: list[str],
             expected_sequences: list[str]) -> list[SchemaObjectOutcome]:
    """Create, copy and check on ``owner`` without a commit; the outcomes, or _Refused with every difference."""
    from psycopg import sql

    catalog = ready.catalog
    keys = [s for s in ready.plan.statements if s.startswith("ALTER TABLE ")]
    for statement in ready.plan.statements:
        if statement not in keys:
            owner.execute(statement)
    sent = {}
    for name, place in ready.tables.items():
        sent[name] = copy_rows(oracle.cursor(), owner, catalog.tables[name], place)
    for statement in keys:              # the copied rows are checked against each foreign key
        owner.execute(statement)

    def grant(privileges: tuple[str, ...], kind: str, place: tuple[str, str], role: str) -> None:
        owner.execute(sql.SQL(f"GRANT {', '.join(privileges)} ON {kind} {{}} TO {{}}").format(
            sql.Identifier(*place), sql.Identifier(role)))

    for place in ready.tables.values():
        grant(DEPLOYER_TABLE_PRIVILEGES, "TABLE", place, DEPLOYER_ROLE)
        grant(RUNNER_TABLE_PRIVILEGES, "TABLE", place, RUNNER_ROLE)
    for name, place in ready.sequences.items():
        owner.execute("SELECT setval(%s::regclass, %s, false)", (".".join(place), catalog.sequences[name].last_number))
        grant(RUNNER_SEQUENCE_PRIVILEGES, "SEQUENCE", place, RUNNER_ROLE)

    # Against Oracle itself: structure, the next numbers and every row, each side read again.
    problems, parity = [], {}
    for name, place in ready.tables.items():
        table = catalog.tables[name]
        problems += [f"table {place[1]}: {text}" for text in
                     table_differences(owner, table, catalog.owner, ready.tables)]
        source, target = oracle_fingerprint(oracle.cursor(), table), target_fingerprint(owner, table, place)
        parity[place[1]] = ParityCheck(oracle_rows=source.rows, target_rows=target.rows,
                                       oracle_checksum=source.checksum, target_checksum=target.checksum)
        if not parity[place[1]].matches or sent[name] != target.rows:
            problems.append(f"table {place[1]}: the rows differ after the copy (Oracle {source.rows}, sent {sent[name]}, "
                            f"PostgreSQL {target.rows}{'' if source.rows != target.rows else '; the checksums differ'})")
    for name, place in ready.sequences.items():
        problems += [f"sequence {place[1]}: {text}" for text in sequence_differences(owner, catalog, name, place)]
    # And against the uploaded DDL, with the check a prepared target gets (columns, keys, defaults, rights).
    owner.execute('SET LOCAL search_path = "$user", public')
    checked, _, _ = PreparedTargetSchema().compare(owner, sources, expected_tables=expected_tables,
                                                   expected_sequences=expected_sequences)
    problems += [f"{o.object_id} is not as the uploaded DDL defines it: {o.reason}" for o in checked if not o.ready]
    if problems:
        raise _Refused(problems)
    return [_created(o, ready, sent, parity) for o in checked]


def _created(checked: SchemaObjectOutcome, ready: _Ready, sent: dict[str, int],
             parity: dict[str, ParityCheck]) -> SchemaObjectOutcome:
    ref = parse_object_id(checked.object_id)
    known = ready.known.get(checked.object_id, [])
    evidence: dict[str, Any] = {}
    if ref.kind == "table":
        rows = sent[ref.name.upper()]
        evidence = {"rows_copied": rows, "parity": parity[ref.name]}
        reason = (f"Created as Oracle's dictionary and the uploaded DDL define it. {rows} row(s) copied; both databases "
                  "have the same number of rows and the same checksum.")
    else:
        reason = (f"Created. Its next number is {ready.catalog.sequences[ref.name.upper()].last_number}, Oracle's LAST_NUMBER: "
                  "above every number Oracle gave out, and some may be skipped.")
    return SchemaObjectOutcome(object_id=checked.object_id, status=SchemaObjectStatus.CREATED, reason=reason,
                               definition=checked.definition, known_differences=known, **evidence)


def _problems(exc: Exception) -> list[str]:
    """The cause in words that hold no value, no driver message and no address."""
    import psycopg

    from app.orchestration.live_engine import LiveRunRefused

    if isinstance(exc, _Refused):
        return exc.problems
    if isinstance(exc, (CopyRefused, LiveRunRefused)):      # their messages are written for the user
        return [str(exc)]
    if isinstance(exc, psycopg.Error):
        where = [f"{what} {name}" for what, name in (("table", exc.diag.table_name), ("constraint", exc.diag.constraint_name))
                 if name]
        return [f"PostgreSQL stopped the migration ({type(exc).__name__}, SQLSTATE {exc.sqlstate or 'none'}"
                f"{', ' + ', '.join(where) if where else ''})"]
    code = getattr(exc.args[0], "full_code", None) if exc.args else None
    if isinstance(code, str) and re.fullmatch(r"[A-Z]{3}-\d{1,5}", code):
        return [f"Oracle or its driver stopped the migration ({code})"]
    return [f"the migration stopped unexpectedly ({type(exc).__name__})"]
