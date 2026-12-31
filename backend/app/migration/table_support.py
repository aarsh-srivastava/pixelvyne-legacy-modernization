"""Which uploaded tables PixelVyne cannot migrate or check, and why (28 Dec foreign-key audit, FK-2, FK-3).

One answer, read by the target check (prepared_target), the run (pipeline), the readiness report and the
test harness (stages), so they can never disagree. A table is in it when:

* it is declared with a quoted, case-sensitive name (features.quoted_case_names);
* a column has an Oracle type, a clause (identity, computed) or a quoted name with no rule;
* a constraint has a state with no rule (DISABLE, NOVALIDATE, DEFERRABLE), or a CHECK or a unique index one that is
  not read (check_rules, table_constraints), or an ALTER TABLE changes its constraints in a way that is not read;
* a foreign key names its table without a schema, in a table of another schema than the upload's: it may mean
  either schema's (table_reach.possible_targets), so both are named and neither is assumed;
* a foreign key names a quoted, case-sensitive table or schema ("Hr".dept), which is not hr.dept, or a quoted
  name that no object id can hold ("MY DEPT"), which is no other table's;
* a foreign key leads, directly or through other tables, to a table like those, to one in an Oracle schema
  the schema map in force leaves out, to a view, or to one the upload does not define. A key to a name like
  Oracle's own (user_errors, dbms_audit) that no file defines is such a key: it is never skipped.

Such a table needs a person and blocks what uses it, but never stops the run. A table that is not in it is
expected in the target exactly as its DDL says, and one missing or different there still stops the run.
A table of an unmapped schema is not listed for that alone: its own outcome says it (prepared_target). One
whose key does not tell its table is, so that its reason says both.

The map is read from app.schema.active and nothing here falls back to another one or judges whether it was
confirmed: a run whose map is not established must be refused before it gets here.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable

from app.contracts.object_ids import parse_object_id
from app.migration.features import quoted_case_names, quoted_case_referrers, quoted_name_reason
from app.parsers.unsupported_names import has_stand_in


def _is_table(obj) -> bool:
    return getattr(obj.type, "value", obj.type) == "table"


def _shown(reference: str) -> str:
    return reference.split(":", 1)[1]


def unmapped_reason(object_id: str) -> str:
    """Why a table or sequence of an Oracle schema outside the schema map is never looked for."""
    return (f"Oracle schema {parse_object_id(object_id).schema} is not in the project's schema map, so it has no "
            "PostgreSQL schema to be checked in")


def outside_schema_map(object_ids: Iterable[str]) -> frozenset[str]:
    """The ids whose Oracle schema the schema map in force leaves out (unresolved references are never one)."""
    from app.schema.active import active_schema_map

    schema_map = active_schema_map()
    refs = {i: parse_object_id(i) for i in object_ids}
    return frozenset(i for i, ref in refs.items() if ref.kind != "unresolved" and ref.schema not in schema_map)


def unsupported_types(objects: Iterable) -> dict[str, str]:
    """{table id: why} for each table that holds something no rule covers (OracleTable.problems): a column's type,
    an identity or another clause, a quoted name, a constraint that is DISABLE, a CHECK that is not read. The plan
    refuses it and the target check cannot compare it."""
    from app.migration.prepared_target import oracle_tables_by_schema

    found = {}
    for obj in objects:
        if not _is_table(obj):
            continue
        problems = [p for table in oracle_tables_by_schema([obj.source_code]).values() for p in table.problems()]
        if problems:
            found[obj.object_id] = "; ".join(problems) + ", so PixelVyne cannot create or check this table"
    return found


def unresolved_reference_kinds(objects: Iterable, graph) -> dict[tuple[str, str], str]:
    """{(object id, unresolved reference): "missing" | "external" | "system"}, as the graph classifies it,
    except that a foreign key never references Oracle's own objects: a key to a name like theirs is missing
    (or external, in a schema the upload does not use)."""
    from app.migration.table_reach import key_targets

    objects = list(objects)
    schemas = {parse_object_id(o.object_id).schema for o in objects}
    keys = key_targets(o for o in objects if _is_table(o))
    kinds = {}
    for found in graph.unresolved:
        for object_id in found.referenced_by:
            kind = found.kind
            if kind == "system" and found.reference in keys.get(object_id, ()):
                kind = "missing" if _shown(found.reference).split(".")[0] in schemas else "external"
            kinds[object_id, found.reference] = kind
    return kinds


def unclear_keys(tables: Iterable) -> dict[str, dict[str, tuple[str, ...]]]:
    """{table id: {why it needs a person: the unresolved references it stands for}} for each foreign key whose
    name does not tell PixelVyne which table it means: both possible ones, or the quoted one."""
    from app.contracts.object_ids import make_unresolved_id
    from app.migration.table_reach import foreign_keys, key_target, nameable, possible_targets, quoted_target
    from app.parsers.oracle_parser import _normalized, split_reference

    def unresolved(names: Iterable[str]) -> tuple[str, ...]:
        found = []
        for name in names:
            try:
                found.append(make_unresolved_id(_normalized(split_reference(name)), default_schema=own))
            except ValueError:
                continue
        return tuple(i for i in found if not has_stand_in(i))      # a name no id can hold: the reason still says it

    tables = list(tables)
    quoted = quoted_case_names(tables)
    found: dict[str, dict[str, tuple[str, ...]]] = {}
    for table in tables:
        own = parse_object_id(table.object_id).schema
        for key in foreign_keys(table):
            target = key_target(table, key)
            if names := possible_targets(table, key):
                why = (f"its foreign key references {key.target} without a schema, which may mean {names[0]} or "
                       f"{names[1]}: PixelVyne has not verified which one Oracle takes, so it assumes neither")
            elif quoted_target(key) and target not in quoted and not (target or "").startswith("view:"):
                # only a table itself declared "Dept" can be the one meant; the target found may be another key's
                if all(map(nameable, split_reference(key.target))):
                    why = (f"it references {key.target}, a quoted, case-sensitive name: Oracle keeps it apart from "
                           f"{key.target.replace(chr(34), '').lower()}, and PixelVyne cannot match it to an object in the upload")
                else:
                    why = (f"it references {key.target}, a quoted name that PixelVyne's object names cannot hold, so it "
                           "cannot match it to an object in the upload")
                names = (key.target,)
            else:
                continue
            found.setdefault(table.object_id, {})[why] = unresolved(names)
    return found


def tables_that_cannot_migrate(objects: Iterable) -> dict[str, str]:
    """{table id: why}; see the module docstring. Every bad reference a table makes itself is named; one
    that only reaches a bad table through another says which. One walk: linear in the upload."""
    from app.migration.table_reach import key_targets
    from app.parsers.dependency_analyzer import classify_reference

    objects = list(objects)
    tables = {o.object_id: o for o in objects if _is_table(o)}
    quoted = quoted_case_names(objects)
    to_quoted = quoted_case_referrers(objects, quoted)
    types = unsupported_types(tables.values())
    references = {i: sorted(set(t.depends_on) - {i}) for i, t in tables.items()}
    keys = frozenset().union(*key_targets(tables.values()).values())
    unclear = unclear_keys(tables.values())
    unmapped = outside_schema_map({r for refs in references.values() for r in refs} | set(tables))

    def problem(reference: str) -> str | None:
        """What is wrong with a referenced object itself."""
        if has_stand_in(reference):                              # "My Table": to_quoted has it, with its real name
            return None
        if reference.startswith("unresolved:"):
            if reference not in keys and classify_reference(reference, ()) == "system":
                return None
            if (declared := quoted.get(f"table:{_shown(reference)}")) is not None:
                return (f"but the upload declares it with {declared}, a quoted, case-sensitive name: to Oracle that is "
                        "another table")
            return "which PixelVyne cannot match to an object in the upload"
        if reference in unmapped:
            return (f"in Oracle schema {parse_object_id(reference).schema}, which is not in the project's schema "
                    "map, so nothing says where it goes in PostgreSQL")
        if reference.startswith("view:") and reference in keys:
            return "which is a view: a PostgreSQL foreign key can only reference a table"
        if reference in types:
            return f"which PixelVyne does not support ({types[reference].rsplit(', so ', 1)[0]})"
        return None

    users: dict[str, list[str]] = {}
    for object_id, refs in references.items():
        for ref in refs:
            users.setdefault(ref, []).append(object_id)
    bad = {ref: why for ref in users if (why := problem(ref))}
    stopped = {i for i in tables if i in quoted or i in types or i in to_quoted or i in unclear}
    queue = deque([*bad, *stopped])
    while queue:
        for user in users.get(queue.popleft(), ()):
            if user not in stopped:
                stopped.add(user)
                queue.append(user)

    found = {}
    for object_id in stopped:
        if object_id in unmapped and object_id not in quoted:
            if object_id in unclear:                             # its schema, and which tables its keys may mean
                found[object_id] = "; ".join([unmapped_reason(object_id), *unclear[object_id]])
            continue                                             # else its own schema is the reason already given
        reasons = []
        if object_id in quoted:
            reasons.append(quoted_name_reason(object_id, quoted[object_id], own=True))
        if object_id in types:
            reasons.append(types[object_id])
        if object_id in to_quoted:
            root = to_quoted[object_id]
            reasons.append(quoted_name_reason(root, quoted[root], own=False, how="references",
                                              named_by=quoted.named_by.get(root, "")))
        reasons += unclear.get(object_id, ())
        said = {ref for refs in unclear.get(object_id, {}).values() for ref in refs}
        reasons += [f"it references {_shown(ref)}, {bad[ref]}" for ref in references[object_id]
                    if ref in bad and ref not in said]
        if not reasons:
            through = [_shown(ref) for ref in references[object_id] if ref in stopped]
            reasons.append(f"it references {', '.join(through)}, which cannot be migrated: see the reason given there")
        found[object_id] = "; ".join(reasons)
    return found
