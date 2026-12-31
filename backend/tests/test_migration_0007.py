"""Migration 0007 and the downgrade guard, on throwaway databases (design v3, section 9: M1-M15, G1-G4).

Each test's name starts with its id in the design. "Nothing changed" is the SHA-256 of a full pg_dump.
"""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import random
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

from alembic.util import CommandError  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.contracts.object_ids import is_object_id  # noqa: E402
from app.schema.schema_map import SchemaMapError, validate_schema_map  # noqa: E402
from tests.migration_0007_db import BACKEND, Db, db, make_db  # noqa: E402,F401 - fixtures

REVISION = BACKEND / "alembic" / "versions" / "0007_schema_map_state.py"
LEGACY = {"legacy": "public"}
HR = {"legacy": "public", "hr": "hr_data"}
ESTABLISHED, UNVERIFIED = "established", "unverified"
MISSING = (None, None)


def _module():
    spec = importlib.util.spec_from_file_location("revision_0007", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def app_on(db: Db):
    """The API and the worker's code on this database; tasks are not sent."""
    from app.database.session import get_db
    from app.main import app
    from app.orchestration import fix_runs, job_tracking, migration_runs, tasks

    engine = create_engine(db.sqlalchemy_url)
    session = sessionmaker(bind=engine, expire_on_commit=False)

    def test_db():
        with session() as s:
            yield s

    with pytest.MonkeyPatch.context() as patch:
        for module in (fix_runs, job_tracking, migration_runs):
            patch.setattr(module, "SessionLocal", session)
        patch.setattr(tasks.migrate, "apply_async", lambda args, task_id: None)
        patch.setattr(tasks.verify_fix, "apply_async", lambda args, task_id: None)
        patch.setitem(app.dependency_overrides, get_db, test_db)
        try:
            yield TestClient(app)
        finally:
            engine.dispose()


def _put(api, project: str, new_map: dict) -> None:
    url = f"/api/v1/projects/{project}/schema-map"
    got = api.put(url, json={"schema_map": new_map, "version": api.get(url).json()["version"]})
    assert got.status_code == 200, got.text


def _confirm(api, project: str) -> None:
    url = f"/api/v1/projects/{project}/schema-map"
    got = api.post(url + "/confirm", json={"version": api.get(url).json()["version"], "reason": "checked"})
    assert got.status_code == 200, got.text


def _refused(db: Db, verb: str, revision: str, *texts: str) -> None:
    """The command is refused with these texts, and the database is byte for byte the same."""
    before, at = db.sha(), db.revision()
    with pytest.raises(CommandError) as caught:
        db.alembic(verb, revision)
    for text in ("Nothing was changed.", *texts):
        assert text in str(caught.value)
    assert (db.sha(), db.revision()) == (before, at)


# ------------------------------------------------------------------ classification

def test_M1_one_upgrade_from_0005_recovers_one_schema_unverified_and_nothing_else(db):
    db.old("upgrade", "0005")
    cases = {}
    for name, objects, more in [
            ("one schema", ["table:hr.emp", "function:hr.pay.net(number)", "unresolved:hr.gone"], {}),
            ("two schemas", ["table:hr.emp", "view:fin.v"], {}),
            ("schema in free text", ["table:hr.emp"], {"problems": ["blocked by table:fin.ledger"]}),
            ("unresolved elsewhere", ["table:hr.emp", "unresolved:fin.ledger"], {}),
            ("doubtful id", ["table:hr.emp"], {"blocked_by": ["hr.emp"]}),
            ("failed run", None, {})]:
        cases[name] = db.project(name)
        db.run(cases[name], objects, **more)
    cases["no runs"] = db.project("no runs")
    in_fix = cases["schema in a fix check"] = db.project("schema in a fix check")
    db.fix(db.run(in_fix, ["table:hr.emp"]), "function:fin.f")
    db.sql("UPDATE projects SET status = 'changed' WHERE id = %s", cases["one schema"])    # as an upload does
    before = db.frozen()

    db.alembic("upgrade", "head")

    assert db.state(cases["one schema"]) == ({"hr": "public"}, UNVERIFIED, 2)
    for name, project in cases.items():
        record = db.repair(project)
        assert record["origin"] == "same_transaction" and record["previous_map"] == LEGACY, name
        assert record["case"] == (1 if name == "one schema" else 2), name
        if name != "one schema":
            assert db.state(project) == (*MISSING, 2) and record["state"] == "missing", name
    assert db.repair(cases["one schema"])["evidence"]["schema"]["schemas_found"] == ["hr"]
    assert db.repair(cases["doubtful id"])["evidence"]["schema"]["doubtful_entries"] == ["hr.emp"]
    assert db.sql("SELECT count(*), count(DISTINCT target_id) FROM audit_events WHERE action = 'schema_map_repair' "
                  "AND actor = 'migration 0007'") == [(len(cases), len(cases))]
    assert db.sql("SELECT count(*) FROM projects WHERE schema_map_state = 'established'") == [(0,)]
    after = db.frozen()
    assert {k: after[k] for k in before} == before
    assert db.sql("SELECT DISTINCT schema_map_established FROM migration_runs") == [(None,)]


def test_M1_a_project_with_only_snapshot_runs_has_no_evidence(db):
    """A snapshot cannot exist at 0005, so this one is recognised by xmin, with 0006 applied before."""
    db.old("upgrade", "0005")
    project = db.project("p")
    db.old("upgrade", "0006")
    db.run(project, ["table:hr.emp"], schema_map=LEGACY)
    db.alembic("upgrade", "head")
    assert db.state(project) == (*MISSING, 2)
    record = db.repair(project)
    assert (record["case"], record["origin"]) == (2, "xmin")
    assert record["evidence"]["schema"]["runs_without_snapshot"] == 0


def test_M2_0006_applied_on_its_own_before(db):
    db.old("upgrade", "0005")
    untouched, changed, put = (db.project(n) for n in ("untouched", "changed", "put"))
    db.run(untouched, ["table:hr.emp"])
    db.run(changed, ["table:hr.emp"])
    db.old("upgrade", "0006")
    db.sql("UPDATE projects SET status = 'x' WHERE id = %s", changed)
    by_main = db.project("by main")
    db.run(changed, ["table:hr.emp"], schema_map=LEGACY)               # only code that knows 0006 does this
    after_snapshot = db.project("after a snapshot", LEGACY)
    db.old_put(put, HR, user=db.user())
    db.alembic("upgrade", "head")

    got = {p: (db.repair(p)["case"], db.repair(p)["origin"]) for p in (untouched, changed, by_main, after_snapshot, put)}
    assert got == {untouched: (1, "xmin"), changed: (4, "unclear"), by_main: (4, "unclear"),
                   after_snapshot: (3, "created_after_0006"), put: ("restored", "recorded_decision")}
    assert db.state(untouched) == ({"hr": "public"}, UNVERIFIED, 2)
    for project in (changed, by_main, after_snapshot):
        assert db.state(project) == (LEGACY, UNVERIFIED, 2)
    assert db.state(put) == (HR, ESTABLISHED, 2)


@pytest.mark.parametrize("name, detail, more", [
    ("no user", {}, {"user": None}),
    ("no actor", {}, {"actor": " "}),
    ("other target type", {}, {"target_type": "run"}),
    ("no before", {"before": None}, {}),
    ("version 1", {"version": 1}, {}),
    ("version true", {"version": True}, {}),
    ("version 2.5", {"version": 2.5}, {}),
    ("huge version", {"version": 10 ** 12}, {}),
    ("no after", {"after": None}, {}),
    ("empty after", {"after": {}}, {}),
    ("reserved target", {"after": {"legacy": "public", "hr": "select"}}, {}),
    ("shared target", {"after": {"legacy": "public", "hr": "public"}}, {}),
    ("a number as target", {"after": {"legacy": 1}}, {}),
    ("unknown state", {"state": "fine"}, {}),
])
def test_M2_an_event_that_is_not_exactly_what_a_change_writes_establishes_nothing(db, name, detail, more):
    db.old("upgrade", "0006")
    project = db.project("p", LEGACY)
    db.old_put(project, HR, user=db.user(), event=False)
    db.event(project, {"before": LEGACY, "after": HR, "version": 2, **detail}, **{"user": db.user(), **more})
    db.alembic("upgrade", "head")
    assert db.state(project) == (HR, UNVERIFIED, 2)
    assert db.repair(project)["origin"] == "unusable_record"


def test_M2_a_change_whose_event_is_missing_is_kept_unverified(db):
    db.old("upgrade", "0006")
    project = db.project("p", LEGACY)
    db.old_put(project, HR, user=db.user(), event=False)
    db.alembic("upgrade", "head")
    assert db.state(project) == (HR, UNVERIFIED, 2)
    assert db.repair(project)["origin"] == "changed_without_record"


def test_M3_creation_time_alone_establishes_nothing(db):
    db.old("upgrade", "0005")
    earlier, matched = db.project("earlier"), db.project("matched")
    for project in (earlier, matched):
        db.run(project, ["table:hr.emp"])
    db.old("upgrade", "0006")
    db.sql("UPDATE projects SET status = 'x' WHERE id = %s", earlier)
    db.alembic("upgrade", "head")
    assert db.repair(matched)["origin"] == "xmin"
    assert db.repair(earlier)["origin"] == "unclear" and db.state(earlier) == (LEGACY, UNVERIFIED, 2)


def _two_projects_at_0006(db: Db) -> list[str]:
    db.old("upgrade", "0005")
    projects = [db.project("a"), db.project("b")]
    for project in projects:
        db.run(project, ["table:hr.emp"])
    db.old("upgrade", "0006")
    return projects


@pytest.mark.parametrize("how, origin", [("single transaction", "restore_suspected"), ("psql -1", "restore_suspected")])
def test_M4_a_restore_in_one_transaction_is_not_taken_for_0006(db, make_db, how, origin):
    projects = _two_projects_at_0006(db)
    restored = make_db(db, how)
    restored.alembic("upgrade", "head")
    for project in projects:
        assert (restored.repair(project)["case"], restored.repair(project)["origin"]) == (4, origin)
        assert restored.state(project) == (LEGACY, UNVERIFIED, 2)


def test_M5_a_plain_restore_leaves_no_match(db, make_db):
    projects = _two_projects_at_0006(db)
    restored = make_db(db, "plain")
    restored.alembic("upgrade", "head")
    for project in projects:
        assert (restored.repair(project)["case"], restored.repair(project)["origin"]) == (4, "unclear")
        assert restored.state(project) == (LEGACY, UNVERIFIED, 2)


def test_M6_with_no_other_rows_a_restore_cannot_be_ruled_out(db):
    db.old("upgrade", "0005")
    project = db.project("only")
    db.old("upgrade", "0006")
    db.alembic("upgrade", "head")
    assert (db.repair(project)["case"], db.repair(project)["origin"]) == (4, "restore_suspected")
    assert db.state(project) == (LEGACY, UNVERIFIED, 2)


# ------------------------------------------------------------------ downgrades and upgrading again

@pytest.mark.parametrize("target", ["0006", "-1", "0005", "base"])
def test_M7_no_downgrade_while_a_map_is_missing_or_unverified(db, target):
    db.old("upgrade", "0005")
    missing, unverified = db.project("Missing one"), db.project("Unverified one")
    db.run(unverified, ["table:hr.emp"])
    db.alembic("upgrade", "head")
    _refused(db, "downgrade", target, "2 project(s)", f"Missing one ({missing}): missing",
             f"Unverified one ({unverified}): unverified")
    assert db.revision() == "0007"


def _five_decided(db: Db) -> dict[str, str]:
    """At 0007, every project established: confirmed as it was, changed, recovered then confirmed, set, created."""
    db.old("upgrade", "0005")
    p = {name: db.project(name) for name in ("recovered", "missing then set")}
    db.run(p["recovered"], ["table:legacy.emp", "table:legacy.dept"])
    db.old("upgrade", "0006")
    p["confirmed"], p["changed"] = db.project("confirmed", LEGACY), db.project("changed", LEGACY)
    db.alembic("upgrade", "head")
    with app_on(db) as api:
        assert db.state(p["recovered"]) == (LEGACY, UNVERIFIED, 2)
        _confirm(api, p["recovered"])
        _confirm(api, p["confirmed"])
        _put(api, p["changed"], HR)
        _put(api, p["missing then set"], {**HR, "fin": "fin_data"})
        p["created"] = api.post("/api/v1/projects", json={"name": "created"}).json()["id"]
    return p


def test_M8_M10_every_decision_survives_a_downgrade_and_an_upgrade(db):
    p = _five_decided(db)
    decided = {project: db.state(project) for project in p.values()}
    assert {state for _, state, _ in decided.values()} == {ESTABLISHED}
    db.alembic("downgrade", "0006")
    newcomer = db.project("made at 0006", HR)
    unrecorded = db.old_put(p["confirmed"], {**LEGACY, "ops": "ops_data"}, user=db.user(), event=False)
    wins = db.old_put(p["changed"], {**LEGACY, "hr": "hr_new"}, user=db.user())
    before = db.frozen()

    db.alembic("upgrade", "head")

    for name in ("recovered", "missing then set", "created"):
        assert db.state(p[name]) == decided[p[name]], name
        assert db.repair(p[name])["case"] == "restored"
    assert db.state(p["changed"]) == ({**LEGACY, "hr": "hr_new"}, ESTABLISHED, wins)
    assert db.state(p["confirmed"]) == ({**LEGACY, "ops": "ops_data"}, UNVERIFIED, unrecorded)
    assert db.repair(p["confirmed"])["origin"] == "changed_after_its_record"
    assert db.state(newcomer) == (HR, UNVERIFIED, 2)
    assert db.repair(newcomer)["origin"] == "created_while_0007_was_not_applied"
    after = db.frozen()                                                  # M10
    assert {k: after[k] for k in before} == before


def test_M8_a_higher_version_with_the_same_contents_restores_the_record(db):
    """C3: key order and spelling do not make another map, and a version number alone means nothing."""
    p = _five_decided(db)
    recorded = db.state(p["changed"])
    db.alembic("downgrade", "0006")
    db.old_put(p["changed"], {"HR": "hr_data", '"LEGACY"': "public"}, user=db.user(), event=False)
    db.alembic("upgrade", "head")
    assert db.state(p["changed"]) == recorded == (HR, ESTABLISHED, recorded[2])


def test_M9_with_a_snapshot_no_downgrade_goes_below_0006(db):
    p = _five_decided(db)
    db.run(p["changed"], ["table:legacy.t"], schema_map=HR)
    for target in ("0005", "-2", "base"):
        _refused(db, "downgrade", target, "below revision 0006", "1 run(s)")
    db.alembic("downgrade", "0006")
    for target in ("0005", "-1"):
        _refused(db, "downgrade", target, "below revision 0006", "1 run(s)")


@pytest.mark.parametrize("steps", [["0005"], ["-1", "-1"]])
def test_M9_M10_without_a_snapshot_records_bring_every_map_back_after_0005(db, steps):
    p = _five_decided(db)
    decided = {project: db.state(project) for project in p.values()}
    for step in steps:
        db.alembic("downgrade", step)
    assert db.revision() == "0005"
    newcomer = db.project("made at 0005")
    db.run(newcomer, ["table:hr.emp"])
    before = db.frozen()

    db.alembic("upgrade", "head")

    assert {project: db.state(project) for project in p.values()} == decided       # never 0006's default
    assert db.state(newcomer) == (LEGACY, UNVERIFIED, 2)
    assert db.repair(newcomer)["origin"] == "created_while_0007_was_not_applied"
    after = db.frozen()                                                            # M10
    assert {k: after[k] for k in before} == before


@pytest.mark.parametrize("through", ["0005", "0006"])
@pytest.mark.parametrize("new_map", [{**LEGACY, "ops": "ops_data"}, LEGACY])
def test_M8_a_change_whose_event_is_lost_never_brings_the_older_map_back(db, through, new_map):
    """Below 0006 versions start at 1 again, so the lost change can carry the recorded version or a lower one."""
    db.old("upgrade", "0006")
    project, user = db.project("p", LEGACY), db.user()
    for i in range(3):
        db.old_put(project, {**LEGACY, "hr": f"hr_{i}"}, user=user)
    db.alembic("upgrade", "head")
    assert db.state(project) == ({**LEGACY, "hr": "hr_2"}, ESTABLISHED, 4)
    db.alembic("downgrade", through)
    if through == "0005":
        db.alembic("upgrade", "0006")
        assert db.sql("SELECT schema_map, schema_map_version FROM projects") == [(LEGACY, 1)]       # 0006's default
    version = db.old_put(project, new_map, user=user, event=False)
    assert version == (2 if through == "0005" else 5)
    db.alembic("upgrade", "head")
    assert db.state(project) == (new_map, UNVERIFIED, version)
    assert db.repair(project)["origin"] == "changed_after_its_record"


def test_M8_a_map_changed_by_hand_without_a_new_version_is_not_explained(db):
    p = _five_decided(db)
    db.alembic("downgrade", "0006")
    db.sql("UPDATE projects SET schema_map = '{\"legacy\": \"public\"}' WHERE id = %s", p["changed"])
    db.alembic("upgrade", "head")
    assert db.state(p["changed"])[:2] == (LEGACY, UNVERIFIED)


# ------------------------------------------------------------------ the revision itself

def test_M11_0007_reads_no_application_code_and_no_environment():
    tree = ast.parse(REVISION.read_text("utf-8"))
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | \
               {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported == {"json", "re", "typing", "alembic", "sqlalchemy"}
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
            {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"os", "environ", "getenv", "settings", "__import__", "importlib", "open", "eval", "exec"}


def test_M12_no_default_and_a_state_exactly_when_there_is_a_map(db):
    db.alembic("upgrade", "head")
    assert db.sql("SELECT is_nullable, column_default FROM information_schema.columns WHERE table_name = 'projects' "
                  "AND column_name = 'schema_map'") == [("YES", None)]
    project = db.project("p")                                                   # no map given: missing, no default
    assert db.state(project) == (*MISSING, 1)
    for change, constraint in [("schema_map = '{\"legacy\": \"public\"}'", "ck_projects_schema_map_state_set"),
                               ("schema_map_state = 'established'", "ck_projects_schema_map_state_set"),
                               ("schema_map = '{}', schema_map_state = 'fine'", "ck_projects_schema_map_state")]:
        with pytest.raises(psycopg.errors.CheckViolation) as caught:
            db.sql(f"UPDATE projects SET {change}")
        assert caught.value.diag.constraint_name == constraint


def _schemas(module, value) -> tuple[set, set, list]:
    found: tuple[set, set, list] = (set(), set(), [])
    module._schemas_in(value, *found)
    return found


def test_M13_the_id_rule_on_the_stored_sample_result():
    sample = json.loads((BACKEND / "tests" / "fixtures" / "migration_run_sample.json").read_text("utf-8"))
    assert _schemas(_module(), sample) == ({"legacy"}, set(), [])


def test_M13_the_id_rule_on_200_generated_results():
    module, rng = _module(), random.Random(7)
    schemas = ["legacy", "hr", "fin", "ops$1"]
    for _ in range(200):
        resolved, unresolved, doubts, result = set(), set(), [], {"objects": [], "problems": [], "blocked_by": []}
        for i in range(rng.randint(1, 6)):
            schema, kind = rng.choice(schemas), rng.choice(["table", "view", "sequence", "trigger", "package", "function"])
            object_id = f"{kind}:{schema}.o{i}" + (".m(number,date)" if kind == "function" and rng.random() < .5 else "")
            assert is_object_id(object_id)
            where = rng.choice(["entry", "text", "ticket", "key"])
            if where == "entry":
                result["objects"].append({"object_id": object_id})
            elif where == "text":
                result["problems"].append(f"stopped because of {object_id}, see above")
            elif where == "ticket":
                result["objects"].append({"ticket_id": f"pv-1/{object_id}"})
            else:
                result.setdefault("by_object", {})[object_id] = 1
            resolved.add(schema)
        if rng.random() < .5:
            first = rng.choice(schemas + ["pkg"])
            result["blocked_by"].append(f"unresolved:{first}.gone")
            unresolved.add(first)
        if rng.random() < .3:
            doubts.append(rng.choice(["hr.emp", "table:hr", "TABLE:HR.EMP", "table:hr.emp and more", "table:hr.a.b"]))
            assert not is_object_id(doubts[0])
            result["blocked_by"].append(doubts[0])
            if doubts[0].startswith("table:hr."):
                resolved.add("hr")
        result["problems"].append("the ratio is 3:legacy.x and mytable:other.x is not an id")
        assert _schemas(module, result) == (resolved, unresolved, doubts), result


def test_M13_ids_are_read_as_the_contract_reads_them():
    module = _module()
    for text in ["table:a.b", "table:a.b.c", "table:a", "function:a.b.c(number)", "function:a.b()", "procedure:a.b.c.d",
                 "unresolved:a.b", "unresolved:a.b.c", "unresolved:a", "unresolved:a.b(x)", "view:A.b", "view:a.b ", "index:a.b"]:
        assert bool(module._OBJECT_ID.fullmatch(text)) == is_object_id(text), text


def test_M13_the_copy_of_the_map_rules_agrees_with_the_applications():
    module = _module()
    for raw in [LEGACY, HR, {"HR": "h", "legacy": "public"}, {'"LEGACY"': "public"}, {'"Legacy"': "public"}, {}, None, [],
                {"legacy": "public", "LEGACY": "x"}, {"legacy": "public", "hr": "public"}, {"legacy": "public", "a b": "x"},
                {"legacy": "public", "hr": "user"}, {"legacy": "public", "hr": "pg_x"}, {"legacy": "public", "hr": "Hr"},
                {"legacy": "public", "hr": "information_schema"}, {"legacy": "public", "hr": 5}, {"legacy": "other"},
                {"legacy": "public", "hr": "a" * 64}, {"legacy": "public", **{f"s{i}": f"t{i}" for i in range(50)}}]:
        try:
            expected = validate_schema_map(raw)
        except SchemaMapError:
            expected = None
        assert module._canonical(raw) == expected, raw


def test_M13_no_application_code_reads_a_schema_from_object_ids():
    for path in (BACKEND / "app").rglob("*.py"):
        text = path.read_text("utf-8")
        assert "map_from_object_ids" not in text and "effective_schema_map" not in text, path


# ------------------------------------------------------------------ databases damaged before the guard existed

def _damaged(db: Db) -> tuple[str, str]:
    """A project with two mapped schemas and a run with that snapshot, taken back to 0005 without the guard."""
    db.old("upgrade", "0006")
    project = db.project("damaged", HR)
    run = db.run(project, ["function:hr.f", "table:hr.emp"], schema_map=HR)
    db.old("downgrade", "0005")
    return project, run


def _fix_is_never_checked(db: Db, api, run: str) -> None:
    from app.orchestration import fix_runs
    from app.schema.map_state import FIX_WITHOUT_MAP

    got = api.post(f"/api/v1/runs/{run}/tickets/function:hr.f/fixes", json={"code": "SELECT 1"})
    assert (got.status_code, got.json()["detail"]) == (409, FIX_WITHOUT_MAP)
    assert db.sql("SELECT count(*) FROM fix_verifications") == [(0,)]
    fix = db.fix(run, "function:hr.f", "queued")                         # queued by another way in
    called = []
    assert fix_runs.execute_fix(fix, lambda *a, **k: called.append(1), admin_url="x", pv_env="development") == "failed"
    assert called == [] and db.sql("SELECT error, lease FROM fix_verifications") == [(FIX_WITHOUT_MAP, None)]


def test_M14_a_trace_of_a_removed_0006_leaves_only_a_candidate(db):
    project, run = _damaged(db)
    db.alembic("upgrade", "head")
    assert db.state(project) == (*MISSING, 2)
    record = db.repair(project)
    assert (record["case"], record["state"], record["new_map"]) == (2, "missing", None)
    assert record["evidence"]["candidate_map"] == {"hr": "public"} and record["evidence"]["removed_columns"] == 3
    with app_on(db) as api:
        _put(api, project, {"legacy": "public", "hr": "hr_public"})
        assert db.state(project)[1] == ESTABLISHED
        _fix_is_never_checked(db, api, run)


def test_M15_without_the_trace_the_recovered_map_is_unverified_and_the_run_stays_blocked(db, make_db):
    project, run = _damaged(db)
    restored = make_db(db, "plain")
    restored.alembic("upgrade", "head")
    assert restored.state(project) == ({"hr": "public"}, UNVERIFIED, 2)
    assert restored.repair(project)["evidence"]["removed_columns"] == 0
    with app_on(restored) as api:
        assert api.post(f"/api/v1/projects/{project}/runs").status_code == 409
        _put(api, project, {"legacy": "public", "hr": "hr_data"})
        _fix_is_never_checked(restored, api, run)


def test_M15_with_no_decision_ever_recorded_nothing_is_established(db):
    project, _ = _damaged(db)
    assert db.sql("SELECT count(*) FROM audit_events") == [(0,)]
    db.alembic("upgrade", "head")
    assert db.sql("SELECT count(*) FROM projects WHERE schema_map_state = 'established'") == [(0,)]


# ------------------------------------------------------------------ the guard

def _one_decision(db: Db) -> str:
    db.alembic("upgrade", "head")
    with app_on(db) as api:
        project = api.post("/api/v1/projects", json={"name": "p"}).json()["id"]
        _put(api, project, HR)
    return project


@pytest.mark.parametrize("target", ["base", "0003", "-4"])
def test_G1_no_downgrade_below_0004_once_a_decision_is_recorded(db, target):
    _one_decision(db)
    _refused(db, "downgrade", target, "below revision 0004", "2 schema-map decision(s)")
    assert db.revision() == "0007"


def test_G1_a_change_recorded_by_53_counts_too(db):
    db.old("upgrade", "0006")
    db.old_put(db.project("p", LEGACY), HR, user=db.user())
    _refused(db, "downgrade", "base", "below revision 0004", "1 schema-map decision(s)")


def test_G2_step_by_step(db):
    project = _one_decision(db)
    for expected in ("0006", "0005", "0004"):
        db.alembic("downgrade", "-1")
        assert db.revision() == expected
    for target in ("-1", "0003", "base"):
        _refused(db, "downgrade", target, "below revision 0004")
    db.alembic("upgrade", "head")
    assert db.state(project) == (HR, ESTABLISHED, 2)
    db.run(project, ["table:legacy.t"], schema_map=HR)
    db.alembic("downgrade", "-1")
    for target in ("-1", "0005", "0003"):
        _refused(db, "downgrade", target, "below revision 000")


def test_G3_with_nothing_to_lose_a_downgrade_to_base_is_allowed(db):
    db.old("upgrade", "0006")
    db.project("p", LEGACY)
    db.event(str(uuid.uuid4()), {"name": "p"}, action="project_created")        # as code before 0007 wrote it
    db.alembic("downgrade", "base")
    assert db.revision() is None


@pytest.mark.parametrize("verb, revisions, refused", [
    *[("downgrade", r, True) for r in ("0007:0006", "0007:-1", "0007:base", "0006:0005", "0006:-1", "0006:base",
                                       "0005:0003", "0004:0003", "0004:-1", "0004:base")],
    *[("upgrade", r, True) for r in ("0005:head", "0006:head", "0006:+1", "base:head", "0006:0007")],
    ("downgrade", "0005:0004", False), ("downgrade", "0003:base", False), ("upgrade", "base:0006", False),
])
def test_G4_offline_scripts_that_cannot_check_are_not_written(db, verb, revisions, refused):
    output = io.StringIO()
    if not refused:
        db.offline(verb, revisions, output)
        assert "ALTER TABLE" in output.getvalue() or "CREATE TABLE" in output.getvalue() or "DROP TABLE" in output.getvalue()
        assert output.getvalue().rstrip().endswith("COMMIT;")
        return
    with pytest.raises(CommandError, match=r"No SQL was written\.") as caught:
        db.offline(verb, revisions, output)
    assert output.getvalue() == ""
    if "7" in revisions or "head" in revisions or "+1" in revisions:
        assert str(caught.value) == _module().NOT_OFFLINE


def test_G4_a_run_saved_while_the_downgrade_starts_is_counted(db):
    db.old("upgrade", "0006")
    project = db.project("p", LEGACY)
    errors: list[BaseException] = []

    def downgrade() -> None:
        try:
            db.alembic("downgrade", "0005")
        except BaseException as exc:  # noqa: BLE001 - checked below
            errors.append(exc)

    with psycopg.connect(db.url) as conn:
        conn.execute("INSERT INTO migration_runs (id, project_id, status, inputs, schema_map) VALUES (gen_random_uuid(), %s, "
                     "'queued', '[]', '{\"legacy\": \"public\"}')", (project,))
        thread = threading.Thread(target=downgrade)
        thread.start()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not db.sql(
                "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"):
            time.sleep(0.05)
        assert thread.is_alive()                                               # waiting for the write
        conn.commit()
    thread.join(30)
    assert not thread.is_alive() and len(errors) == 1 and "1 run(s)" in str(errors[0])
    assert db.revision() == "0006"
    assert db.sql("SELECT schema_map FROM migration_runs") == [(LEGACY,)]


def test_G4_stamp_cannot_step_over_the_guard(db):
    project = _one_decision(db)
    db.run(project, ["table:legacy.t"], schema_map=HR)
    _refused(db, "stamp", "0005", "below revision 0006")
    db.sql("DELETE FROM migration_runs")
    for target in ("0003", "base"):
        _refused(db, "stamp", target, "below revision 0004")
    output = io.StringIO()
    with pytest.raises(CommandError, match="No SQL was written"):
        db.offline("stamp", "0007:0005", output)
    assert output.getvalue() == ""
    db.alembic("stamp", "head")                                                # nothing goes back: allowed


HR_NEW = {**LEGACY, "hr": "hr_new"}


@pytest.mark.parametrize("before", ["recorded at 0006", "recorded by 0007", "no event at all", "unusable event"])
def test_G2_no_way_below_0006_while_a_map_has_no_record(db, before):
    """Below 0006 the column is made again with a default, and the older record would come back established."""
    db.old("upgrade", "0006")
    project, untouched, user = db.project("Lost change", LEGACY), db.project("Untouched", LEGACY), db.user()
    if before.startswith("recorded"):
        db.old_put(project, HR, user=user)
    if before == "recorded by 0007":
        db.sql("DELETE FROM projects WHERE id = %s", untouched)                 # it would be unverified
        db.alembic("upgrade", "head")
        db.alembic("downgrade", "0006")
    version = db.old_put(project, HR_NEW, user=user, event=False)
    if before == "unusable event":
        db.event(project, {"after": HR_NEW, "version": version}, user=user)
    texts = ("going below revision 0006", "1 project(s)", f"Lost change ({project})")
    for verb, target in [("downgrade", "0005"), ("downgrade", "-1"), ("downgrade", "base"), ("stamp", "0005"), ("stamp", "base")]:
        _refused(db, verb, target, *texts)
    was = db.sha()
    for target in ("0005", "base"):
        with pytest.raises(CommandError, match="Nothing was changed") as caught:
            _purge(db, target)
        assert f"Lost change ({project})" in str(caught.value) and (db.sha(), db.revision()) == (was, "0006")
    db.alembic("upgrade", "head")
    assert db.state(project) == (HR_NEW, UNVERIFIED, version)


def test_G2_a_recorded_map_and_an_untouched_default_still_go_below_0006(db):
    db.old("upgrade", "0006")
    recorded = db.project("recorded", LEGACY)
    db.project("untouched", LEGACY)
    db.old_put(recorded, HR, user=db.user())
    db.alembic("downgrade", "0005")
    db.alembic("upgrade", "0006")                                              # made again, not touched since
    db.alembic("downgrade", "0005")
    db.alembic("upgrade", "head")
    assert db.state(recorded) == (HR, ESTABLISHED, 2)


REPAIR = {"case": 4, "origin": "x", "reason": "x", "previous_map": LEGACY, "new_map": HR, "state": ESTABLISHED,
          "version": 2, "evidence": {}}
CHANGE = {"before": LEGACY, "after": HR, "previous_state": UNVERIFIED, "state": ESTABLISHED, "version": 2, "reason": "x"}
CREATED = {"name": "p", "schema_map": HR, "state": ESTABLISHED, "version": 1, "source": "x"}


@pytest.mark.parametrize("action, detail, more, trusted", [
    ("schema_map_repair", REPAIR, {"actor": "migration 0007"}, True),
    ("schema_map_repair", REPAIR, {"actor": "nobody"}, False),
    ("schema_map_repair", REPAIR, {"actor": "migration 0007", "user": True}, False),
    ("schema_map_repair", {**REPAIR, "evidence": None}, {"actor": "migration 0007"}, False),
    ("schema_map_changed", CHANGE, {"user": True}, True),
    ("schema_map_changed", CHANGE, {"actor": "local-developer"}, True),            # logins off
    ("schema_map_changed", CHANGE, {"actor": "nobody"}, False),
    ("schema_map_changed", CHANGE, {"actor": "nobody", "user": True}, False),
    ("schema_map_changed", CHANGE, {"actor": "migration 0007"}, False),
    ("schema_map_changed", {**CHANGE, "version": 1}, {"user": True}, False),
    ("schema_map_changed", {**CHANGE, "state": UNVERIFIED}, {"user": True}, False),
    ("schema_map_changed", {**CHANGE, "before": "x"}, {"user": True}, False),
    ("schema_map_confirmed", CHANGE, {"user": True}, True),
    ("schema_map_confirmed", {**CHANGE, "reason": None}, {"user": True}, False),
    ("schema_map_confirmed", CHANGE, {"actor": "nobody"}, False),
    ("project_created", CREATED, {"actor": "local-developer"}, True),
    ("project_created", CREATED, {"actor": "nobody"}, False),
    ("project_created", {**CREATED, "version": 2}, {"user": True}, False),
])
def test_M2_every_kind_of_record_needs_its_exact_shape_and_actor(db, action, detail, more, trusted):
    db.old("upgrade", "0006")
    project = db.project("p", HR)
    if more.get("user"):
        more = {**more, "user": db.user()}
    db.event(project, detail, action=action, **more)
    db.alembic("upgrade", "head")
    assert db.state(project)[:2] == (HR, ESTABLISHED if trusted else UNVERIFIED)


@pytest.mark.parametrize("later", ["email changed", "user deleted"])
@pytest.mark.parametrize("stateless", [True, False])
def test_M2_a_real_record_outlives_a_change_of_its_user(db, later, stateless):
    db.old("upgrade", "0006")
    project, user = db.project("p", LEGACY), db.user()
    db.old_put(project, HR, user=user, event=False)
    db.event(project, {k: CHANGE[k] for k in ("before", "after", "version")} if stateless else CHANGE, user=user)
    db.sql("UPDATE users SET email = 'new@example.com'" if later == "email changed" else "DELETE FROM users")
    db.alembic("upgrade", "head")
    # Code at 0006 wrote no state, so the design asks for a user id, and deleting the user removes it.
    lost = stateless and later == "user deleted"
    assert db.state(project) == (HR, UNVERIFIED if lost else ESTABLISHED, 2)


@pytest.mark.parametrize("malformed", [["legacy"], "legacy", 5, {"legacy": 1}, {"legacy": None}])
def test_M2_a_malformed_map_is_missing_and_can_be_set(db, malformed):
    db.old("upgrade", "0006")
    project = db.project("p", malformed)
    db.alembic("upgrade", "head")
    assert db.state(project) == (*MISSING, 2)
    assert db.repair(project)["previous_map"] == malformed
    with app_on(db) as api:
        assert api.get(f"/api/v1/projects/{project}/schema-map").json()["state"] == "missing"
        _put(api, project, HR)


def test_M8_a_project_named_with_spaces_keeps_its_creation_record(db):
    db.alembic("upgrade", "head")
    with app_on(db) as api:
        project = api.post("/api/v1/projects", json={"name": "  "}).json()["id"]
    db.alembic("downgrade", "0006")
    db.alembic("upgrade", "head")
    assert db.state(project) == (LEGACY, ESTABLISHED, 1)


def test_G4_a_refused_purge_does_not_name_a_revision_it_would_not_go_below(db):
    _one_decision(db)
    with pytest.raises(CommandError, match="stamp --purge") as caught:
        _purge(db, "0006")
    assert "0004" not in str(caught.value) and "2 schema-map decision(s)" in str(caught.value)


def _purge(db: Db, revision: str) -> None:
    from alembic import command

    command.stamp(db._config(BACKEND / "alembic"), revision, purge=True)


def test_G4_stamp_0006_is_refused_as_the_downgrade_is(db):
    db.old("upgrade", "0005")
    missing = db.project("Missing one")
    db.alembic("upgrade", "head")
    _refused(db, "stamp", "0006", "1 project(s)", f"Missing one ({missing}): missing")
    with app_on(db) as api:
        _put(api, missing, HR)
    db.alembic("stamp", "0006")                                                # allowed when the downgrade is
    assert db.revision() == "0006"


@pytest.mark.parametrize("what", ["blocked map", "snapshot", "decision"])
def test_G4_stamp_purge_is_refused_while_there_is_something_to_lose(db, what):
    db.alembic("upgrade", "head")
    project = db.project("p")
    if what != "blocked map":
        db.sql("UPDATE projects SET schema_map = '{\"legacy\": \"public\"}', schema_map_state = 'established'")
    if what == "snapshot":
        db.run(project, ["table:legacy.t"], schema_map=LEGACY)
    if what == "decision":
        db.event(project, {}, action="schema_map_confirmed")
    before = db.sha()
    for target in ("0006", "0005", "0003", "base"):
        with pytest.raises(CommandError, match="Nothing was changed"):
            _purge(db, target)
        assert (db.sha(), db.revision()) == (before, "0007")
    for target in ("head", "0007"):                                            # goes back nowhere
        _purge(db, target)
        assert db.revision() == "0007"


def test_G4_stamp_purge_with_nothing_to_lose_is_allowed(db):
    db.alembic("upgrade", "head")
    _purge(db, "0006")
    assert db.revision() == "0006"


def test_the_unguarded_runner_is_the_one_of_233623f():
    import subprocess

    shown = subprocess.run(["git", "show", "233623f:backend/alembic/env.py"], cwd=BACKEND, capture_output=True)
    if shown.returncode:
        pytest.skip("233623f is not in this checkout")
    assert shown.stdout == (Path(__file__).with_name("alembic_env_233623f.txt")).read_bytes()
