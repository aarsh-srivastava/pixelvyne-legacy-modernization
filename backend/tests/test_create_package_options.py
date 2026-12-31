"""CREATE PACKAGE with every option Oracle has: read, or sent to a person; never a crash of the analysis.

On 34a6229 (and on 233623f and main) CREATE EDITIONABLE PACKAGE, and a specification with AUTHID and no body in the
upload, raised ValueError, so the whole upload was lost. With a body the specification was silently not read."""

from __future__ import annotations

import pytest

from app.contracts import MigrationInputError, SourceFile
from app.migration.converter import OracleToPostgresConverter
from app.migration.features import analyze_package, invoker_rights, package_symbols
from app.orchestration.pipeline import analyse
from app.schema.active import schema_map_in_use
from tests.test_pipeline_engine import run, statuses

F = "function:legacy.p.f"
OPTIONS = ["", " AUTHID DEFINER", " AUTHID CURRENT_USER", " ACCESSIBLE BY (PROCEDURE q, PACKAGE hr.z, \"R\")", " SHARING = METADATA",
           " DEFAULT COLLATION USING_NLS_COMP", " sharing=none default collation using_nls_comp authid definer accessible by (q)",
           "/* AS */ AUTHID -- IS\n DEFINER /* c */", "\nAUTHID\nDEFINER\n"]
CREATES = ["CREATE PACKAGE", "CREATE OR REPLACE PACKAGE", "CREATE EDITIONABLE PACKAGE", "CREATE OR REPLACE NONEDITIONABLE PACKAGE",
           "create /* x */ or replace -- y\n editionable package"]
NAMES = ["p", '"P"', "legacy.p", '"LEGACY" . "P"', "/* n */ p"]


def upload(create="CREATE PACKAGE", name="p", options="", body=True, body_options="", spec="", member="a + g + h") -> str:
    text = f"{create} {name}{options} AS\n  g CONSTANT NUMBER := 1;\n  {spec}\n  FUNCTION f (a NUMBER) RETURN NUMBER;\nEND p;\n/\n"
    if body:
        text += (f"{create} BODY {name}{body_options} IS\n  h NUMBER := 2;\n  FUNCTION f (a NUMBER) RETURN NUMBER IS\n"
                 f"  BEGIN\n    RETURN {member};\n  END;\nEND;\n/\n")
    return text


def read(text: str):
    return analyse([SourceFile.of("p.sql", text)])


def symbols(text: str):
    return package_symbols(read(text).objects)["p"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("create", CREATES)
@pytest.mark.parametrize("options", OPTIONS)
def test_every_header_is_read_like_the_plain_one(create, name, options):
    text = upload(create, name, options)
    plain, found = symbols(upload()), symbols(text)
    assert (found.name, found.variables, found.members) == (plain.name, plain.variables, plain.members)
    assert {n: v.scope for n, v in found.variables.items()} == {"g": "spec", "h": "body"}
    assert getattr(found, "option_problem", None) is None and found.invoker_rights == ("CURRENT_USER" in options)
    assert read(text).routes[F].value == "rules"


@pytest.mark.parametrize("create", CREATES)
@pytest.mark.parametrize("options", OPTIONS)
def test_a_specification_alone_is_read(create, options):
    assert set(symbols(upload(create, options=options, body=False)).variables) == {"g"}


def test_a_public_variable_is_seen_behind_an_option():
    """Other code can change it, so its use needs a person; with AUTHID the specification was not read."""
    text = upload(options=" AUTHID DEFINER", spec="v NUMBER := 1;", member="a + v")
    assert read(text).routes[F].value == "review"


@pytest.mark.parametrize("options", [" DEFAULT COLLATION BINARY_CI", " SHARING = DATA", " AUTHID OWNER", " NEW_OPTION",
                                     " AUTHID DEFINER AUTHID DEFINER", " ACCESSIBLE BY ()", " SHARING"])
def test_an_unknown_or_invalid_option_needs_a_person(options):
    result = read(upload(options=options))
    assert result.routes[F].value == "review"
    assert any("option" in f.detail for f in result.readiness.findings_for(F))


@pytest.mark.parametrize("options, valid", [(" SHARING = NONE", True), (" AUTHID DEFINER", False), (" ACCESSIBLE BY (q)", False)])
def test_a_body_takes_only_sharing(options, valid):
    assert (read(upload(body_options=options)).routes[F].value == "rules") is valid


@pytest.mark.parametrize("name", ['"AS"', '"IS"', '"Is it"'])
def test_a_name_that_looks_like_the_end_of_the_header(name):
    found = analyze_package(f"CREATE PACKAGE {name} AUTHID DEFINER AS g CONSTANT NUMBER := 1; END;")
    assert found.name == name.strip('"').lower() and set(found.variables) == {"g"}


# --- AUTHID CURRENT_USER: a member needs the same sign-off as a standalone routine


class Deployer:
    database = "target"

    def deploy(self, code, target):
        from types import SimpleNamespace
        return SimpleNamespace(ok=True, error=None, refused=False)


STANDALONE = "CREATE FUNCTION f (a NUMBER) RETURN NUMBER AUTHID CURRENT_USER IS BEGIN RETURN a; END f;\n/\n"


@pytest.mark.parametrize("create", CREATES)
def test_invoker_rights_need_sign_off_in_a_package_as_in_a_standalone_routine(create):
    def converted(text, object_id):
        objects = read(text).objects
        obj = next(o for o in objects if o.object_id == object_id)
        assert invoker_rights(obj, package_symbols(objects))
        return OracleToPostgresConverter(Deployer(), objects).convert(obj)

    alone = converted(STANDALONE, "function:legacy.f")
    member = converted(upload(create, options=" AUTHID CURRENT_USER"), F)
    for result in (alone, member):
        assert result.compiled_ok and result.needs_review and any("AUTHID CURRENT_USER" in w for w in result.warnings)


def test_invoker_rights_with_several_schemas_go_to_a_person_in_both():
    with schema_map_in_use({"legacy": "public", "hr": "hr_target"}):
        assert read(STANDALONE).routes["function:legacy.f"].value == "review"
        assert read(upload("CREATE EDITIONABLE PACKAGE", options=" AUTHID CURRENT_USER")).routes[F].value == "review"


# --- ACCESSIBLE BY: PostgreSQL has no such limit


def caller(name: str) -> str:
    return f"CREATE FUNCTION {name} RETURN NUMBER IS BEGIN RETURN p.f(1); END {name};\n/\n"


def test_code_that_accessible_by_does_not_list_needs_a_person():
    routes = read(upload(options=" ACCESSIBLE BY (FUNCTION q, legacy.r, hr.s)") + caller("q") + caller("r") + caller("s")
                  + caller("other")).routes
    assert {n: routes[f"function:legacy.{n}"].value for n in ("q", "r", "s", "other")} == {
        "q": "rules", "r": "rules", "s": "review", "other": "review"}
    assert read(upload() + caller("other")).routes["function:legacy.other"].value == "rules"


@pytest.mark.parametrize("listed, passes", [
    ("TRIGGER k", False), ("PROCEDURE k", False), ("PACKAGE k", False), ("FUNCTION k", True), ("k", True), ("function legacy.k", True),
    ("TRIGGER k, FUNCTION k", True)])
def test_accessible_by_compares_the_kind_of_unit(listed, passes):
    routes = read(upload(options=f" ACCESSIBLE BY ({listed})") + caller("k")).routes
    assert (routes["function:legacy.k"].value == "rules") is passes


@pytest.mark.parametrize("listed, passes", [("PACKAGE z", True), ("z", True), ("FUNCTION z", False), ("FUNCTION m", False)])
def test_accessible_by_lists_a_package_not_its_routines(listed, passes):
    other = ("CREATE PACKAGE z AS FUNCTION m RETURN NUMBER; END;\n/\nCREATE PACKAGE BODY z AS\n"
             "  FUNCTION m RETURN NUMBER IS BEGIN RETURN p.f(1); END m;\nEND;\n/\n")
    routes = read(upload(options=f" ACCESSIBLE BY ({listed})") + other).routes
    assert (routes["function:legacy.z.m"].value == "rules") is passes


@pytest.mark.parametrize("options", [" NOSUCH", " AUTHID NOBODY", " AUTHID", " ACCESSIBLE BY ()", " DEFAULT COLLATION BINARY_CI"])
@pytest.mark.parametrize("user, object_id", [
    ("CREATE FUNCTION u RETURN NUMBER IS BEGIN RETURN p.c; END u;\n/\n", "function:legacy.u"),
    ('CREATE FUNCTION u RETURN NUMBER IS BEGIN RETURN "P" . c; END u;\n/\n', "function:legacy.u"),
    ("CREATE FUNCTION u RETURN NUMBER IS BEGIN RETURN legacy.p.c; END u;\n/\n", "function:legacy.u"),
    ("CREATE FUNCTION u RETURN NUMBER IS v p.c%TYPE; BEGIN RETURN v; END u;\n/\n", "function:legacy.u"),
    ("CREATE VIEW u AS SELECT p.f(1) x FROM dual;\n", "view:legacy.u"),
    ("CREATE PACKAGE u AS FUNCTION m RETURN NUMBER; END;\n/\nCREATE PACKAGE BODY u AS\n"
     "  FUNCTION m RETURN NUMBER IS BEGIN RETURN p.c; END m;\nEND;\n/\n", "function:legacy.u.m")])
def test_a_bad_option_stops_every_user_of_the_package(options, user, object_id):
    """A package of constants has no routine to stop, and its constant was put into the user's code."""
    package = f"CREATE PACKAGE p{options} AS c CONSTANT NUMBER := 1; FUNCTION f (a NUMBER) RETURN NUMBER; END;\n/\n"
    assert read(package + user).routes[object_id].value == "review"


def test_a_header_that_cannot_be_read_refuses_the_upload_cleanly():
    with pytest.raises(MigrationInputError):
        read("CREATE PACKAGE p;\n/\n")


def test_a_whole_run_of_a_package_with_options():
    ends = statuses(run({"p.sql": upload("CREATE EDITIONABLE PACKAGE", options=" AUTHID DEFINER")}))
    assert ends == {"package:legacy.p": "not_converted", F: "passed"}


@pytest.mark.parametrize("options", ["", " AUTHID CURRENT_USER", " NOSUCH"])
@pytest.mark.parametrize("spec, body", [
    ("CREATE PACKAGE IF NOT EXISTS", "CREATE PACKAGE BODY"), ("CREATE PACKAGE", "CREATE PACKAGE BODY IF NOT EXISTS"),
    ("CREATE EDITIONABLE PACKAGE IF NOT EXISTS", "CREATE PACKAGE BODY IF NOT EXISTS"),
    ("create or replace package /* 23ai */ if\nnot -- x\n exists", "CREATE PACKAGE BODY"), ("CREATE PACKAGE IF NOT EXISTS", None)])
@pytest.mark.parametrize("name", ["p", '"P"', "legacy.p"])
def test_if_not_exists_refuses_the_upload(spec, body, name, options):
    """Specification and body forms: every object of the upload stops with it, the package's routines too."""
    text = f"{spec} {name}{options} AS\n  g NUMBER := 1;\n  FUNCTION f RETURN NUMBER;\nEND p;\n/\n"
    if body:
        text += f"{body} {name} AS\n  FUNCTION f RETURN NUMBER IS\n  BEGIN\n    RETURN g;\n  END f;\nEND p;\n/\n"
    with pytest.raises(MigrationInputError, match="IF NOT EXISTS"):
        read(text)


@pytest.mark.parametrize("package", [
    upload().replace("CREATE PACKAGE p", "CREATE PACKAGE IF NOT EXISTS p"),
    upload().replace("PACKAGE BODY", "PACKAGE BODY IF NOT EXISTS")])
def test_if_not_exists_stops_the_callers_in_other_files_too(package):
    caller = "CREATE FUNCTION u RETURN NUMBER IS\nBEGIN\n  RETURN p.f(1);\nEND;\n/\n"
    assert "IF NOT EXISTS" in package
    with pytest.raises(MigrationInputError, match="IF NOT EXISTS"):
        analyse([SourceFile.of("p.sql", package), SourceFile.of("u.sql", caller)])


@pytest.mark.parametrize("text", [
    "-- CREATE PACKAGE IF NOT EXISTS p\n", "/* CREATE PACKAGE BODY IF NOT EXISTS p AS */\n",
    "CREATE PROCEDURE z IS\nBEGIN\n  DBMS_OUTPUT.PUT_LINE('CREATE PACKAGE IF NOT EXISTS p AS');\nEND z;\n/\n"])
def test_if_not_exists_in_a_comment_or_string_refuses_nothing(text):
    assert read(text + upload()).routes[F].value == "rules"
