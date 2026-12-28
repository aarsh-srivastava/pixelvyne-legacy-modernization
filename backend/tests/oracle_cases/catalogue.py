"""Read the Oracle case collection: one .sql file per case under cases/<category>/, and manifest.json.

A case file starts with a header of ``-- key: value`` comment lines, then the Oracle source. The source is
one file named ``<id>.sql``, or several, each introduced by ``-- file: <name>``. Header keys:

    id, category, title           required; the id is the file name without .sql
    why                           why the expected outcome follows from Oracle semantics or product rules
    expect <object_id>: <class>   one line per object the analysis must discover (the exact set)
    route <object_id>: <route>    the route the analysis must give it (rules, gemini, review, schema, none)
    dep <a> -> <b>                b must be among a's dependencies
    nodep <a> -> <b>              b must not be among a's dependencies (a name in a string, a comment ...)
    finding <object_id>: <CODE>   the readiness report must hold a finding with that code for the object
    blocked <object_id>           the readiness report must stop it (can_proceed false)
    run: completed | not_run      the run status the pipeline must end with (default completed)
    target: planned | sample      planned (default): a throwaway target created from the case's own DDL by the
                                  product's planner (schema/ddl.plan_schema); sample: the demo engine exactly
                                  (orchestration/demo_engine.run_demo_migration: the sample's tables, golden
                                  tests and recorded answers)
    input: refused                analyse must refuse the upload (MigrationInputError); nothing else is run
    schema_map: {json}            the schema map in force (default: the upload schema to public)
    test: {json}                  a hand-written test: id, object, inputs, optional fixture_rows, and
                                  oracle (return / out / rows / table_diffs / error), and for a trigger the
                                  action that fires it, and optionally ``masked`` ({table: [columns]}:
                                  columns that hold the clock; the answer says {"$clock": true} where Oracle
                                  stores the current time, and NULL or any other value still fails); Oracle's answer is justified in ``why``
    uncertain: <text>             the right outcome is not certain; the class is then never "pass"

Outcome classes (what the pipeline's final ObjectStatus may be):

    pass       passed: a correct conversion is plausible and a hand-written test proves it on PostgreSQL
               (a table or sequence: the target the product's planner creates matches the Oracle DDL)
    convert    passed or passed_needs_review: the product supports it; refusing it is unnecessary
    not_pass   anything but passed: PixelVyne cannot establish the behaviour ("must not pass silently")
    stop       needs_human or not_converted: today's product rules say it must not be converted (a missing rule
               is a coverage gap: when a rule arrives, the case's class changes with it)

Values in JSON: an integer is an int, any other number a Decimal, {"$ts": "2024-02-29T13:45:00"} a
datetime (Oracle DATE), {"$dec": "1.50"} a Decimal, {"$clock": true} the current time in a masked column.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CASES_DIR = HERE / "cases"
MANIFEST = HERE / "manifest.json"

#: Stands for "the time of the run" in a masked column, in the case's answer and in what PostgreSQL stored.
CLOCK = "<clock>"

CLASSES = ("pass", "convert", "not_pass", "stop")
ROUTES = ("rules", "gemini", "review", "schema", "none")
CATEGORIES = {
    "packages": "Packages: spec and body, overloads, package state, constants",
    "cursors": "Explicit, implicit and REF cursors, cursor FOR loops, cursor attributes",
    "exceptions": "Named exceptions, PRAGMA EXCEPTION_INIT, RAISE_APPLICATION_ERROR, WHEN OTHERS",
    "triggers": "Row and statement triggers, BEFORE / AFTER, :NEW / :OLD, WHEN, compound triggers",
    "dynamic_sql": "EXECUTE IMMEDIATE, OPEN FOR a string, DBMS_SQL",
    "collections": "Associative arrays, nested tables, VARRAYs, BULK COLLECT, FORALL",
    "hierarchical": "CONNECT BY, PRIOR, LEVEL, SYS_CONNECT_BY_PATH, START WITH",
    "dates_numbers": "DATE arithmetic, TRUNC / ROUND, ADD_MONTHS, MONTHS_BETWEEN, NUMBER precision, implicit "
                     "conversion, NVL / DECODE, '' as NULL",
    "quoted_names": "Quoted mixed-case names and reserved words",
    "schemas": "Several schemas: qualified references and schema maps",
    "ddl": "Tables and sequences: types, defaults, keys, CHECK constraints",
    "views": "Views: joins, outer joins, set operators, analytic functions",
    "routines": "Plain functions and procedures: parameters, SELECT INTO, DML, control flow",
}

_HEADER = re.compile(r"^--\s?(\w+)(\s*:\s?|\s+)(.*)$")
_WITH_ARGUMENT = ("expect", "route", "finding")
_ARROW = re.compile(r"^\s*(\S+)\s*->\s*(\S+)\s*$")
_FILE = re.compile(r"^--\s?file:\s*(\S+)\s*$")


@dataclass(frozen=True)
class HandTest:
    test_id: str
    object_id: str
    inputs: dict[str, Any]
    oracle: dict[str, Any]
    fixture_rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    order_by: tuple[str, ...] = ()
    description: str = ""
    action: str | None = None
    masked: dict[str, set[str]] = field(default_factory=dict)


@dataclass
class Case:
    id: str
    category: str
    title: str
    path: Path
    files: dict[str, str]
    why: str = ""
    expect: dict[str, str] = field(default_factory=dict)
    routes: dict[str, str] = field(default_factory=dict)
    deps: list[tuple[str, str]] = field(default_factory=list)
    nodeps: list[tuple[str, str]] = field(default_factory=list)
    findings: list[tuple[str, str]] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    run: str = "completed"
    input_refused: bool = False
    target: str = "planned"
    schema_map: dict[str, str] | None = None
    tests: list[HandTest] = field(default_factory=list)
    uncertain: str = ""


def decode(value: Any) -> Any:
    """JSON values as the comparator expects them (see the module docstring)."""
    if isinstance(value, dict):
        if set(value) == {"$ts"}:
            return dt.datetime.fromisoformat(value["$ts"])
        if set(value) == {"$clock"}:
            return CLOCK
        if set(value) == {"$dec"}:
            return Decimal(value["$dec"])
        return {k: decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v) for v in value]
    return value


def _json(text: str, where: str) -> Any:
    try:
        return decode(json.loads(text, parse_float=Decimal))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{where}: bad JSON ({exc})") from exc


def parse_case(path: Path) -> Case:
    lines = path.read_text(encoding="utf-8").splitlines()
    header: list[str] = []
    i = 0
    while i < len(lines) and lines[i].startswith("--") and not _FILE.match(lines[i]):
        header.append(lines[i])
        i += 1
    body = lines[i:]
    files: dict[str, str] = {}
    current, chunk = None, []
    for line in body:
        match = _FILE.match(line)
        if match:
            if current is not None:
                files[current] = "\n".join(chunk).strip("\n") + "\n"
            current, chunk = match.group(1), []
        else:
            chunk.append(line)
    if current is None:
        current = f"{path.stem}.sql"
    files[current] = "\n".join(chunk).strip("\n") + "\n"

    case = Case(id="", category="", title="", path=path, files=files)
    where = path.name
    for line in header:
        match = _HEADER.match(line)
        if not match:
            raise ValueError(f"{where}: header line not understood: {line!r}")
        key, rest = match.group(1), match.group(3).strip()
        arg, value = None, rest
        if key in _WITH_ARGUMENT:
            if ":" in match.group(2) or ": " not in rest:
                raise ValueError(f"{where}: {key} needs '<object_id>: <value>'")
            arg, value = (part.strip() for part in rest.rsplit(": ", 1))
        elif ":" not in match.group(2):
            raise ValueError(f"{where}: header line not understood: {line!r}")
        if key in ("id", "category", "title", "why", "uncertain") and arg is None:
            setattr(case, key, (getattr(case, key) + " " + value).strip() if key in ("why", "uncertain") else value)
        elif key == "expect" and arg:
            if value not in CLASSES:
                raise ValueError(f"{where}: unknown outcome class {value!r}")
            if arg in case.expect:
                raise ValueError(f"{where}: {arg} expected twice")
            case.expect[arg] = value
        elif key == "route" and arg:
            if value not in ROUTES:
                raise ValueError(f"{where}: unknown route {value!r}")
            case.routes[arg] = value
        elif key in ("dep", "nodep") and arg is None:
            arrow = _ARROW.match(value)
            if not arrow:
                raise ValueError(f"{where}: {key} needs 'a -> b'")
            (case.deps if key == "dep" else case.nodeps).append((arrow.group(1), arrow.group(2)))
        elif key == "finding" and arg:
            case.findings.append((arg, value))
        elif key == "blocked" and arg is None:
            case.blocked.append(value)
        elif key == "run" and arg is None:
            if value not in ("completed", "not_run"):
                raise ValueError(f"{where}: run must be completed or not_run")
            case.run = value
        elif key == "target" and arg is None:
            if value not in ("planned", "sample"):
                raise ValueError(f"{where}: target must be planned or sample")
            case.target = value
        elif key == "input" and arg is None:
            if value != "refused":
                raise ValueError(f"{where}: input must be refused")
            case.input_refused = True
        elif key == "schema_map" and arg is None:
            case.schema_map = _json(value, where)
        elif key == "test" and arg is None:
            raw = _json(value, where)
            unknown = set(raw) - {"id", "object", "inputs", "oracle", "fixture_rows", "order_by", "description",
                                 "action", "masked"}
            if unknown or not {"id", "object", "oracle"} <= set(raw):
                raise ValueError(f"{where}: a test needs id, object and oracle (unknown keys: {sorted(unknown)})")
            case.tests.append(HandTest(test_id=raw["id"], object_id=raw["object"], inputs=raw.get("inputs", {}),
                                       oracle=raw["oracle"], fixture_rows=raw.get("fixture_rows", {}),
                                       order_by=tuple(raw.get("order_by", ())),
                                       description=raw.get("description", ""), action=raw.get("action"),
                                       masked={k: set(v) for k, v in raw.get("masked", {}).items()}))
        else:
            raise ValueError(f"{where}: unknown header key {key!r}")
    _check(case)
    return case


def _check(case: Case) -> None:
    where = case.path.name
    if case.id != case.path.stem:
        raise ValueError(f"{where}: id {case.id!r} must be the file name")
    if case.category not in CATEGORIES or case.path.parent.name != case.category:
        raise ValueError(f"{where}: category {case.category!r} must be one of the categories and its folder")
    if not case.title:
        raise ValueError(f"{where}: no title")
    if not case.why:
        raise ValueError(f"{where}: no 'why' (the justification of the expected outcome)")
    if case.target == "sample" and case.tests:
        raise ValueError(f"{where}: a sample-target case is judged by the golden tests only")
    if case.input_refused:
        if case.expect:
            raise ValueError(f"{where}: a refused input has no objects to expect")
        return
    if not case.expect:
        raise ValueError(f"{where}: no expected objects")
    named = {*case.routes, *(a for a, _ in case.deps), *(a for a, _ in case.nodeps), *(o for o, _ in case.findings),
             *case.blocked, *(t.object_id for t in case.tests)}
    strays = sorted(named - set(case.expect))
    if strays:
        raise ValueError(f"{where}: names objects it does not expect: {strays}")
    for object_id, cls in case.expect.items():
        tested = any(t.object_id == object_id for t in case.tests)
        if object_id.startswith(("table:", "sequence:")):
            continue          # judged by the target check against the DDL, not by tests
        if cls == "pass" and not tested:
            raise ValueError(f"{where}: {object_id} is expected to pass without a hand-written test")
        if cls == "pass" and case.uncertain:
            raise ValueError(f"{where}: an uncertain case never expects pass")
    ids = [t.test_id for t in case.tests]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{where}: duplicate test ids")


def case_paths() -> list[Path]:
    return sorted(CASES_DIR.glob("*/*.sql"))


def load_cases() -> list[Case]:
    cases = [parse_case(p) for p in case_paths()]
    ids = [c.id for c in cases]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:
        raise ValueError(f"case ids used twice: {twice}")
    test_ids = [t.test_id for c in cases for t in c.tests]
    twice = sorted({i for i in test_ids if test_ids.count(i) > 1})
    if twice:
        raise ValueError(f"test ids used twice: {twice}")
    return cases


def manifest_entries(cases: list[Case]) -> list[dict]:
    """What manifest.json lists for each case (it is checked against the files, never the other way)."""
    return [{"id": c.id, "category": c.category, "file": c.path.relative_to(HERE).as_posix(), "title": c.title,
             "objects": len(c.expect), "tests": len(c.tests), "uncertain": bool(c.uncertain)} for c in cases]


def manifest(cases: list[Case]) -> dict:
    counts: dict[str, int] = {}
    for c in cases:
        counts[c.category] = counts.get(c.category, 0) + 1
    return {"format": 1, "categories": {k: {"description": v, "cases": counts.get(k, 0)} for k, v in CATEGORIES.items()},
            "total": len(cases), "cases": manifest_entries(cases)}
