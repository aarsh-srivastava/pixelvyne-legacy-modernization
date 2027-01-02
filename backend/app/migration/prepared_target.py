"""Is the target prepared? The F1 pre-flight, and the PreparedTargetSchema stand-in (contract 0.7).

**Pre-flight** (approved by Aarsh on 17 Nov as F1; moved here unchanged from
scripts/run_repair.py, which still imports it): read-only catalogue checks that the
deployer and runner connections run as pv_deployer and pv_runner on the configured
database, that every expected table and sequence exists in public, that both roles hold
exactly the rights setup_target_roles.py grants, and that the pv_compat helper is
installed, admin-owned and usable. ``preflight`` returns every problem with its fix.

**PreparedTargetSchema** is the SchemaMigrator stand-in until M3: it creates nothing. It
runs the same pre-flight (plus the check for objects pv_deployer does not own) and
reports, per expected table and sequence, ``present`` (with its TableDef or SequenceDef
read from the catalogue), ``missing``, or ``mismatch``. ``present`` means every property
below matches the Oracle DDL in the sources; any difference, and anything it cannot check,
is a ``mismatch`` with the reason (Aarsh's v0.7 review, 19 Nov):

* tables: the column names; each column's type (the Oracle type through the converter's
  type rule, ``translate_type``); NOT NULL (declared, or implied by the primary key); the
  default (literals only: a non-literal Oracle default such as SYSDATE cannot be checked
  here and is a mismatch, M3 creates those); the primary key; unique keys; foreign keys
  (columns, referenced table with its schema, referenced columns, ON DELETE, and how it works: ON UPDATE,
  DEFERRABLE, NOT VALID, MATCH, checks switched off), wherever the upload declares them (table_constraints);
  CHECK rules by what they allow (check_rules); the rights setup_target_roles.py grants.
* sequences: START WITH, INCREMENT BY, MINVALUE and CYCLE, with Oracle's defaults when
  the DDL leaves them out; MAXVALUE only when declared (Oracle's default, 10^28 - 1, does
  not fit a PostgreSQL sequence); the runner's rights.

It checks the schema, never the data: parity (A15) stays ``not_checked`` in prepared mode.
It needs only the deployer and runner connections, never the admin URL, and leaves both
rolled back.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import lru_cache

import sqlglot
from sqlglot import exp

from app.contracts import (
    ColumnDef,
    ForeignKeyDef,
    SchemaMigrationResult,
    SchemaObjectOutcome,
    SchemaObjectStatus,
    SequenceDef,
    SourceFile,
    TableDef,
    TargetEnvironment,
    parse_object_id,
)
from app.contracts.object_ids import IDENTIFIER_PATTERN
from app.migration import check_rules
from app.migration.compat import COMPAT_SCHEMA, HELPERS
from app.migration.features import mask_oracle
from app.migration.owner_triggers import triggers_run_as_owner
from app.migration.plsql_translator import column_type_as_written, text_for_types, translate_type
from app.migration.table_constraints import Change, Constraint, Item, tables_meant, upload_statements
from app.migration.target_roles import DEPLOYER_ROLE, RUNNER_ROLE
from app.migration.target_settings import settings_problems

TARGET_SCHEMA = "public"   # phase 1 (D8): the sample's tables live in public under their source names


# ---------------------------------------------------------------- F1 pre-flight (moved unchanged)

#: The routines pv_deployer may find but not own: the platform helpers (step 7d, and R14's loop
#: check), exactly these signatures and admin-owned. Anything else in pv_compat, or any other
#: overload, still counts.
PLATFORM_HELPER_ARGTYPES = "25 16"   # connect_by_path_checked(text, boolean) as pg_proc.proargtypes
_HELPER_KEYS = [f"{name}:{argtypes}" for name, _signature, argtypes, _kind in HELPERS]


def foreign_routines(conn) -> list[str]:
    """Routines, views or triggers in the target that pv_deployer does not own (e.g. seeded stand-ins).

    Only the approved platform helper is not counted, and only while a superuser owns it; the
    pre-flight checks the helper separately. Routines are reported as schema.name(argument types).
    """
    rows = conn.execute(
        "SELECT n.nspname || '.' || p.proname || '(' || oidvectortypes(p.proargtypes) || ')' "
        "  FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_roles r ON r.oid = p.proowner "
        " WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND r.rolname <> 'pv_deployer' "
        "   AND NOT (n.nspname = %s AND p.proname || ':' || p.proargtypes::text = ANY(%s) AND r.rolsuper)",
        (COMPAT_SCHEMA, _HELPER_KEYS),
    ).fetchall()
    found = [r[0] for r in rows]
    views = conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.relkind = 'v' AND n.nspname = 'public' AND pg_get_userbyid(c.relowner) <> 'pv_deployer'"
    ).fetchall()
    return sorted(found + [f"public.{v[0]} (view)" for v in views])


# What setup_target_roles.py grants (target_roles.ensure_roles); the pre-flight checks exactly these.
DEPLOYER_TABLE_PRIVILEGES = ("SELECT", "REFERENCES", "TRIGGER")
RUNNER_TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
RUNNER_SEQUENCE_PRIVILEGES = ("USAGE", "SELECT")
RESET_HINT = "run scripts/seed_target.py --schema-only, then scripts/setup_target_roles.py"
ROLES_HINT = "run scripts/setup_target_roles.py"


def _missing(conn, role: str, kind: str, found: dict[str, int], privileges: tuple[str, ...]) -> list[str]:
    """'name (PRIV, PRIV)' for each existing public table or sequence the role lacks privileges on.

    By OID, so the check works even when the connection itself has no USAGE on public (a name
    would have to be looked up in the schema first, which needs that USAGE)."""
    out = []
    for name, oid in sorted(found.items()):
        lacking = [p for p in privileges
                   if not conn.execute(f"SELECT has_{kind}_privilege(%s, %s::oid, %s)", (role, oid, p)).fetchone()[0]]
        if lacking:
            out.append(f"{name} ({', '.join(lacking)})")
    return out


def _qualified(names) -> list[tuple[str, str]]:
    """(schema, name) pairs; a bare name is in public (callers from before schema maps)."""
    return sorted({(TARGET_SCHEMA, n) if isinstance(n, str) else tuple(n) for n in names})


def _shown(schema: str, name: str) -> str:
    return name if schema == TARGET_SCHEMA else f"{schema}.{name}"


def preflight(deployer, runner, *, database: str, tables: list, sequences: list) -> list[str]:
    """Every reason the target is not ready for the real converter; empty when it is.

    ``tables`` and ``sequences``: names in public, or (PostgreSQL schema, name) pairs, the schema
    each one's Oracle schema maps to. Read-only catalogue queries (both connections are rolled back
    afterwards). Called before the converter or Gemini exists, so a failure here costs no Gemini call.
    """
    tables, sequences = _qualified(tables), _qualified(sequences)
    problems: list[str] = []
    try:
        for conn, role, variable in ((deployer, DEPLOYER_ROLE, "TARGET_DEPLOYER_URL"),
                                     (runner, RUNNER_ROLE, "TARGET_RUNNER_URL")):
            user, db = conn.execute("SELECT current_user, current_database()").fetchone()
            if user != role:
                problems.append(f"the {role} connection runs as {user}, not {role}: check {variable}")
            if db != database:
                problems.append(f"the {role} connection is on database {db}, not {database}: check {variable} "
                                "and TARGET_DATABASE_NAME")
            problems += settings_problems(conn, role)

        wanted = [f"{schema}.{name}" for schema, name in tables + sequences]
        rows = deployer.execute(
            "SELECT n.nspname, c.relname, c.relkind, c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname || '.' || c.relname = ANY(%s)", (wanted,)).fetchall()
        found_tables = {_shown(ns, n): oid for ns, n, k, oid in rows if k in ("r", "p") and (ns, n) in tables}
        found_sequences = {_shown(ns, n): oid for ns, n, k, oid in rows if k == "S" and (ns, n) in sequences}
        for kind, names, found in (("table", tables, found_tables), ("sequence", sequences, found_sequences)):
            for schema in sorted({ns for ns, _ in names}):
                absent = sorted(n for ns, n in names if ns == schema and _shown(ns, n) not in found)
                if absent:
                    problems.append(f"missing {kind}(s) in {schema}: {', '.join(absent)}: {RESET_HINT}")

        needed = [(DEPLOYER_ROLE, TARGET_SCHEMA, "USAGE"), (DEPLOYER_ROLE, TARGET_SCHEMA, "CREATE"),
                  (RUNNER_ROLE, TARGET_SCHEMA, "USAGE")]
        for schema in sorted({ns for ns, _ in tables + sequences} - {TARGET_SCHEMA}):
            # another mapped schema: the routines in public read and write its tables, nothing is created there
            if not deployer.execute("SELECT EXISTS (SELECT FROM pg_namespace WHERE nspname = %s)", (schema,)).fetchone()[0]:
                problems.append(f"schema {schema} (in the schema map) does not exist in the target: {RESET_HINT}")
                continue
            needed += [(DEPLOYER_ROLE, schema, "USAGE"), (RUNNER_ROLE, schema, "USAGE")]
        for role, schema, privilege in needed:
            if not deployer.execute("SELECT has_schema_privilege(%s, %s, %s)", (role, schema, privilege)).fetchone()[0]:
                problems.append(f"{role} lacks {privilege} on schema {schema}: {ROLES_HINT}")
        for role, kind, names, privileges in (
            (DEPLOYER_ROLE, "table", found_tables, DEPLOYER_TABLE_PRIVILEGES),
            (RUNNER_ROLE, "table", found_tables, RUNNER_TABLE_PRIVILEGES),
            (RUNNER_ROLE, "sequence", found_sequences, RUNNER_SEQUENCE_PRIVILEGES),
        ):
            lacking = _missing(deployer, role, kind, names, privileges)
            if lacking:
                problems.append(f"{role} lacks rights on {kind}(s) {'; '.join(lacking)}: {ROLES_HINT}")

        # left by an earlier run: a test that changes the referenced table would fire it
        problems += [f"{found}, but converted code may only run as {RUNNER_ROLE}: drop that trigger, or {RESET_HINT}"
                     for found in triggers_run_as_owner(deployer)]

        for name, signature, argtypes, _kind in HELPERS:
            helper = deployer.execute(
                "SELECT p.oid, r.rolname, r.rolsuper FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "JOIN pg_roles r ON r.oid = p.proowner "
                "WHERE n.nspname = %s AND p.proname = %s AND p.proargtypes = %s::oidvector",
                (COMPAT_SCHEMA, name, argtypes)).fetchone()
            if helper is None:
                problems.append(f"{COMPAT_SCHEMA}.{signature} is not installed: {ROLES_HINT}")
                continue
            if not helper[2]:   # admin-owned by design; the two restricted roles are never superusers
                problems.append(f"{COMPAT_SCHEMA}.{name} is owned by {helper[1]}, not by the admin "
                                f"that ran setup: {ROLES_HINT}")
            for role in (DEPLOYER_ROLE, RUNNER_ROLE):
                usable = deployer.execute(
                    "SELECT has_schema_privilege(%s, %s, 'USAGE') AND has_function_privilege(%s, %s, 'EXECUTE')",
                    (role, COMPAT_SCHEMA, role, helper[0])).fetchone()[0]
                if not usable:
                    problems.append(f"{role} cannot use {COMPAT_SCHEMA}.{name}: {ROLES_HINT}")
    finally:
        deployer.rollback()
        runner.rollback()
    return problems


# ---------------------------------------------------------------- the Oracle DDL's definitions

#: Types translate_type maps for a variable, but a stored column loses something in the mapping: bytea has no
#: length limit, timestamptz keeps no time zone, and a converted WHERE f = 0.1 finds no row of a real column that
#: holds 0.1 (nothing wrong was shown for BINARY_DOUBLE; it waits with it). Each needs its own rule (29 Dec).
_NOT_FOR_A_COLUMN = re.compile(r"RAW\b|BINARY_(?:FLOAT|DOUBLE)\b|TIMESTAMP\s*(?:\(\s*\d\s*\))?\s+WITH\s+TIME\s+ZONE", re.I)

@dataclass(frozen=True)
class OracleColumn:
    name: str
    oracle_type: str             # "" when the declaration gives none
    not_null: bool
    default: str | None          # the Oracle default as written, e.g. "'ACTIVE'" or "SYSDATE"
    #: what the declaration holds that no rule covers, one phrase each: identity, a quoted "Amount", ...
    without_rule: tuple[str, ...] = ()

    def problems(self) -> list[str]:
        """Why PixelVyne cannot create or check this column; empty when it can."""
        found = list(self.without_rule)
        try:
            if self.oracle_type:         # else without_rule says it
                translate_type(self.oracle_type)
        except ValueError:
            found.append(f"Oracle type {self.oracle_type} has no type rule")
        else:
            if _NOT_FOR_A_COLUMN.match(self.oracle_type):
                found.append(f"{self.oracle_type} has no approved rule for a table's column")
        return [f"column {self.name}: {text}" for text in found]


@dataclass(frozen=True)
class OracleForeignKey:
    columns: tuple[str, ...]
    ref_schema: str | None       # None: same schema as the table
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: str
    #: the reference as written when a part of it is a quoted name that is not the plain, upper-case one
    #: ("Hr".dept, "MY DEPT"), which ref_schema and ref_table fold; else None
    quoted: str | None = None
    deferrable: bool = False
    initially_deferred: bool = False
    validated: bool = True       # False: NOVALIDATE, Oracle kept rows that may break it

    @property
    def options(self) -> str:
        """How it works beyond ON DELETE, in the words pg_get_constraintdef uses."""
        return " ".join(["DEFERRABLE"] * self.deferrable + ["INITIALLY DEFERRED"] * self.initially_deferred
                        + ["NOT VALID"] * (not self.validated))

    def unclear(self, schema: str) -> str | None:
        """Why this key, of a table of ``schema``, cannot be tied to one table; None when it can. The rules
        are table_support.unclear_keys', for code that has only the DDL."""
        from app.schema.schema_map import upload_schema

        if self.quoted:
            return (f"references {self.quoted}, a quoted, case-sensitive name or one with other signs, which Oracle keeps "
                    "apart from its folded form")
        if self.ref_schema is None and schema != upload_schema():
            return (f"references {self.ref_table} without a schema, which may mean {schema}.{self.ref_table} or "
                    f"{upload_schema()}.{self.ref_table}")
        return None


@dataclass
class OracleTable:
    name: str
    columns: dict[str, OracleColumn] = field(default_factory=dict)
    primary_key: list[str] = field(default_factory=list)
    unique: set[tuple[str, ...]] = field(default_factory=set)
    foreign_keys: set[OracleForeignKey] = field(default_factory=set)
    #: what its CHECKs demand (check_rules), without IS NOT NULL, which its columns' not_null says
    checks: set[check_rules.Rule] = field(default_factory=set)
    #: what the table itself holds that no rule covers, one phrase each: a DISABLE constraint, a CHECK that is not read
    without_rule: list[str] = field(default_factory=list)
    #: each constraint but a foreign key that Oracle never checked against the rows it had
    not_validated: list[str] = field(default_factory=list)
    #: declared with a quoted, case-sensitive name or schema ("Emp", "Hr".emp): its key folds case, so the test harness
    #: never samples, seeds or watches it (oracle_tables leaves it out)
    quoted_case: bool = False

    def problems(self) -> list[str]:
        """Why PixelVyne cannot create or check this table as declared; empty when it can."""
        found = [p for column in self.columns.values() for p in column.problems()] + self.without_rule
        found += [f"its constraint {shown} is NOVALIDATE (Oracle kept rows that may break it), which has no rule yet"
                  for shown in self.not_validated]
        return list(dict.fromkeys(found))


@dataclass(frozen=True)
class OracleSequence:
    name: str
    start_with: int | None
    increment_by: int | None
    min_value: int | None
    max_value: int | None
    cycle: bool | None


def _plain(name: str) -> str:
    return name.strip('"').lower()


def _quoted_case(written: str) -> bool:
    """Whether a name as written is quoted and not the plain, upper-case one ("Dept", "MY DEPT"): to Oracle not
    the name its folded form is."""
    from app.schema.schema_map import quoted_lookalike

    return quoted_lookalike(written) or (written[:1] == '"' and not IDENTIFIER_PATTERN.match(_plain(written)))


def _foreign_key(key: Constraint) -> OracleForeignKey:
    return OracleForeignKey(tuple(map(_plain, key.columns)), _plain(key.target[0]) if len(key.target) == 2 else None,
                            _plain(key.target[-1]), tuple(map(_plain, key.ref_columns)), key.on_delete,
                            ".".join(key.target) if any(map(_quoted_case, key.target)) else None,
                            key.deferrable, key.initially_deferred, not key.not_validated)


_NO_TYPE = "it is declared without a type (Oracle takes it from the key it references or from its expression)"


@lru_cache(maxsize=4096)
def _declaration(text: str) -> tuple[str, str | None, tuple[str, ...]]:
    """(type, default, what has no rule) of a column's declaration after its name, its constraints taken out."""
    source = f"CREATE TABLE t (c {text})"
    unread = "", None, (f"its declaration {text} is in a form PixelVyne does not read",)
    try:
        parsed = sqlglot.parse_one(source, read="oracle")
    except sqlglot.errors.SqlglotError:
        return unread
    items = parsed.this.expressions if isinstance(parsed, exp.Create) and isinstance(parsed.this, exp.Schema) else []
    if len(items) != 1 or not isinstance(items[0], exp.ColumnDef | exp.Identifier):
        return unread
    item = items[0] if isinstance(items[0], exp.ColumnDef) else exp.ColumnDef(this=items[0])
    found, default = [], None
    if item.args.get("kind") is None:
        found.append(_NO_TYPE)
    for constraint in item.args.get("constraints") or []:
        kind = constraint.args.get("kind")
        clause = constraint.sql(dialect="oracle")
        if isinstance(kind, exp.DefaultColumnConstraint):
            default = kind.this.sql(dialect="oracle")
        elif isinstance(kind, exp.NotNullColumnConstraint) and kind.args.get("allow_null"):
            continue
        elif "USING_NLS_COMP" not in clause.upper():     # Oracle's default
            found.append(f"{clause} has no rule")
    return (column_type_as_written(item, text_for_types(source)) if item.args.get("kind") else ""), default, tuple(found)


def _column(item: Item, not_null: bool) -> OracleColumn:
    oracle_type, default, without_rule = _declaration(" ".join(item.text[len(item.name):].split())
                                                      if "'" not in item.text else item.text[len(item.name):].strip())
    if _quoted_case(item.name) or not IDENTIFIER_PATTERN.match(_plain(item.name)):
        without_rule += (f"its name is declared as {item.name}, a quoted name that PixelVyne does not support yet: "
                         "Oracle keeps its exact spelling",)
    return OracleColumn(_plain(item.name), oracle_type, not_null, default, without_rule)


#: What may follow a table's columns and says only how Oracle stores it.
_STORAGE = re.compile(
    r"\bSEGMENT\s+CREATION\s+(?:IMMEDIATE|DEFERRED)\b|\b(?:PCTFREE|PCTUSED|INITRANS|MAXTRANS)\s+\d+|\bSTORAGE\s*\([^()]*\)"
    r"|\bTABLESPACE\s*(?:\"[^\"]+\"|[\w$#]+)|\bNOCOMPRESS\b|\bCOMPRESS(?:\s+(?:BASIC|\d+))?\b|\b(?:NO)?LOGGING\b|\bNOPARALLEL\b|\bPARALLEL(?:\s+\d+)?\b"
    r"|\b(?:NO)?CACHE\b|\b(?:NO)?MONITORING\b|\bORGANIZATION\s+(?:HEAP|INDEX)\b|\b(?:EN|DIS)ABLE\s+ROW\s+MOVEMENT\b", re.I)


def _tail_problem(tail: str) -> list[str]:
    """Why what follows the table's columns is not read: a partition or a cluster has no rule yet."""
    rest = " ".join(_STORAGE.sub(" ", tail).split())
    return [] if not rest else [f"what follows its columns, {rest[:120]}, is in a form PixelVyne does not read"]


def _key(schema: str, name: str) -> str:
    """The test harness's key for a table (validation/table_names.py): its name in the upload schema,
    schema.name in any other."""
    from app.schema.schema_map import upload_schema

    return name if schema == upload_schema() else f"{schema}.{name}"


def oracle_tables(sources: Iterable[str]) -> dict[str, OracleTable]:
    """{table key: its definition} from the Oracle CREATE TABLE statements of the sources: ``employees``
    for the upload schema's table, ``hr.employees`` for another schema's (multi-schema uploads), so two
    tables of one name never merge or pass for each other. ``oracle_tables_by_schema`` keys by pairs."""
    return {_key(schema, name): table for (schema, name), table in oracle_tables_by_schema(sources).items()
            if not table.quoted_case}     # "Emp" would be read as EMP / emp: never sampled, seeded or watched


def oracle_tables_by_schema(sources: Iterable[str]) -> dict[tuple[str, str], OracleTable]:
    """{(schema, table name): its definition}, lower case; an unqualified table is the upload schema's."""
    from app.parsers.oracle_parser import oracle_canonical
    from app.schema.schema_map import upload_schema

    upload = upload_schema()
    tables: dict[tuple[str, str], OracleTable] = {}
    stored: dict[tuple[str, str], tuple[str, str]] = {}          # the name as Oracle stores it -> its key
    given: dict[tuple[str, str], list[Constraint]] = {}
    columns: dict[tuple[str, str], tuple[list[Change], set[str]]] = {}
    changes, created, enabled = [], {}, set()
    for number, made in enumerate(upload_statements(sources)):
        for statement in made:
            if statement.kind != "table":
                changes += [(number, statement)] if statement.kind in ("alter", "index") else []
                continue
            owner, name = statement.table if len(statement.table) == 2 else (upload, statement.table[0])
            key = (_plain(owner), _plain(name))
            stored[oracle_canonical(owner), oracle_canonical(name)] = key
            created[key] = number, statement.start
            table = tables.setdefault(key, OracleTable(key[1], quoted_case=_quoted_case(owner) or _quoted_case(name)))
            table.without_rule += statement.problems + _tail_problem(statement.tail)
            given.setdefault(key, []).extend(statement.constraints)
            required = {_plain(c.columns[0]) for c in statement.constraints if c.kind == "not_null" and c.columns}
            for item in statement.items:
                column = _column(item, _plain(item.name) in required)
                # "Name" and NAME are two columns to Oracle and one here: neither's problem may hide the other's
                if twin := table.columns.get(column.name):
                    column = replace(column, without_rule=twin.without_rule + column.without_rule)
                table.columns[column.name] = column
    for number, statement in changes:                            # wherever they stand: also before their table
        for place in tables_meant(statement, stored):
            key = stored[place]
            if len(statement.table) == 1 and key[0] != upload and statement.says_something:
                tables[key].without_rule.append(
                    f"a statement changes {_plain(statement.table[0])} without naming its schema, and the "
                    f"upload schema has no such table, so {'.'.join(key)} may be meant")
            tables[key].without_rule += statement.problems
            enabled |= {key} if statement.enables else set()
            given[key] += statement.constraints
            if statement.changes and created[key][0] == number and statement.start < created[key][1]:
                tables[key].without_rule.append("an ALTER TABLE changes its columns before its CREATE TABLE, so an older table "
                                                "of this name may be meant")
            added, gone = columns.setdefault(key, ([], set()))
            added += statement.changes
            gone |= {_plain(name) for name in statement.gone}
    for key, (added, gone) in columns.items():
        _change_columns(tables[key], added, gone)
    for key, constraints in given.items():
        _constrain(tables[key], constraints)
        if key in enabled and any(not k.validated for k in tables[key].foreign_keys):
            tables[key].without_rule.append("it has a NOVALIDATE foreign key and an ALTER TABLE ... ENABLE CONSTRAINT, which also "
                                            "validates: PixelVyne cannot tell which state the key ends in")
    return tables


def _change_columns(table: OracleTable, changes: list[Change], gone: set[str]) -> None:
    """Gives ``table`` the columns that ALTER TABLE statements add, then what they change. The order of an upload's
    files is not known, so what depends on it is left for a person: two different types or defaults for one column,
    and a column that is also dropped or renamed (``gone``)."""
    said: dict[tuple[str, str], str] = {}
    for change in sorted(changes, key=lambda c: c.word != "ADD"):
        column = _column(change.item, False)
        name, old = column.name, table.columns.get(column.name)
        if change.word == "ADD":
            if old is not None:
                table.without_rule.append(f"its column {name} is declared more than once")
            else:
                table.columns[name] = column
            continue
        if old is None:
            table.without_rule.append(f"ALTER TABLE ... MODIFY names {name}, which no statement declares")
            continue
        for what, value in (("type", column.oracle_type), ("default", column.default)):
            if value and said.setdefault((name, what), value) != value:
                table.without_rule.append(f"its column {name} is given two {what}s by ALTER TABLE: PixelVyne cannot tell which "
                                          "comes last")
        table.columns[name] = replace(old, oracle_type=column.oracle_type or old.oracle_type,
                                      default=old.default if column.default is None else column.default,
                                      without_rule=old.without_rule + tuple(t for t in column.without_rule if t != _NO_TYPE))
    if both := sorted(gone & {_plain(c.item.name) for c in changes}):
        table.without_rule.append(f"ALTER TABLE statements give and also drop or rename its column {', '.join(both)}")


def _constrain(table: OracleTable, constraints: list[Constraint]) -> None:
    """Gives ``table`` its keys, NOT NULL columns and CHECK rules. What has no rule is left for a person."""
    kinds = {}
    for column in table.columns.values():
        try:
            kinds[column.name] = "other" if column.problems() else check_rules.kind_of(translate_type(column.oracle_type)[0])
        except ValueError:
            kinds[column.name] = "other"
    unique, not_null = [], set()
    for constraint in sorted(constraints, key=lambda c: c.kind == "index"):       # a constraint before an index
        columns = tuple(map(_plain, constraint.columns))
        shown = f"{constraint.kind.upper().replace('_', ' ')} ({constraint.text or ', '.join(columns)})"
        if unknown := [c for c in columns if c not in table.columns]:
            table.without_rule.append(f"its constraint {shown} names {', '.join(unknown)}, which no statement declares")
            continue
        if constraint.not_validated and constraint.kind != "foreign":
            table.not_validated.append(shown)
        if constraint.kind == "primary":
            if table.primary_key not in ([], list(columns)):
                table.without_rule.append("it is given two primary keys")
            table.primary_key = list(columns)
        elif constraint.kind in ("unique", "index"):
            unique.append(columns)
        elif constraint.kind == "foreign":
            table.foreign_keys.add(_foreign_key(constraint))
        elif constraint.kind == "not_null":
            not_null.add(columns[0])
        elif (rules := check_rules.oracle_rules(constraint.text, kinds)) is None:
            table.without_rule.append(f"its CHECK ({' '.join(constraint.text.split())}) has no rule: PixelVyne cannot tell "
                                      "that PostgreSQL would allow the same rows")
        else:
            table.checks |= rules
    table.unique = set(_distinct(unique, table.primary_key))
    not_null |= check_rules.required_columns(table.checks)
    table.checks = {r for r in table.checks if r[0] != "not null"}
    for name in not_null:
        table.columns[name] = replace(table.columns[name], not_null=True)


def _distinct(unique: Iterable[tuple[str, ...]], primary_key: Iterable[str]) -> list[tuple[str, ...]]:
    """The unique keys that say something new: the same columns in another order, or the primary key's, do not."""
    seen, found = {frozenset(primary_key)}, []
    for columns in unique:
        if frozenset(columns) not in seen:
            seen.add(frozenset(columns))
            found.append(tuple(columns))
    return found


_SEQUENCE = re.compile(r"\bCREATE\s+SEQUENCE(?:\s+|(?=\"))(?:IF\s+NOT\s+EXISTS(?:\s+|(?=\")))?"
                       r"(?:\"?(\w+)\"?\s*\.\s*)?\"?(\w+)\"?([^;]*);", re.I)


def oracle_sequences(sources: Iterable[str]) -> dict[str, OracleSequence]:
    """{sequence key: the options its CREATE SEQUENCE declares}, keyed like oracle_tables. SQLGlot drops
    these options, so they are read from the statement with comments and strings blanked."""
    return {_key(schema, name): seq for (schema, name), seq in oracle_sequences_by_schema(sources).items()}


def oracle_sequences_by_schema(sources: Iterable[str]) -> dict[tuple[str, str], OracleSequence]:
    """{(schema, sequence name): its options}; an unqualified sequence is the upload schema's."""
    from app.schema.schema_map import upload_schema

    upload = upload_schema()
    found = {}
    for source in sources:
        try:
            text = mask_oracle(source)
        except ValueError:
            continue
        for match in _SEQUENCE.finditer(text):
            options = match.group(3).upper()

            def number(word: str) -> int | None:
                m = re.search(rf"\b{word}\s+(-?\d+)", options)
                return int(m.group(1)) if m else None

            cycle = True if re.search(r"(?<!NO)\bCYCLE\b", options) else (False if "NOCYCLE" in options else None)
            name = match.group(2).lower()
            found[((match.group(1) or upload).lower(), name)] = OracleSequence(
                name, number(r"START\s+WITH"), number(r"INCREMENT\s+BY"),
                number("MINVALUE"), number("MAXVALUE"), cycle)
    return found


def _canonical_type(pg_type: str) -> str:
    """One spelling for a PostgreSQL type, so the catalogue's and the type rule's agree."""
    t = " ".join(pg_type.lower().split())
    t = re.sub(r"\(\s*", "(", re.sub(r"\s*\)", ")", re.sub(r"\s*,\s*", ",", t)))
    t = re.sub(r"^character varying", "varchar", t)
    t = re.sub(r"^character(?=\(|$)", "char", t)
    t = re.sub(r"^timestamp(\(\d\))? with time zone$", r"timestamptz\1", t)
    t = re.sub(r"^timestamp(\(\d\))? without time zone$", r"timestamp\1", t)
    t = re.sub(r"^numeric\((\d+),0\)$", r"numeric(\1)", t)
    return "char(1)" if t == "char" else t


_LITERAL = re.compile(r"^(?:'(?:[^']|'')*'|-?\d+(?:\.\d+)?|NULL)$", re.I)


def _canonical_default(expression: str | None) -> str | None:
    """A literal default without PostgreSQL's casts and brackets: "'ACTIVE'::character varying" -> "'ACTIVE'"."""
    if expression is None:
        return None
    text = expression.strip()
    while True:
        stripped = re.sub(r"::[a-z ]+(?:\(\d+(?:,\s*\d+)?\))?$", "", text, flags=re.I).strip()
        if stripped.startswith("(") and stripped.endswith(")"):
            stripped = stripped[1:-1].strip()
        if stripped == text:
            return None if text.upper() == "NULL" else text
        text = stripped


# ---------------------------------------------------------------- PreparedTargetSchema

#: A unique index (i) over columns and all rows, in which NULLs differ; the last is PostgreSQL 15 and later.
_PLAIN_INDEX = ("(i.indexprs IS NULL AND i.indpred IS NULL "
                "AND coalesce(to_jsonb(i) ->> 'indnullsnotdistinct', 'false') = 'false')")
_ON_DELETE = {"a": "no_action", "r": "restrict", "c": "cascade", "n": "set_null", "d": "set_default"}


def _privileges(lacking: list[str]) -> str:
    """'salary_audit (INSERT, DELETE)' from _missing() for one object -> 'INSERT, DELETE'."""
    return lacking[0].split(" ", 1)[1].strip("()")


def _connect(url: str):
    import psycopg

    return psycopg.connect(url, connect_timeout=5)


@dataclass(frozen=True)
class _TargetKey:
    """A foreign key as the target has it: every name exactly as PostgreSQL holds it."""

    name: str
    columns: tuple[str, ...]
    place: tuple[str, str]       # the referenced table's (schema, name)
    ref_columns: tuple[str, ...]
    on_delete: str
    on_update: str
    deferrable: bool
    initially_deferred: bool
    validated: bool
    options: str                 # as OracleForeignKey.options, and whatever else its definition says

    def ref_table(self, tables: dict[tuple[str, str], str], oracle_all) -> str | None:
        """The referenced table's object id. A table where the map puts no uploaded one keeps its PostgreSQL
        schema's name. None when an id would name another table (PostgreSQL's hr.dept is not Oracle's) or
        cannot hold the name ("Dept")."""
        if self.place in tables:
            return tables[self.place]
        if self.place in oracle_all or not all(map(IDENTIFIER_PATTERN.match, self.place)):
            return None
        return f"table:{'.'.join(self.place)}"

    def definition(self, tables: dict[tuple[str, str], str], oracle_all) -> ForeignKeyDef | None:
        """None when no id can tell the table, or a column: the outcome's reason names such a key."""
        ref_table = self.ref_table(tables, oracle_all)
        if ref_table is None or not all(map(IDENTIFIER_PATTERN.match, self.ref_columns)):
            return None
        return ForeignKeyDef(name=self.name, columns=list(self.columns), ref_table=ref_table,
                             ref_columns=list(self.ref_columns), on_delete=self.on_delete, on_update=self.on_update,
                             deferrable=self.deferrable, initially_deferred=self.initially_deferred, validated=self.validated)


def _options(definition: str) -> str:
    """What a foreign key's pg_get_constraintdef says beyond its columns, its table and a plain ON DELETE."""
    text = re.sub(r'"(?:[^"]|"")*"', "x", definition)
    columns, rest = re.fullmatch(r"FOREIGN KEY \(([^()]*)\) REFERENCES [^()]*\([^()]*\)(.*)", text, re.S).groups()
    rest = re.sub(r"ON DELETE (?:CASCADE|RESTRICT|SET NULL|SET DEFAULT)(?! \()", "", rest)
    return " ".join(["PERIOD"] * ("PERIOD " in columns) + rest.split())


class PreparedTargetSchema:
    """SchemaMigrator stand-in: checks a target prepared by seed_target.py and setup_target_roles.py.

    ``connect`` opens a connection from a URL (default: psycopg.connect); tests pass their own.
    """

    name = "PreparedTargetSchema"

    def __init__(self, connect: Callable[[str], object] | None = None):
        self._connect = connect or _connect

    def migrate(
        self,
        sources: list[SourceFile],
        env: TargetEnvironment,
        *,
        expected_tables: list[str],
        expected_sequences: list[str],
    ) -> SchemaMigrationResult:
        with self._connect(env.deployer_url.get_secret_value()) as deployer, \
                self._connect(env.runner_url.get_secret_value()) as runner:
            try:
                outcomes, tables, sequences = self.compare(deployer, sources, expected_tables=expected_tables,
                                                           expected_sequences=expected_sequences)
                problems = preflight(deployer, runner, database=env.database_name,
                                     tables=sorted(tables), sequences=sorted(sequences))
                foreign = foreign_routines(deployer)
                if foreign:
                    problems.append("the target holds objects pv_deployer does not own, so the converter cannot "
                                    f"replace them: {', '.join(foreign)}: {RESET_HINT}")
            finally:
                deployer.rollback()
                runner.rollback()
        return SchemaMigrationResult(mode="prepared", migrator=self.name, database=env.database_name,
                                     objects=outcomes, problems=problems)

    def compare(self, conn, sources: list[SourceFile], *, expected_tables: list[str], expected_sequences: list[str],
                ) -> tuple[list[SchemaObjectOutcome], dict[tuple[str, str], str], dict[tuple[str, str], str]]:
        """The outcome of each table and sequence, read on ``conn`` from the target as it is there, and the
        (PostgreSQL schema, name) -> object_id of the tables and of the sequences that were looked up."""
        from app.schema.active import active_schema_map
        from app.migration.table_support import unmapped_reason
        from app.schema.schema_map import target_for

        schema_map = active_schema_map()

        def placed(object_ids: list[str]) -> tuple[dict[tuple[str, str], str], list[SchemaObjectOutcome]]:
            """{(PostgreSQL schema, name): object_id} for the ids whose Oracle schema is mapped; a MISSING
            outcome, without looking, for each one whose schema is not (decision 3: never public)."""
            found, unmapped = {}, []
            for object_id in object_ids:
                ref = parse_object_id(object_id)
                target = target_for(schema_map, ref.schema)
                if target is None:
                    unmapped.append(SchemaObjectOutcome(
                        object_id=object_id, status=SchemaObjectStatus.MISSING,
                        reason=unmapped_reason(object_id)))
                else:
                    found[(target, ref.name)] = object_id
            return found, unmapped

        # A table or sequence declared with a quoted, case-sensitive name ("Emp"): looking for it by its
        # folded name could find another table, and a missing one would stop the whole run. Neither: it is
        # missing with the reason, without looking, and blocks only what uses it (17 Dec review).
        # The same for every other table that cannot be migrated: one with an unsupported column type, or
        # whose foreign keys lead to such a table, to an unmapped schema or to a table not in the upload
        # (table_support, 28 Dec audit). Preparing the target again could not help any of them.
        from app.migration.features import quoted_case_names, quoted_name_reason
        from app.migration.table_support import tables_that_cannot_migrate
        from app.parsers.oracle_parser import parse_sources

        parsed = parse_sources({s.name: s.text for s in sources})
        unusable = {i: quoted_name_reason(i, name, own=True) for i, name in quoted_case_names(parsed).items()}
        unusable |= tables_that_cannot_migrate(parsed)
        not_checked = [SchemaObjectOutcome(object_id=i, status=SchemaObjectStatus.MISSING, reason=unusable[i])
                       for i in [*expected_tables, *expected_sequences] if i in unusable]
        tables, unmapped = placed([i for i in expected_tables if i not in unusable])
        sequences, unmapped_sequences = placed([i for i in expected_sequences if i not in unusable])
        oracle = oracle_tables_by_schema(s.text for s in sources)
        oracle_seqs = oracle_sequences_by_schema(s.text for s in sources)
        table_outcomes = [self._table(conn, place, object_id, oracle, tables)
                          for place, object_id in tables.items()] + unmapped
        table_outcomes += [o for o in not_checked if o.object_id in expected_tables]
        sequence_outcomes = [self._sequence(conn, place, object_id,
                                            oracle_seqs.get((parse_object_id(object_id).schema, place[1])))
                             for place, object_id in sequences.items()] + unmapped_sequences
        sequence_outcomes += [o for o in not_checked if o.object_id in expected_sequences]
        return (sorted(table_outcomes, key=lambda o: o.object_id)
                + sorted(sequence_outcomes, key=lambda o: o.object_id)), tables, sequences

    # --- one table ------------------------------------------------------------------------

    @staticmethod
    def _oid(conn, place: tuple[str, str], kinds: tuple[str, ...]) -> int | None:
        row = conn.execute(
            "SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s AND c.relkind = ANY(%s)",
            (place[0], place[1], list(kinds))).fetchone()
        return row[0] if row else None

    def _table(self, conn, place: tuple[str, str], object_id: str,
               oracle_all: dict[tuple[str, str], OracleTable],
               tables: dict[tuple[str, str], str]) -> SchemaObjectOutcome:
        target_schema, name = place
        oracle = oracle_all.get((parse_object_id(object_id).schema, name))
        oid = self._oid(conn, place, ("r", "p"))
        if oid is None:
            return SchemaObjectOutcome(object_id=object_id, status=SchemaObjectStatus.MISSING,
                                       reason=f"not in schema {target_schema}: {RESET_HINT}")
        columns = conn.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull, "
            "       pg_get_expr(d.adbin, d.adrelid) "
            "  FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
            " WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum", (oid,)).fetchall()
        declared = oracle.columns if oracle else {}
        found = [c[0] for c in columns]
        reasons = []
        primary = self._key_columns(conn, oid, "p")
        unique = [list(u) for u in _distinct(map(tuple, self._key_columns(conn, oid, "u") + self._unique_indexes(conn, oid)),
                                             primary[0] if primary else [])]
        foreign_keys = self._foreign_keys(conn, oid)
        if not declared:
            reasons.append("no CREATE TABLE for it in the sources")
        else:
            extra = [c for c in found if c not in declared]
            absent = [c for c in declared if c not in found]
            if extra:
                reasons.append(f"column(s) not in the Oracle DDL: {', '.join(extra)}")
            if absent:
                reasons.append(f"column(s) of the Oracle DDL missing: {', '.join(absent)}")
            reasons += oracle.problems()              # normally set aside before (table_support): never a pass
            checks, unread = self._checks(conn, oid, oracle)
            reasons += unread
            required = check_rules.required_columns(checks)
            reasons += self._column_differences([(c, t, n and c not in required, d) for c, t, n, d in columns], oracle)
            reasons += self._check_differences(checks, oracle)
            reasons += [f"{name} generates its values (identity) in PostgreSQL, but not in the Oracle DDL" for (name,) in
                        conn.execute("SELECT attname FROM pg_attribute WHERE attrelid = %s AND attnum > 0 "
                                     "AND attidentity <> '' ORDER BY attnum", (oid,)).fetchall()]
            reasons += [f"its constraint {key} is DEFERRABLE, but not in the Oracle DDL" for (key,) in conn.execute(
                "SELECT conname FROM pg_constraint WHERE conrelid = %s AND contype IN ('p', 'u') AND condeferrable "
                "ORDER BY conname", (oid,)).fetchall()]
            reasons += self._key_differences(object_id, oracle, oracle_all, primary, unique, foreign_keys, tables)
        for role, privileges in ((DEPLOYER_ROLE, DEPLOYER_TABLE_PRIVILEGES), (RUNNER_ROLE, RUNNER_TABLE_PRIVILEGES)):
            lacking = _missing(conn, role, "table", {name: oid}, privileges)
            if lacking:
                reasons.append(f"{role} lacks {_privileges(lacking)} on it: {ROLES_HINT}")

        definition = None
        if declared and all(c in declared for c in found):   # a TableDef needs every column's Oracle type
            definition = TableDef(
                object_id=object_id, target_schema=target_schema, target_name=name,
                columns=[ColumnDef(name=c, oracle_type=declared[c].oracle_type, pg_type=t, nullable=nullable,
                                   default=default) for c, t, nullable, default in columns],
                primary_key=primary[0] if primary else [],
                unique=unique,
                foreign_keys=[d for k in foreign_keys if (d := k.definition(tables, oracle_all))],
            )
        if reasons:
            return SchemaObjectOutcome(object_id=object_id, status=SchemaObjectStatus.MISMATCH,
                                       reason="; ".join(reasons), definition=definition)
        return SchemaObjectOutcome(
            object_id=object_id, status=SchemaObjectStatus.PRESENT, definition=definition,
            reason=(f"present in {target_schema}.{name} as the Oracle DDL defines it (the {len(found)} columns with "
                    "their types, NOT NULL and defaults, the primary, unique and foreign keys, the CHECK rules) with the rights "
                    "the target setup grants; prepared before the run, not migrated by it"))

    @staticmethod
    def _column_differences(columns, oracle: OracleTable) -> list[str]:
        reasons = []
        for name, pg_type, nullable, default in columns:
            column = oracle.columns.get(name)
            if column is None:
                continue
            if not column.problems():
                expected = translate_type(column.oracle_type)[0]
                if _canonical_type(expected) != _canonical_type(pg_type):
                    reasons.append(f"{name} is {pg_type}, but {column.oracle_type} converts to {expected}")
            required = column.not_null or name in oracle.primary_key
            if required and nullable:
                reasons.append(f"{name} allows NULL, but the Oracle DDL declares it NOT NULL")
            elif not required and not nullable:
                reasons.append(f"{name} is NOT NULL, but the Oracle DDL allows NULL")
            if column.default is not None and not _LITERAL.match(column.default.strip()):
                reasons.append(f"{name}: the default {column.default} is not a literal, so the prepared-target "
                               "check cannot compare it (M3 creates such defaults)")
            elif _canonical_default(column.default) != _canonical_default(default):
                reasons.append(f"{name} has default {default or 'none'}, but the Oracle DDL has "
                               f"{column.default or 'none'}")
        return reasons

    @staticmethod
    def _key_differences(object_id: str, oracle: OracleTable, oracle_all: dict[tuple[str, str], OracleTable],
                         primary: list[list[str]], unique: list[list[str]], foreign_keys: list[_TargetKey],
                         tables: dict[tuple[str, str], str]) -> list[str]:
        reasons = []
        if (primary[0] if primary else []) != oracle.primary_key:
            reasons.append(f"primary key is ({', '.join(primary[0]) if primary else 'none'}), but the Oracle DDL "
                           f"has ({', '.join(oracle.primary_key) or 'none'})")
        if set(map(frozenset, unique)) != set(map(frozenset, oracle.unique)):
            reasons.append(f"unique keys {sorted(map(list, (tuple(u) for u in unique)))} differ from the Oracle "
                           f"DDL's {sorted(map(list, oracle.unique))}")
        schema = parse_object_id(object_id).schema
        places = {i: place for place, i in tables.items()}
        expected = set()
        for fk in oracle.foreign_keys:
            if why := fk.unclear(schema):
                reasons.append(f"foreign key ({', '.join(fk.columns)}) {why}")
                continue
            ref = f"table:{(fk.ref_schema or schema)}.{fk.ref_table}"
            if ref not in places:
                reasons.append(f"foreign key ({', '.join(fk.columns)}) references {fk.ref_schema or schema}."
                               f"{fk.ref_table}, which is not a table of the upload in the schema map")
                continue
            # REFERENCES t without columns means t's primary key.
            referenced = oracle_all.get((fk.ref_schema or schema, fk.ref_table))
            ref_columns = fk.ref_columns or tuple(referenced.primary_key if referenced else ())
            expected.add((fk.columns, places[ref], ref_columns, fk.on_delete, fk.options))
        # Compared by where they lead in PostgreSQL, never by id: a PostgreSQL schema can be called like an
        # Oracle one (hr, next to hr_target), and "Dept" is not dept there either.
        actual = {(k.columns, k.place, k.ref_columns, k.on_delete, k.options) for k in foreign_keys}

        ids = {k.place: k.ref_table(tables, oracle_all) for k in foreign_keys}

        def shown(key) -> str:
            columns, place, ref_columns, on_delete, options = key
            table = (tables.get(place) or ids.get(place)
                     or f"PostgreSQL's {'.'.join(place)}, where the schema map puts no uploaded table,")
            return (f"foreign key ({', '.join(columns)}) -> {table} ({', '.join(ref_columns)}) on delete {on_delete}"
                    + f" {options}".rstrip())

        reasons += [f"{shown(key)} is not in the Oracle DDL" for key in sorted(actual - expected)]
        reasons += [f"{shown(key)} of the Oracle DDL is missing (it leads to {'.'.join(key[1])} in PostgreSQL)"
                    for key in sorted(expected - actual)]
        return reasons

    @staticmethod
    def _checks(conn, oid: int, oracle: OracleTable) -> tuple[set[check_rules.Rule], list[str]]:
        """(what the target's CHECKs demand, a reason for each constraint or unique index that cannot be compared)."""
        kinds = {c.name: "other" if c.problems() else check_rules.kind_of(translate_type(c.oracle_type)[0])
                 for c in oracle.columns.values()}
        rules, unread = set(), []
        for kind, name, definition in conn.execute(
                "SELECT contype::text, conname, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = %s AND contype IN ('c', 'x') ORDER BY conname", (oid,)).fetchall():
            found = check_rules.postgres_rules(definition, kinds) if kind == "c" else None
            if found is None:
                unread.append(f"its constraint {name}, {definition}, cannot be compared with the Oracle DDL")
            else:
                rules |= found
        unread += [f"its unique index {name} covers an expression, only some rows, or NULLs in another way than Oracle's"
                   for (name,) in conn.execute(
                       "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                       f"WHERE i.indrelid = %s AND i.indisunique AND NOT (i.indisvalid AND {_PLAIN_INDEX}) "
                       "ORDER BY c.relname", (oid,)).fetchall()]
        return rules, unread

    @staticmethod
    def _check_differences(checks: set[check_rules.Rule], oracle: OracleTable) -> list[str]:
        found = {r for r in checks if r[0] != "not null"}
        return ([f"CHECK ({text}) is not in the Oracle DDL" for text in sorted(map(check_rules.shown, found - oracle.checks))]
                + [f"CHECK ({text}) of the Oracle DDL is missing" for text in sorted(map(check_rules.shown, oracle.checks - found))])

    @staticmethod
    def _unique_indexes(conn, oid: int) -> list[list[str]]:
        """The columns of each plain unique index, a constraint's own one included."""
        rows = conn.execute(
            "SELECT array_agg(a.attname ORDER BY k.ord) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord) "
            "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum "
            f"WHERE i.indrelid = %s AND i.indisunique AND i.indisvalid AND k.ord <= i.indnkeyatts AND {_PLAIN_INDEX} "
            "GROUP BY c.relname ORDER BY c.relname", (oid,)).fetchall()
        return [list(r[0]) for r in rows]

    @staticmethod
    def _key_columns(conn, oid: int, contype: str) -> list[list[str]]:
        rows = conn.execute(
            "SELECT array_agg(a.attname ORDER BY k.ord) FROM pg_constraint c "
            "CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) "
            "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum "
            "WHERE c.conrelid = %s AND c.contype = %s GROUP BY c.oid ORDER BY c.conname", (oid, contype)).fetchall()
        return [list(r[0]) for r in rows]

    @staticmethod
    def _foreign_keys(conn, oid: int) -> list[_TargetKey]:
        rows = conn.execute(
            "SELECT c.conname, rn.nspname, r.relname, c.confdeltype, "
            "       (SELECT array_agg(a.attname ORDER BY k.ord) FROM unnest(c.conkey) WITH ORDINALITY k(n, ord) "
            "          JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.n), "
            "       (SELECT array_agg(a.attname ORDER BY k.ord) FROM unnest(c.confkey) WITH ORDINALITY k(n, ord) "
            "          JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.n), "
            "       c.confupdtype, c.condeferrable, c.condeferred, c.convalidated, pg_get_constraintdef(c.oid), "
            "       EXISTS (SELECT FROM pg_trigger t WHERE t.tgconstraint = c.oid AND t.tgenabled NOT IN ('O', 'A')) "
            "  FROM pg_constraint c JOIN pg_class r ON r.oid = c.confrelid "
            "  JOIN pg_namespace rn ON rn.oid = r.relnamespace "
            " WHERE c.conrelid = %s AND c.contype = 'f' ORDER BY c.conname", (oid,)).fetchall()
        return [_TargetKey(name, tuple(columns), (ref_schema, ref_name), tuple(ref_columns), _ON_DELETE[on_delete],
                           _ON_DELETE[on_update], deferrable, deferred, validated,
                           " ".join(filter(None, [_options(definition), "with its checks switched off" * switched_off])))
                for (name, ref_schema, ref_name, on_delete, columns, ref_columns, on_update, deferrable, deferred, validated,
                     definition, switched_off) in rows]

    # --- one sequence ---------------------------------------------------------------------

    def _sequence(self, conn, place: tuple[str, str], object_id: str,
                  oracle: OracleSequence | None) -> SchemaObjectOutcome:
        target_schema, name = place
        oid = self._oid(conn, place, ("S",))
        if oid is None:
            return SchemaObjectOutcome(object_id=object_id, status=SchemaObjectStatus.MISSING,
                                       reason=f"not in schema {target_schema}: {RESET_HINT}")
        start, increment, minimum, maximum, cycle = conn.execute(
            "SELECT seqstart, seqincrement, seqmin, seqmax, seqcycle FROM pg_sequence WHERE seqrelid = %s",
            (oid,)).fetchone()
        definition = SequenceDef(object_id=object_id, target_schema=target_schema, target_name=name,
                                 start_with=start, increment_by=increment, min_value=minimum, max_value=maximum,
                                 cycle=cycle)
        reasons = []
        if oracle is None:
            reasons.append("no CREATE SEQUENCE for it in the sources")
        else:
            increment_by = oracle.increment_by if oracle.increment_by is not None else 1
            # Oracle's defaults for an ascending sequence: MINVALUE 1, START WITH MINVALUE, NOCYCLE.
            min_value = oracle.min_value if oracle.min_value is not None else (1 if increment_by > 0 else None)
            start_with = oracle.start_with if oracle.start_with is not None else min_value
            expected = {"START WITH": start_with, "INCREMENT BY": increment_by, "MINVALUE": min_value,
                        "CYCLE": bool(oracle.cycle)}
            if oracle.max_value is not None:
                expected["MAXVALUE"] = oracle.max_value
            actual = {"START WITH": start, "INCREMENT BY": increment, "MINVALUE": minimum, "CYCLE": cycle,
                      "MAXVALUE": maximum}
            for option, value in expected.items():
                if value is not None and actual[option] != value:
                    reasons.append(f"{option} is {actual[option]}, but the Oracle DDL gives {value}")
        lacking = _missing(conn, RUNNER_ROLE, "sequence", {name: oid}, RUNNER_SEQUENCE_PRIVILEGES)
        if lacking:
            reasons.append(f"{RUNNER_ROLE} lacks {_privileges(lacking)} on it: {ROLES_HINT}")
        if reasons:
            return SchemaObjectOutcome(object_id=object_id, status=SchemaObjectStatus.MISMATCH, definition=definition,
                                       reason="; ".join(reasons))
        return SchemaObjectOutcome(
            object_id=object_id, status=SchemaObjectStatus.PRESENT, definition=definition,
            reason=(f"present in {target_schema}.{name} with the options of the Oracle DDL and the rights "
                    "the target setup grants; prepared before the run, not migrated by it"))
