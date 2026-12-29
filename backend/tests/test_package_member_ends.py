"""A package routine is found however its END is written, and never left out silently.

On 233623f a routine counted only when ``END <name>;`` stood on its own line. One closed by a plain
``END;``, or written on one line, vanished with no finding, and its callers were deployed."""

import time

import pytest

from app.contracts import MigrationInputError, SourceFile
from app.orchestration.demo_engine import run_demo_migration
from app.parsers.oracle_parser import extract_package_members, parse_sources_detailed
from tests.target_pg import ADMIN_URL, scratch_db  # noqa: F401 - fixture

HEAD = "CREATE OR REPLACE PACKAGE BODY q AS\n"


def members(body: str, tail: str = "\nEND q;") -> dict[str, str]:
    return {m["name"]: m["source"] for m in extract_package_members(HEAD + body + tail)}


@pytest.mark.parametrize("routine", [
    "FUNCTION one RETURN NUMBER IS\nBEGIN\n  RETURN 1;\nEND;",
    "FUNCTION one RETURN NUMBER IS BEGIN RETURN 1; END one;",
    "FUNCTION one RETURN NUMBER IS BEGIN RETURN 1; END;",
    "FUNCTION one RETURN NUMBER IS\nBEGIN\n  RETURN 1; END one;",
    "FUNCTION one RETURN NUMBER IS\nBEGIN\n  RETURN 1;\nEND\none\n;",
    'FUNCTION one RETURN NUMBER IS BEGIN RETURN 1; END "ONE";',
    "FUNCTION one(p IN NUMBER DEFAULT 1) RETURN NUMBER DETERMINISTIC AS v NUMBER := CASE WHEN p = 1 THEN 1 END;"
    " BEGIN RETURN v; END;",
    "FUNCTION one RETURN NUMBER IS BEGIN IF 1 = 1 THEN LOOP EXIT; END LOOP; END IF; CASE 1 WHEN 1 THEN NULL; END CASE;"
    " RETURN CASE WHEN 1 = 1 THEN 1 ELSE 2 END; EXCEPTION WHEN OTHERS THEN RETURN 0; END;",
    "FUNCTION one RETURN NUMBER IS BEGIN DECLARE x NUMBER; BEGIN x := 1; END; RETURN 1; END;",
    "FUNCTION one RETURN VARCHAR2 IS BEGIN RETURN 'END one; BEGIN' || q'[END; it's]'; END;",
    "FUNCTION one RETURN NUMBER IS LANGUAGE JAVA NAME 'A.one() return int';",
])
def test_a_routine_is_found_and_ends_where_its_block_ends(routine):
    after = "\nPROCEDURE two IS BEGIN NULL; END;"
    assert members(routine + after) == {"one": routine, "two": "PROCEDURE two IS BEGIN NULL; END;"}


def test_declarations_forward_declarations_and_initialisation_are_not_routines():
    body = ("TYPE t IS RECORD (a NUMBER, b NUMBER); g NUMBER := 1; CURSOR c IS SELECT 1 x FROM dual;\n"
            "FUNCTION one RETURN NUMBER;\n"
            "FUNCTION one RETURN NUMBER IS BEGIN RETURN g; END;\n"
            "BEGIN g := 2;")
    assert members(body) == {"one": "FUNCTION one RETURN NUMBER IS BEGIN RETURN g; END;"}


def test_a_local_routine_belongs_to_the_routine_that_declares_it():
    outer = ("FUNCTION outer1 RETURN NUMBER IS\n  FUNCTION inner1 RETURN NUMBER IS\n  BEGIN\n    RETURN 1;\n"
             "  END inner1;\nBEGIN\n  RETURN inner1;\nEND outer1;")
    assert members(outer) == {"outer1": outer}


def test_every_routine_has_its_own_line_and_the_sibling_depends_on_it():
    result = parse_sources_detailed({"q.sql": (
        "CREATE OR REPLACE PACKAGE q AS\n  FUNCTION one RETURN NUMBER;\n  FUNCTION two RETURN NUMBER;\nEND q;\n/\n"
        + HEAD + "  FUNCTION one RETURN NUMBER IS\n  BEGIN\n    RETURN 1;\n  END;\n"
        "  FUNCTION two RETURN NUMBER IS BEGIN RETURN one; END;\nEND q;\n/\n")})
    by_id = {o.object_id: o for o in result.objects}
    assert set(by_id) == {"package:legacy.q", "function:legacy.q.one", "function:legacy.q.two"}
    assert "function:legacy.q.one" in by_id["function:legacy.q.two"].depends_on
    assert result.locations["function:legacy.q.one"].line == 7
    assert result.locations["function:legacy.q.two"].line == 11


@pytest.mark.parametrize("routine, why", [
    ("FUNCTION one RETURN NUMBER IS BEGIN RETURN 1; END other;", "something other than its name"),
    ("FUNCTION one RETURN NUMBER IS BEGIN IF 1 = 1 THEN RETURN 1; END;", "no matching END|something other"),
    ("FUNCTION one RETURN NUMBER IS v NUMBER;", "no BEGIN"),
])
def test_a_routine_whose_end_cannot_be_found_refuses_the_upload_and_says_where(routine, why):
    with pytest.raises(MigrationInputError, match=rf"(?s)^q\.sql line 2: .*function one.*package q.*(?:{why})"):
        parse_sources_detailed({"q.sql": HEAD + routine + "\nEND q;\n/\n"})


def test_reading_many_and_deeply_nested_routines_stays_linear():
    many = "\n".join(f"PROCEDURE p{i} IS BEGIN IF 1 = 1 THEN NULL; END IF; END;" for i in range(8000))
    started = time.perf_counter()
    assert len(members(many)) == 8000
    assert time.perf_counter() - started < 15
    deep = "".join(f"PROCEDURE p{i} IS " for i in range(3000))
    with pytest.raises(ValueError, match="nested more than"):
        members(deep)


def test_db_routines_with_a_plain_end_reach_the_run(scratch_db):  # noqa: F811
    source = ("CREATE OR REPLACE PACKAGE q AS\n  FUNCTION one RETURN NUMBER;\n  FUNCTION two RETURN NUMBER;\nEND q;\n/\n"
              + HEAD + "  FUNCTION one RETURN NUMBER IS\n  BEGIN\n    RETURN 1;\n  END;\n"
              "  FUNCTION two RETURN NUMBER IS BEGIN RETURN one; END;\nEND q;\n/\n")
    run = run_demo_migration([SourceFile.of("q.sql", source)], admin_url=ADMIN_URL, pv_env="development",
                             run_id="pv-" + "0" * 32)
    statuses = {o.object_id: o.status.value for o in run.objects}
    assert {"function:legacy.q.one", "function:legacy.q.two"} <= set(statuses)
    assert not {s for i, s in statuses.items() if i.startswith("function:")} & {"passed", "error"}   # no test ran
