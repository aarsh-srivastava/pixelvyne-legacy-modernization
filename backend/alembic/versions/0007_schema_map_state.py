"""projects.schema_map: repair what 0006 wrote, a state for every map, no default

0006 gave every project the map {upload schema: "public"}, taken from ORACLE_USER at migration time.
Nothing showed that it was right. 0007 decides each project once, from the database alone, taking the
first rule that applies, and records why (audit_events, action "schema_map_repair"):

1. A recorded decision (a map change or confirmation, 0007's own record, or a creation record that holds
   the map and its state) is restored, if the current map is the recorded one or 0006's own default (a
   downgrade below 0006 made the column again). Any other current map is a change whose record was lost:
   it is kept, unverified, whatever its version, because versions start at 1 again with the column.
2. Changed (version above 1) with no record: map kept, unverified.
3. 0007 ran here before, and the project has no record: map kept, unverified (case 4).
4. 0006 ran in this same transaction: affected.
5. The database may have been restored in one transaction: map kept, unverified (case 4).
6. The row still carries the xmin of the transaction that applied 0006: affected.
7. Created after the first evidence of code that knows 0006: map kept, unverified (case 3).
8. Anything else: map kept, unverified (case 4).

An affected project gets {schema: "public"}, unverified, if the runs it made without a snapshot show
exactly one schema (case 1), else NULL, "missing" (case 2). It is also missing if a removed column shows
that 0006 may have been taken back here before: a run without a snapshot may then be one that lost it.
Nothing recovered is ever established: an engineer must confirm it.

Missing and unverified both block runs and fix checks (app/schema/map_state.py). Runs, snapshots,
results, fix checks and audit events are never rewritten.

Downgrade refuses while any project is missing or unverified, naming them: older code would use those
maps as if they were right. There is no override. It does not bring back 0006's column default.

This module imports no application code and reads no environment, so it always does the same thing on
the same database. It cannot run offline (--sql), because it needs the data.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-29
"""
import json
import re
from typing import Any, Sequence, Union

from alembic import op
from alembic.util import CommandError
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: Union[str, None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ACTOR = "migration 0007"
ACTION = "schema_map_repair"
ESTABLISHED, UNVERIFIED, MISSING = "established", "unverified", "missing"
NOT_OFFLINE = ("Refused: revision 0007 decides from the data in the database, so it cannot be written as an offline "
               "(--sql) script. No SQL was written.")
#: Tables 0006 never writes: a row there with alembic_version's xmin means one transaction wrote them all.
OTHER_TABLES = ("migration_runs", "fix_verifications", "audit_events", "users", "user_sessions", "source_files", "jobs")


# ------------------------------------------------------------------ the map rules (a copy: no app import)

_ORACLE_NAME = re.compile(r"[a-z_][a-z0-9_$#]*")
_PG_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_RESERVED = frozenset("""
    all analyse analyze and any array as asc asymmetric authorization binary both case cast check collate collation
    column concurrently constraint create cross current_catalog current_date current_role current_schema current_time
    current_timestamp current_user default deferrable desc distinct do else end except false fetch for foreign freeze
    from full grant group having ilike in initially inner intersect into is isnull join lateral leading left like limit
    localtime localtimestamp natural not notnull null offset on only or order outer overlaps placing primary references
    returning right select session_user similar some symmetric system_user table tablesample then to trailing true
    union unique user using variadic verbose when where window with
""".split())


def _is_text_map(raw: Any) -> bool:
    return isinstance(raw, dict) and all(isinstance(value, str) for value in raw.values())


def _canonical(raw: Any) -> dict[str, str] | None:
    """The map in the form the API stores, or None if the API could not have accepted it. The upload schema
    is not known here, but some schema must map to public, because the upload schema always does."""
    if not isinstance(raw, dict) or not 0 < len(raw) <= 50:
        return None
    result: dict[str, str] = {}
    for key, target in raw.items():
        name = key.strip()
        if len(name) >= 2 and name[0] == name[-1] == '"':
            name = name[1:-1]
            if name != name.upper():              # "Legacy" is another schema than LEGACY
                return None
        name = name.lower()
        if not _ORACLE_NAME.fullmatch(name) or name in result:
            return None
        if (not isinstance(target, str) or not _PG_NAME.fullmatch(target) or target in _RESERVED
                or target.startswith("pg_") or target == "information_schema"):
            return None
        result[name] = target
    if len(set(result.values())) != len(result) or "public" not in result.values():
        return None
    return dict(sorted(result.items()))


def _same(a: Any, b: Any) -> bool:
    """Equal contents: key order, and spelling that normalises to one name, do not matter."""
    left, right = _canonical(a), _canonical(b)
    return a == b if left is None or right is None else left == right


# ------------------------------------------------------------------ schema recovery

# The object id grammar of contracts/object_ids.py.
_IDENT = r"[a-z_][a-z0-9_$#]*"
_SIGNATURE = r"\([a-z0-9_$#.%,]*\)"
_PLAIN_KINDS = "table|view|sequence|trigger|package"
_OBJECT_ID = re.compile(rf"(?:{_PLAIN_KINDS}):{_IDENT}\.{_IDENT}"
                        rf"|(?:function|procedure):{_IDENT}(?:\.{_IDENT}){{1,2}}(?:{_SIGNATURE})?"
                        rf"|unresolved:{_IDENT}(?:\.{_IDENT}){{1,2}}")
_MENTION = re.compile(rf"(?<![\w$#])(?P<kind>{_PLAIN_KINDS}|function|procedure|unresolved):(?P<first>{_IDENT})\.{_IDENT}")
_ID_FIELDS = frozenset({"object_id", "discovered", "blocked_by", "blocks", "depends_on", "dependents",
                        "can_proceed", "cannot_proceed", "needs_human"})


def _schemas_in(value: Any, resolved: set[str], unresolved: set[str], doubts: list[str], field: str = "") -> None:
    """Every string is searched, dictionary keys and free text included. An unresolved id's first part may
    be a schema or a package, so it is kept apart. A text in an id field that is not an id is a doubt."""
    if isinstance(value, dict):
        for key, inner in value.items():
            _schemas_in(key, resolved, unresolved, doubts)
            _schemas_in(inner, resolved, unresolved, doubts, key)
    elif isinstance(value, list):
        for inner in value:
            _schemas_in(inner, resolved, unresolved, doubts, field)
    elif isinstance(value, str):
        for found in _MENTION.finditer(value):
            (unresolved if found["kind"] == "unresolved" else resolved).add(found["first"])
        if field in _ID_FIELDS and not _OBJECT_ID.fullmatch(value):
            doubts.append(value[:80])


def _recover(conn: Any, project_id: Any) -> tuple[dict[str, str] | None, str, dict[str, Any]]:
    """(the map the project's runs without a snapshot show, or None; the reason; the evidence)."""
    runs = conn.execute(sa.text("SELECT id, result FROM migration_runs WHERE project_id = :p AND schema_map IS NULL "
                                "ORDER BY created_at, id"), {"p": project_id})
    resolved: set[str] = set()
    unresolved: set[str] = set()
    doubts: list[str] = []
    seen = qualifying = fixes = 0
    for run_id, result in runs:
        seen += 1
        if not result:
            continue                              # queued, failed or cancelled: no objects, no evidence
        qualifying += 1
        checks = conn.scalars(sa.text("SELECT object_id FROM fix_verifications WHERE run_id = :r"), {"r": run_id}).all()
        fixes += len(checks)
        _schemas_in({"result": result, "object_id": list(checks)}, resolved, unresolved, doubts)
    evidence = {"runs_without_snapshot": seen, "qualifying_runs": qualifying, "qualifying_fix_checks": fixes,
                "schemas_found": sorted(resolved), "unresolved_first_parts": sorted(unresolved),
                "doubtful_entries": doubts[:20], "doubtful_entries_total": len(doubts)}
    if not qualifying:
        return None, "No run without a snapshot has a result, so nothing shows its Oracle schema.", evidence
    if doubts:
        return None, "Its runs hold an entry that should be an object id and is not, so its schema is in doubt.", evidence
    if not resolved:
        return None, "Its runs name no object, so nothing shows its Oracle schema.", evidence
    if len(resolved) > 1:
        return None, "Its runs hold objects of several schemas.", evidence
    if unresolved - resolved:
        return None, "An unresolved reference in its runs could name another schema.", evidence
    found = _canonical({next(iter(resolved)): "public"})
    return found, "Every object of its runs without a snapshot is in one schema. An engineer must confirm it.", evidence


# ------------------------------------------------------------------ recorded decisions

def _recorded(event: Any) -> tuple[dict[str, str] | None, str, int] | None:
    """(map, state, version) that a project's latest decision event holds, or None if it cannot be trusted:
    it must have exactly the shape and the actor that the code writing this kind of event gives it."""
    detail = event.detail if isinstance(event.detail, dict) else {}
    version, state = detail.get("version"), detail.get("state")
    if event.target_type != "project" or type(version) is not int or not 0 < version < 2**31 - 1:
        return None
    # An email, as the API writes it. Not compared with users: the address can change, and a deleted user
    # leaves no id. "local-developer" is the API with logins off.
    email = event.actor == event.actor.lower() and re.fullmatch(r"[^@\s]+@[^@\s]+", event.actor) is not None
    signed_in = email and event.user_id is not None
    person = email or (event.user_id is None and event.actor == "local-developer")
    texts = {key for key, value in detail.items() if isinstance(value, str) and value.strip()}
    before = detail.get("before")
    was_a_map = bool(before) and _is_text_map(before)
    if event.action == ACTION:
        stored = detail.get("new_map")
        trusted = (event.user_id is None and event.actor == ACTOR and {"origin", "reason"} <= texts
                   and {"case", "previous_map"} <= set(detail) and isinstance(detail.get("evidence"), dict))
    elif event.action == "project_created":
        stored = detail.get("schema_map")
        trusted = person and version == 1 and isinstance(detail.get("name"), str) and "source" in texts and state != UNVERIFIED
    else:
        stored = detail.get("after")
        if "state" in detail:
            trusted = (person and version > 1 and state == ESTABLISHED
                       and (was_a_map if detail.get("previous_state") in (ESTABLISHED, UNVERIFIED) else
                            before is None and detail.get("previous_state") == MISSING)
                       and ("reason" in texts or event.action == "schema_map_changed"))
        else:             # code at 0006 recorded an engineer's change with no state
            state = ESTABLISHED
            trusted = event.action == "schema_map_changed" and signed_in and version > 1 and was_a_map
    if not trusted:
        return None
    if state == MISSING and stored is None:
        return None, MISSING, version
    return (stored, state, version) if state in (ESTABLISHED, UNVERIFIED) and _canonical(stored) is not None else None


def _latest_events(conn: Any) -> dict[str, Any]:
    """Each project's latest decision event. A creation event without a state is none: code before 0007
    wrote it. Equal times: the higher version."""
    return {e.target_id: e for e in conn.execute(sa.text(
        "SELECT DISTINCT ON (target_id) id, at, user_id, actor, action, target_type, target_id, detail FROM audit_events "
        "WHERE action IN (:repair, 'schema_map_confirmed', 'schema_map_changed') "
        "OR (action = 'project_created' AND coalesce(detail, '{}'::jsonb) ? 'state') "
        "ORDER BY target_id, at DESC, CASE WHEN jsonb_typeof(detail->'version') = 'number' "
        "THEN (detail->>'version')::numeric END DESC NULLS LAST, id"), {"repair": ACTION})}


def _column_default(conn: Any) -> Any:
    """The map 0006 put in every row when it made the column: the column's default. None once 0007 dropped it."""
    text = conn.scalar(sa.text("SELECT pg_get_expr(adbin, adrelid) FROM pg_attrdef d JOIN pg_attribute a "
                               "ON a.attrelid = d.adrelid AND a.attnum = d.adnum "
                               "WHERE d.adrelid = 'projects'::regclass AND a.attname = 'schema_map'"))
    literal = re.fullmatch(r"'(.*)'::jsonb", text or "", re.DOTALL)
    try:
        return json.loads(literal[1].replace("''", "'")) if literal else None
    except ValueError:
        return None


def _explained(p: Any, record: tuple[dict[str, str] | None, str, int], column_default: Any) -> bool:
    """The current map is the recorded one, or the default of a column that 0006 made again."""
    return _same(p.schema_map, record[0]) or (p.schema_map_version == 1 and p.schema_map == column_default)


def unrecorded_maps(conn: Any) -> str | None:
    """The projects that keep the database from going below 0006, or None (alembic/env.py asks). That deletes the maps, and 0006
    would later make the column again with its default: a change with no trusted record would be gone, and an
    older record would come back. A default that nobody changed may go."""
    events, column_default = _latest_events(conn), _column_default(conn)
    lost = []
    for p in conn.execute(sa.text("SELECT id, name, schema_map, schema_map_version FROM projects "
                                  "WHERE schema_map IS NOT NULL ORDER BY name, id")):
        event = events.get(str(p.id))
        record = _recorded(event) if event is not None else None
        untouched = p.schema_map_version == 1 and _is_text_map(p.schema_map) and list(p.schema_map.values()) == ["public"]
        if not (_explained(p, record, column_default) if record else untouched):
            lost.append(f"{p.name} ({p.id})")
    if not lost:
        return None
    more = f"; and {len(lost) - 20} more" if len(lost) > 20 else ""
    return f"the schema map of {len(lost)} project(s) whose current map has no trusted record: {'; '.join(lost[:20])}{more}"


# ------------------------------------------------------------------ upgrade

def _database_evidence(conn: Any) -> dict[str, Any]:
    one_version = conn.scalar(sa.text("SELECT count(*) FROM alembic_version")) == 1
    same_transaction = one_version and conn.scalar(sa.text(
        "SELECT xmin = xid(pg_current_xact_id()) FROM alembic_version"))
    sharing = others = 0
    if one_version:
        for table in OTHER_TABLES:
            row = conn.execute(sa.text(f"SELECT count(*) FILTER (WHERE xmin = (SELECT xmin FROM alembic_version)), "
                                       f"count(*) FROM {table}")).one()
            sharing, others = sharing + row[0], others + row[1]
    after_0006 = conn.scalar(sa.text(
        "SELECT least((SELECT min(created_at) FROM migration_runs WHERE schema_map IS NOT NULL), "
        "(SELECT min(at) FROM audit_events WHERE action IN ('schema_map_changed', 'schema_map_confirmed')))"))
    removed = conn.scalar(sa.text(
        "SELECT count(*) FROM pg_attribute WHERE attrelid IN ('projects'::regclass, 'migration_runs'::regclass) "
        "AND attnum > 0 AND attisdropped"))
    return {"same_transaction": bool(same_transaction),
            "rerun": conn.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM audit_events WHERE action = :a)"), {"a": ACTION}),
            # with no row elsewhere to compare, a restore cannot be ruled out
            "restore_suspected": not same_transaction and (sharing > 0 or others == 0),
            "column_default": _column_default(conn), "rows_sharing_version_xmin": sharing, "rows_compared": others,
            "first_after_0006": after_0006, "removed_columns": removed}


def _decide(conn: Any, p: Any, event: Any, db: dict[str, Any]) -> dict[str, Any]:
    """case, origin, map, state, version and reason for one project (the rules above, in order)."""
    evidence = {**db, "xmin_match": bool(p.xmin_match), "created_at": p.created_at, "recorded_event": None}

    def decided(case: Any, origin: str, reason: str, new_map: Any, state: str, version: int) -> dict[str, Any]:
        return {"case": case, "origin": origin, "reason": reason, "map": new_map,
                "state": MISSING if new_map is None else state, "version": version, "evidence": evidence}

    def kept(case: Any, origin: str, reason: str) -> dict[str, Any]:
        # What is not an object of text to text is no map: missing, and the audit entry keeps it.
        # Cases 1 to 4 get a new version, so a change based on a version read before 0007 is refused.
        return decided(case, origin, reason, p.schema_map if _is_text_map(p.schema_map) else None, UNVERIFIED,
                       p.schema_map_version + (case in (3, 4)))

    if event is not None:
        evidence["recorded_event"] = {"id": str(event.id), "action": event.action, "at": event.at}
        record = _recorded(event)
        if record is None:
            return kept("preserved", "unusable_record", "Its last recorded decision does not hold a usable map, so the "
                        "current map is kept and an engineer must confirm it.")
        if not _explained(p, record, db["column_default"]):
            return kept("preserved", "changed_after_its_record", "The map is not the one last recorded, and nothing "
                        "recorded explains it, so it is kept and an engineer must confirm it.")
        return decided("restored", "recorded_decision", "Restored from its last recorded decision.", *record)
    if p.schema_map_version > 1:
        return kept("preserved", "changed_without_record", "The map was changed and the change was not recorded, so it is "
                    "kept and an engineer must confirm it.")
    if db["rerun"]:
        return kept(4, "created_while_0007_was_not_applied", "The project has no record in a database 0007 repaired "
                    "before, so it was created while 0007 was not applied.")
    if not db["same_transaction"] and db["restore_suspected"]:
        return kept(4, "restore_suspected", "The database may have been restored in one transaction, so the rows 0006 "
                    "wrote cannot be told apart.")
    if db["same_transaction"] or p.xmin_match:
        found, reason, evidence["schema"] = _recover(conn, p.id)
        evidence["candidate_map"] = found
        if found and db["removed_columns"]:
            found, reason = None, ("Columns were removed from this database before, so 0006 may have been taken back and "
                                   "a run without a snapshot may have lost it. The recovered map is only a candidate.")
        return decided(1 if found else 2, "same_transaction" if db["same_transaction"] else "xmin", reason, found,
                       UNVERIFIED, p.schema_map_version + 1)
    if db["first_after_0006"] is not None and p.created_at > db["first_after_0006"]:
        return kept(3, "created_after_0006", "The project was created after 0006, and nobody confirmed its map.")
    return kept(4, "unclear", "Nothing shows whether 0006 wrote this map.")


def upgrade() -> None:
    if op.get_context().as_sql:
        raise CommandError(NOT_OFFLINE)
    conn = op.get_bind()
    # Nothing may change between reading the evidence and storing the decision.
    conn.execute(sa.text("LOCK TABLE projects, migration_runs IN ACCESS EXCLUSIVE MODE"))
    conn.execute(sa.text("LOCK TABLE fix_verifications, audit_events IN SHARE ROW EXCLUSIVE MODE"))
    database = _database_evidence(conn)
    events = _latest_events(conn)
    projects = conn.execute(sa.text(
        "SELECT id, created_at, schema_map, schema_map_version, "
        "coalesce(xmin = (SELECT max(xmin::text)::xid FROM alembic_version HAVING count(*) = 1), false) AS xmin_match "
        "FROM projects ORDER BY created_at, id")).all()
    decisions = [(p, _decide(conn, p, events.get(str(p.id)), database)) for p in projects]

    op.alter_column("projects", "schema_map", existing_type=postgresql.JSONB(), nullable=True, server_default=None)
    op.add_column("projects", sa.Column("schema_map_state", sa.String(20), nullable=True))
    op.add_column("migration_runs", sa.Column("schema_map_established", sa.Boolean(), nullable=True))
    for p, d in decisions:
        missing = d["map"] is None
        conn.execute(sa.text("UPDATE projects SET schema_map = CAST(:m AS jsonb), schema_map_state = :s, "
                             "schema_map_version = :v WHERE id = :id"),
                     {"m": None if missing else json.dumps(d["map"]), "s": None if missing else d["state"],
                      "v": d["version"], "id": p.id})
        conn.execute(sa.text(
            "INSERT INTO audit_events (id, at, actor, action, target_type, target_id, detail) VALUES "
            "(gen_random_uuid(), clock_timestamp(), :actor, :action, 'project', :target, CAST(:detail AS jsonb))"),
            {"actor": ACTOR, "action": ACTION, "target": str(p.id), "detail": json.dumps({
                "case": d["case"], "origin": d["origin"], "reason": d["reason"], "previous_map": p.schema_map,
                "new_map": d["map"], "state": d["state"], "version": d["version"], "evidence": d["evidence"],
            }, default=str)})
    op.create_check_constraint("ck_projects_schema_map_state", "projects",
                               "schema_map_state IN ('established', 'unverified')")
    op.create_check_constraint("ck_projects_schema_map_state_set", "projects",
                               "(schema_map IS NULL) = (schema_map_state IS NULL)")


def downgrade() -> None:
    if op.get_context().as_sql:
        raise CommandError(NOT_OFFLINE)
    conn = op.get_bind()
    refuse_while_blocked(conn)
    op.drop_constraint("ck_projects_schema_map_state_set", "projects", type_="check")
    op.drop_constraint("ck_projects_schema_map_state", "projects", type_="check")
    op.drop_column("migration_runs", "schema_map_established")
    op.drop_column("projects", "schema_map_state")
    op.alter_column("projects", "schema_map", existing_type=postgresql.JSONB(), nullable=False)


def refuse_while_blocked(conn: Any) -> None:
    """The one condition for going below 0007, also by a stamp (alembic/env.py)."""
    conn.execute(sa.text("LOCK TABLE projects IN ACCESS EXCLUSIVE MODE"))
    blocked = conn.execute(sa.text(
        "SELECT name, id, CASE WHEN schema_map IS NULL THEN 'missing' ELSE 'unverified' END FROM projects "
        "WHERE schema_map IS NULL OR schema_map_state IS DISTINCT FROM 'established' ORDER BY name, id")).all()
    if blocked:
        shown = "; ".join(f"{name} ({project_id}): {state}" for name, project_id, state in blocked[:20])
        more = f"; and {len(blocked) - 20} more" if len(blocked) > 20 else ""
        raise CommandError(
            f"Downgrade refused: {len(blocked)} project(s) have a missing or unverified schema map, which code before "
            f"0007 would read as a default: {shown}{more}. An engineer must set or confirm each map first. Nothing was "
            "changed.")
