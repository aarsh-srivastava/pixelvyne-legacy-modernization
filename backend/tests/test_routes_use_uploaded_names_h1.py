"""routes_for classifies each object with the same context as the converter (H1, audit of 10 Dec).

Before: routes_for called detect_features without the uploaded objects' names. A call from one
uploaded function to another (net_amount -> tax_rate) was then an unknown construct, so the
route said review, while the converter (which passes the names) converted it by rules. When that
object's tests passed, building the run result broke the contract (a review-route object cannot
pass without a human), so the whole run failed. The samples never call one standalone uploaded
function from another, which is why no earlier test caught it.
"""

import json
from pathlib import Path

import pytest

from app.contracts import ObjectType, Route, SourceFile
from app.migration.features import (
    column_types,
    detect_features,
    known_names,
    package_symbols,
    quoted_case_names,
)
from app.orchestration.pipeline import analyse
from app.orchestration.run_result import _ROUTE_BY_HANDLING, routes_for
from app.parsers.oracle_parser import parse_sources_detailed
from tests.test_pipeline_engine import FakeStages, run

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = ROOT / "samples" / "oracle"
SAMPLE_2_DIR = ROOT / "samples" / "oracle_orders"   # sample 2: checked once it is in the repository
FIXTURE = Path(__file__).parent / "fixtures" / "migration_run_sample.json"

CALLS = {
    "01_schema.sql": "CREATE TABLE orders (id NUMBER PRIMARY KEY, amount NUMBER);\n",
    "02_code.sql": """CREATE OR REPLACE FUNCTION tax_rate (p NUMBER) RETURN NUMBER AS
BEGIN
  RETURN p * 0.1;
END tax_rate;
/
CREATE OR REPLACE FUNCTION net_amount (p NUMBER) RETURN NUMBER AS
BEGIN
  RETURN p - tax_rate(p);
END net_amount;
/
CREATE OR REPLACE PROCEDURE book_order (p_id NUMBER, p_amount NUMBER) AS
BEGIN
  INSERT INTO orders (id, amount) VALUES (p_id, net_amount(p_amount));
END book_order;
/
CREATE OR REPLACE PROCEDURE book_two (p_id NUMBER, p_amount NUMBER) AS
BEGIN
  book_order(p_id, p_amount);
  book_order(p_id + 1, p_amount);
END book_two;
/
""",
}


def _objects(files):
    return parse_sources_detailed(files).objects


def _converter_routes(objects):
    """The route the converter's own classification implies: the same packages, names, column types
    and quoted names, built with the same functions as migration/converter.py. The helper was missing
    the column types (the converter has passed them since F2's CHAR_PADDING), which only showed once
    sample 2's CHAR(3) comparison reached this test."""
    names, columns, quoted = known_names(objects), column_types(objects), quoted_case_names(objects)
    packages = package_symbols(objects)
    return {o.object_id: _ROUTE_BY_HANDLING[detect_features(
                o.source_code, package=o.package, packages=packages, names=names, columns=columns,
                references=[o.object_id, *o.depends_on], unsupported=quoted).handling]
            for o in objects if o.type not in (ObjectType.TABLE, ObjectType.SEQUENCE, ObjectType.PACKAGE)}


# ------------------------------------------------------------------ the crash


def test_a_run_whose_functions_call_each_other_completes():
    # Before the fix this raised a contract ValidationError while building the run result.
    result = run(CALLS, stages=FakeStages())
    outcomes = {o.object_id.split(".")[-1]: (o.route.value, o.status.value) for o in result.objects}
    assert outcomes["net_amount"] == ("rules", "passed")
    assert outcomes["book_order"] == ("rules", "passed")
    assert outcomes["book_two"] == ("rules", "passed")
    assert outcomes["tax_rate"] == ("rules", "passed")


def test_calls_between_uploaded_objects_route_by_rules():
    routes = {k.split(".")[-1]: v for k, v in routes_for(_objects(CALLS)).items()}
    assert routes == {"orders": Route.SCHEMA, "tax_rate": Route.RULES, "net_amount": Route.RULES,
                      "book_order": Route.RULES, "book_two": Route.RULES}


def test_the_pre_migration_analysis_gets_the_same_routes():
    analysis = analyse([SourceFile.of(name, text) for name, text in CALLS.items()])
    assert {k.split(".")[-1]: v for k, v in analysis.routes.items()}["net_amount"] is Route.RULES


# ------------------------------------------------------------------ guards


def test_a_call_to_something_not_uploaded_still_goes_to_review():
    files = {"f.sql": "CREATE OR REPLACE FUNCTION f (p NUMBER) RETURN NUMBER AS BEGIN RETURN not_uploaded(p); END f;\n/\n"}
    [route] = routes_for(_objects(files)).values()
    assert route is Route.REVIEW


@pytest.mark.parametrize("files", [CALLS, SAMPLE_DIR, SAMPLE_2_DIR], ids=["calls", "sample 1", "sample 2"])
def test_routes_for_agrees_with_the_converter_for_every_object(files):
    if isinstance(files, Path):
        if not any(files.glob("*.sql")):
            pytest.skip(f"{files.name} is not in this checkout yet")
        files = {p.name: p.read_text() for p in sorted(files.glob("*.sql"))}
    objects = _objects(files)
    routes = routes_for(objects)
    assert {k: v for k, v in routes.items() if k in _converter_routes(objects)} == _converter_routes(objects)


# ------------------------------------------------------------------ the helper above hides nothing


def _sample(folder):
    if not any(folder.glob("*.sql")):
        pytest.skip(f"{folder.name} is not in this checkout yet")
    return {p.name: p.read_text() for p in sorted(folder.glob("*.sql"))}


@pytest.mark.parametrize("files", [CALLS, SAMPLE_DIR, SAMPLE_2_DIR], ids=["calls", "sample 1", "sample 2"])
def test_the_helper_answers_for_every_code_object(files):
    """No object is left out of the comparison: what the helper has no route for is a table, sequence or package."""
    objects = _objects(_sample(files) if isinstance(files, Path) else files)
    compared = set(_converter_routes(objects))
    assert compared
    assert {o.type.value for o in objects if o.object_id not in compared} <= {"table", "sequence", "package"}
    assert set(routes_for(objects)) == {o.object_id for o in objects}


@pytest.mark.parametrize("name", ["known_names", "column_types", "quoted_case_names", "package_symbols",
                                  "detect_features"])
@pytest.mark.parametrize("error", [ValueError, AssertionError, KeyError])
def test_an_error_inside_the_helper_reaches_the_test(monkeypatch, name, error):
    def broken(*args, **kwargs):
        raise error("broken on purpose")

    monkeypatch.setitem(globals(), name, broken)
    with pytest.raises(error, match="broken on purpose"):
        test_routes_for_agrees_with_the_converter_for_every_object(CALLS)


def test_one_wrong_or_missing_route_fails_the_comparison(monkeypatch):
    real = routes_for
    code = sorted(_converter_routes(_objects(CALLS)))
    assert len(code) == 4
    for object_id in code:
        for routes in ({object_id: Route.REVIEW}, None):          # a wrong route, then no route
            def wrong(objects, routes=routes, object_id=object_id):
                found = {**real(objects), **(routes or {})}
                return found if routes else {k: v for k, v in found.items() if k != object_id}

            monkeypatch.setitem(globals(), "routes_for", wrong)
            with pytest.raises(AssertionError):
                test_routes_for_agrees_with_the_converter_for_every_object(CALLS)


def test_sample_1_routes_are_unchanged():
    files = {p.name: p.read_text() for p in sorted(SAMPLE_DIR.glob("*.sql"))}
    committed = {o["object_id"]: o["route"] for o in json.loads(FIXTURE.read_text())["objects"]}
    assert {k: v.value for k, v in routes_for(_objects(files)).items()} == committed
