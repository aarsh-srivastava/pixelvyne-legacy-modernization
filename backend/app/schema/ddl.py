"""M3a, part 1: the target schema planned from the uploaded Oracle DDL (approved 11 Dec, D1-D11).

``plan_schema`` reads the CREATE TABLE and CREATE SEQUENCE statements in the sources (with the same
reader PreparedTargetSchema checks a hand-prepared target against: prepared_target.oracle_tables and
oracle_sequences) and returns, for the expected object_ids:

* the contract's TableDef / SequenceDef for every object it can create;
* the PostgreSQL statements, in a safe order: sequences, then tables with their columns, NOT NULL,
  defaults, primary and unique keys, then foreign keys (added NOT VALID, then validated);
* a reason for every object it refuses, and notes for what it creates with a known difference.

Nothing is executed here. Creating the plan in a target (which role, the empty-target check D7, one
transaction) is part 2. The decisions applied:

* Types: plsql_translator.translate_type, the rule the prepared-target check already compares with.
  An Oracle type with no rule refuses the table; nothing is dropped silently.
* D3: VARCHAR2(n) and CHAR(n) count bytes in Oracle unless declared CHAR; PostgreSQL counts characters,
  so it accepts some longer multi-byte values. The type maps to varchar(n) / char(n) and every such
  column is listed in the notes. NVARCHAR2 / NCHAR count characters on both sides.
* D4: NUMBER without precision stays numeric.
* D6: a name PostgreSQL reserves, or that is not a plain lower-case identifier, refuses the object
  (as R14 does for columns in code), instead of quoting it everywhere.
* D8 (NOVALIDATE): a foreign key of a table whose DDL says NOVALIDATE is created NOT VALID and left
  so (Oracle kept rows that break it); the note says so. The rows themselves are reported at the copy
  (M3b). Other foreign keys are added NOT VALID and then validated.
* Layout (schema map, part C2): every object goes to the PostgreSQL schema its Oracle schema maps to
  (the run's map in force, app.schema.active, or ``schema_map``); ``target_schema`` puts the upload
  schema's objects in a dedicated schema instead (M3a part 2 creates into an empty one). An object of
  an unmapped schema is refused, never planned in public; a foreign key to another Oracle schema is
  created when that table is planned too, and refused (with its table) when it is not.
* Defaults: literals as written; SYSDATE / SYSTIMESTAMP / CURRENT_DATE with the converter's own
  rules; any other expression refuses the table with the reason.
* CHECK constraints are not created by this part: a table that has one is still planned, and the
  note says the CHECK is missing, so the target is more permissive until part 2 adds them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from app.contracts import ColumnDef, ForeignKeyDef, SequenceDef, TableDef, parse_object_id
from app.migration.features import mask_oracle
from app.migration.plsql_translator import translate_type
from app.migration.prepared_target import OracleTable, oracle_sequences_by_schema, oracle_tables_by_schema
from app.migration.sql_translator import POSTGRES_RESERVED

#: A name written unquoted on both sides.
_PLAIN = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_LITERAL = re.compile(r"^(?:'(?:[^']|'')*'|-?\d+(?:\.\d+)?|NULL)$", re.I)
#: Defaults with a rule: the converter's own SYSDATE translation keeps Oracle DATE's second precision.
_DEFAULTS = {
    "SYSDATE": "CAST(DATE_TRUNC('second', STATEMENT_TIMESTAMP()) AS TIMESTAMP(0))",
    "SYSTIMESTAMP": "STATEMENT_TIMESTAMP()",
    "CURRENT_DATE": "CAST(DATE_TRUNC('second', STATEMENT_TIMESTAMP()) AS TIMESTAMP(0))",
    "CURRENT_TIMESTAMP": "STATEMENT_TIMESTAMP()",
}
_BYTE_LENGTH = re.compile(r"^(VARCHAR2|VARCHAR|CHAR|CHARACTER)\s*\(\s*\d+\s*(BYTE)?\s*\)$", re.I)
_CREATE_TABLE = re.compile(r"\bCREATE\s+TABLE(?:\s+|(?=\"))(?:IF\s+NOT\s+EXISTS(?:\s+|(?=\")))?"
                           r"(?:\"?(\w+)\"?\s*\.\s*)?\"?(\w+)\"?(.*?);", re.I | re.S)
_FK_ON_DELETE = {"no_action": "", "cascade": " ON DELETE CASCADE", "set_null": " ON DELETE SET NULL"}
#: Oracle's constraint states, which the DDL reader cannot parse: blanked before reading (their effect is
#: recorded from the statement text: NOVALIDATE is noted, DISABLE refuses the table).
_CONSTRAINT_STATE = re.compile(r"\b(?:ENABLE|DISABLE|VALIDATE|NOVALIDATE|RELY|NORELY)\b", re.I)


def _without_constraint_states(source: str) -> str:
    """The source with the constraint-state words blanked (same length; comments and strings untouched)."""
    try:
        masked = mask_oracle(source)
    except ValueError:
        return source
    out = list(source)
    for match in _CONSTRAINT_STATE.finditer(masked):
        out[match.start():match.end()] = " " * (match.end() - match.start())
    return "".join(out)


@dataclass
class SchemaPlan:
    """What part 2 will create: definitions, statements, and why anything was refused or differs."""

    tables: list[TableDef] = field(default_factory=list)
    sequences: list[SequenceDef] = field(default_factory=list)
    statements: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)        # object_id -> why it is not created
    notes: dict[str, list[str]] = field(default_factory=dict)    # object_id -> known differences
    #: The PostgreSQL schemas the planned objects go to (part 2 checks each exists and is empty).
    target_schemas: list[str] = field(default_factory=list)
    #: Foreign keys as (table, referenced table) object_ids, also across schemas: the dependency graph.
    references: list[tuple[str, str]] = field(default_factory=list)

    def note(self, object_id: str, text: str) -> None:
        self.notes.setdefault(object_id, []).append(text)


class UnsafeTargetSchema(ValueError):
    """The target schema name cannot be written into the plan's statements safely."""


#: Schemas PostgreSQL keeps for itself: never a migration target.
_SYSTEM_SCHEMAS = frozenset({"information_schema"})


def check_target_schema(name: object) -> str:
    """The target schema name, if it is safe to write unquoted into SQL; otherwise UnsafeTargetSchema.

    The plan's statements are executed later (part 2), so the name must be a plain lower-case
    identifier (the same rule as every other name in the plan, D6), not reserved, and not a system
    schema (pg_*, information_schema). Nothing is quoted or escaped: an unsafe name is refused.
    """
    if not isinstance(name, str) or not _PLAIN.fullmatch(name):
        raise UnsafeTargetSchema(f"target schema {name!r}: not a plain lower-case identifier "
                                 "(letters, digits and _, starting with a letter or _, at most 63 characters)")
    if name in POSTGRES_RESERVED:
        raise UnsafeTargetSchema(f"target schema {name!r}: the name is reserved in PostgreSQL")
    if name.startswith("pg_") or name in _SYSTEM_SCHEMAS:
        raise UnsafeTargetSchema(f"target schema {name!r}: a PostgreSQL system schema, not a migration target")
    return name


def _name_problem(kind: str, name: str) -> str | None:
    if not _PLAIN.fullmatch(name):
        return f"{kind} {name}: not a plain lower-case name, so it would need quoting everywhere (D6)"
    if name in POSTGRES_RESERVED:
        return f"{kind} {name}: the name is reserved in PostgreSQL, so it would need quoting everywhere (D6)"
    return None


def _default(expression: str | None) -> tuple[str | None, str | None]:
    """(PostgreSQL default, refusal reason)."""
    if expression is None:
        return None, None
    text = expression.strip()
    if _LITERAL.match(text):
        return (None if text.upper() == "NULL" else text), None
    rule = _DEFAULTS.get(text.upper())
    if rule:
        return rule, None
    return None, f"the default {text} has no rule yet"


def _table_texts(sources: Iterable[str]) -> dict[tuple[str, str], str]:
    """{(schema, table name): its CREATE TABLE statement}, comments and strings blanked; an unqualified
    table is the upload schema's."""
    from app.schema.schema_map import upload_schema

    upload = upload_schema()
    found: dict[tuple[str, str], str] = {}
    for source in sources:
        try:
            text = mask_oracle(source)
        except ValueError:
            continue
        for match in _CREATE_TABLE.finditer(text):
            found[((match.group(1) or upload).lower(), match.group(2).lower())] = match.group(3)
    return found


def _plan_table(plan: SchemaPlan, object_id: str, oracle_all: dict[tuple[str, str], OracleTable], text: str,
                tables: dict[tuple[str, str], str], targets: dict[str, str]) -> None:
    ref = parse_object_id(object_id)
    name, schema, target_schema = ref.name, ref.schema, targets[ref.schema]
    oracle = oracle_all.get((schema, name))
    if oracle is None or not oracle.columns:
        plan.refused[object_id] = "no CREATE TABLE for it in the sources"
        return
    if re.search(r"\bDISABLE\b", text, re.I):
        plan.refused[object_id] = ("Oracle declares a constraint DISABLE (not enforced at all): it has no rule yet, "
                                   "because PostgreSQL would enforce it")
        return
    problems = [p for p in [_name_problem("table", name)] if p]
    problems += [p for c in oracle.columns for p in [_name_problem("column", c)] if p]
    columns, lines = [], []
    for column in oracle.columns.values():
        try:
            pg_type = translate_type(column.oracle_type)[0]
        except ValueError:
            problems.append(f"column {column.name}: Oracle type {column.oracle_type} has no type rule")
            continue
        default, why = _default(column.default)
        if why:
            problems.append(f"column {column.name}: {why}")
        required = column.not_null or column.name in oracle.primary_key
        columns.append(ColumnDef(name=column.name, oracle_type=column.oracle_type, pg_type=pg_type,
                                 nullable=not required, default=default))
        lines.append(f"{column.name} {pg_type}" + (f" DEFAULT {default}" if default else "")
                     + (" NOT NULL" if required else ""))
        if _BYTE_LENGTH.match(" ".join(column.oracle_type.split())) and "CHAR)" not in column.oracle_type.upper():
            plan.note(object_id, f"{column.name} {column.oracle_type}: Oracle counts bytes, PostgreSQL counts "
                                 f"characters, so {pg_type} accepts some longer multi-byte values (D3)")
    foreign_keys = []
    for fk in sorted(oracle.foreign_keys, key=lambda f: (f.columns, f.ref_table)):
        if why := fk.unclear(schema):
            problems.append(f"foreign key ({', '.join(fk.columns)}) {why}")
            continue
        ref_schema = fk.ref_schema or schema
        ref_object = tables.get((ref_schema, fk.ref_table))
        if ref_schema not in targets:
            problems.append(f"foreign key ({', '.join(fk.columns)}) references {ref_schema}.{fk.ref_table}, in "
                            f"Oracle schema {ref_schema}, which is not in the project's schema map")
            continue
        if ref_object is None:
            problems.append(f"foreign key ({', '.join(fk.columns)}) references "
                            f"{fk.ref_table if ref_schema == schema else f'{ref_schema}.{fk.ref_table}'}, "
                            "which is not among the tables to create")
            continue
        if fk.on_delete not in _FK_ON_DELETE:
            problems.append(f"foreign key ({', '.join(fk.columns)}): ON DELETE {fk.on_delete} has no rule")
            continue
        # REFERENCES t without columns means t's primary key, as in Oracle
        ref_columns = list(fk.ref_columns) or list(getattr(oracle_all.get((ref_schema, fk.ref_table)), "primary_key", []))
        if not ref_columns:
            problems.append(f"foreign key ({', '.join(fk.columns)}) references {fk.ref_table}, which has no "
                            "primary key to refer to")
            continue
        foreign_keys.append(ForeignKeyDef(name=f"{name}_{'_'.join(fk.columns)}_fkey"[:63], columns=list(fk.columns),
                                          ref_table=ref_object, ref_columns=ref_columns, on_delete=fk.on_delete))
    if problems:
        plan.refused[object_id] = "; ".join(problems)
        return
    keys = []
    if oracle.primary_key:
        keys.append(f"PRIMARY KEY ({', '.join(oracle.primary_key)})")
    keys += [f"UNIQUE ({', '.join(u)})" for u in sorted(oracle.unique)]
    plan.tables.append(TableDef(object_id=object_id, target_schema=target_schema, target_name=name, columns=columns,
                                primary_key=list(oracle.primary_key), unique=[list(u) for u in sorted(oracle.unique)],
                                foreign_keys=foreign_keys))
    body = ",\n  ".join(lines + keys)
    plan.statements.append(f"CREATE TABLE {target_schema}.{name} (\n  {body}\n)")
    if re.search(r"\bCHECK\b", text, re.I):
        plan.note(object_id, "its CHECK constraint(s) are not created yet (M3a part 2), so the target accepts "
                             "rows Oracle would refuse")
    if re.search(r"\bNOVALIDATE\b", text, re.I) and foreign_keys:
        plan.note(object_id, "Oracle declares NOVALIDATE: its foreign keys are created NOT VALID and stay so, "
                             "because Oracle kept rows that may break them; the rows are reported at the copy (D8)")


def _targets(schema_map: dict[str, str] | None, target_schema: str | None) -> dict[str, str]:
    """Oracle schema -> PostgreSQL schema for this plan, every name checked (UnsafeTargetSchema)."""
    from app.schema.active import active_schema_map
    from app.schema.schema_map import upload_schema

    targets = dict(schema_map if schema_map is not None else active_schema_map())
    if target_schema is not None:
        targets[upload_schema()] = target_schema
    for target in targets.values():
        check_target_schema(target)
    shared = sorted({t for t in targets.values() if list(targets.values()).count(t) > 1})
    if shared:
        raise UnsafeTargetSchema(f"target schema {shared[0]!r}: two Oracle schemas would share it, so their "
                                 "objects could collide by name")
    return targets


def plan_schema(sources: Iterable[str], *, expected_tables: list[str], expected_sequences: list[str],
                target_schema: str | None = None, schema_map: dict[str, str] | None = None) -> SchemaPlan:
    """The plan for exactly the expected objects: each is planned or refused, never left out.

    Each object goes to the schema its Oracle schema maps to (``schema_map``, default: the map in force);
    ``target_schema`` puts the upload schema's objects in that schema instead. Raises UnsafeTargetSchema
    before anything is planned if a target name is unsafe or two Oracle schemas would share one.
    """
    targets = _targets(schema_map, target_schema)
    sources = list(sources)
    plan = SchemaPlan()
    oracle = oracle_tables_by_schema(_without_constraint_states(s) for s in sources)
    oracle_seqs = oracle_sequences_by_schema(sources)
    texts = _table_texts(sources)

    from app.migration.features import quoted_case_declarations, quoted_name_reason

    quoted = quoted_case_declarations(sources)

    def unmapped(object_id: str) -> bool:
        if object_id in quoted:          # "Emp" is not emp: never planned under its folded name (17 Dec)
            plan.refused[object_id] = quoted_name_reason(object_id, quoted[object_id], own=True)
            return True
        schema = parse_object_id(object_id).schema
        if schema in targets:
            return False
        plan.refused[object_id] = (f"Oracle schema {schema} is not in the project's schema map, so it has no "
                                   "PostgreSQL schema (never public by default)")
        return True

    by_key = {(parse_object_id(t).schema, parse_object_id(t).name): t for t in expected_tables}

    for object_id in expected_sequences:
        if unmapped(object_id):
            continue
        ref = parse_object_id(object_id)
        name, target = ref.name, targets[ref.schema]
        found = oracle_seqs.get((ref.schema, name))
        problem = _name_problem("sequence", name)
        if found is None:
            plan.refused[object_id] = "no CREATE SEQUENCE for it in the sources"
            continue
        if problem:
            plan.refused[object_id] = problem
            continue
        definition = SequenceDef(object_id=object_id, target_schema=target, target_name=name,
                                 start_with=found.start_with if found.start_with is not None else 1,
                                 increment_by=found.increment_by if found.increment_by is not None else 1,
                                 min_value=found.min_value, max_value=found.max_value, cycle=bool(found.cycle))
        plan.sequences.append(definition)
        options = [f"START WITH {definition.start_with}", f"INCREMENT BY {definition.increment_by}"]
        if definition.min_value is not None:
            options.append(f"MINVALUE {definition.min_value}")
        if definition.max_value is not None:
            options.append(f"MAXVALUE {definition.max_value}")
        options.append("CYCLE" if definition.cycle else "NO CYCLE")
        plan.statements.append(f"CREATE SEQUENCE {target}.{name} {' '.join(options)}")

    # Tables in the order given; their foreign keys are added after every table exists.
    for key, object_id in by_key.items():
        if not unmapped(object_id):
            _plan_table(plan, object_id, oracle, texts.get(key, ""), by_key, targets)
    # A table whose foreign key points at a refused table cannot keep that key: refuse it too, until
    # nothing changes (a chain of references, across schemas too).
    changed = True
    while changed:
        changed = False
        planned = {t.object_id for t in plan.tables}
        for table in list(plan.tables):
            missing = [fk for fk in table.foreign_keys if fk.ref_table not in planned]
            if missing:
                plan.tables.remove(table)
                plan.statements = [s for s in plan.statements
                                   if not s.startswith(f"CREATE TABLE {table.target_schema}.{table.target_name} (")]
                plan.refused[table.object_id] = "references a table that is not created: " + ", ".join(
                    fk.ref_table for fk in missing)
                plan.notes.pop(table.object_id, None)
                changed = True
    where = {t.object_id: (t.target_schema, t.target_name) for t in plan.tables}
    for table in plan.tables:
        stays_unvalidated = any("NOVALIDATE" in n for n in plan.notes.get(table.object_id, []))
        for fk in table.foreign_keys:
            ref_schema, ref_name = where[fk.ref_table]
            plan.references.append((table.object_id, fk.ref_table))
            plan.statements.append(
                f"ALTER TABLE {table.target_schema}.{table.target_name} ADD CONSTRAINT {fk.name} FOREIGN KEY "
                f"({', '.join(fk.columns)}) REFERENCES {ref_schema}.{ref_name} ({', '.join(fk.ref_columns)})"
                f"{_FK_ON_DELETE[fk.on_delete]} NOT VALID")
            if not stays_unvalidated:
                plan.statements.append(
                    f"ALTER TABLE {table.target_schema}.{table.target_name} VALIDATE CONSTRAINT {fk.name}")
    plan.target_schemas = sorted({t.target_schema for t in plan.tables} | {s.target_schema for s in plan.sequences})
    return plan
