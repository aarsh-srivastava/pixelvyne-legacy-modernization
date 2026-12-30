"""The corrective PR for the schema-aware batch (review of #49-#52, 17 Dec).

F1  a quoted, case-sensitive schema ("Legacy") is never its upper-case look-alike (LEGACY);
F2  parameterless functions called without brackets in views, with the same shadowing rules;
F3  the developer scripts watch and sample tables by schema-qualified key;
D1  --schema-map FILE for the command-line scripts (default unchanged);
D2  a readiness warning when no object is in the upload schema;
D3  invoker-rights routines go to review when several schemas are in play;
    synonyms are not followed, and a schema that is also a package is not guessed.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app.contracts import SourceFile
from app.migration.features import INVOKER_RIGHTS, Handling, detect_features
from app.migration.plsql_translator import build_contexts, translate_plsql, translate_type
from app.migration.sql_translator import translate_sql
from app.parsers.oracle_parser import AmbiguousSchemaError, parse_sources_detailed
from app.schema.active import schema_map_in_use
from app.schema.schema_map import SchemaMapError, quoted_lookalike, target_for, validate_schema_map

ROOT = Path(__file__).resolve().parents[2]
MAP = {"legacy": "public", "hr": "hr_target"}


def analysed(files: dict[str, str], schema_map=MAP):
    from app.orchestration.oracle_dialect import ORACLE
    from app.orchestration.pipeline import analyse

    with schema_map_in_use(schema_map):
        return analyse([SourceFile.of(n, t) for n, t in files.items()], ORACLE)


def findings_for(analysis, object_id: str) -> list[tuple[str, str]]:
    return [(f.code.value, f.detail) for f in analysis.readiness.findings if f.object_id == object_id]


# ================================================================== F1 quoted schema identity

@pytest.mark.parametrize("written, lookalike", [
    ('"Legacy"', True), ('"legacy"', True), ('"Hr"', True), ('"a b"', True),
    ('"LEGACY"', False), ("LEGACY", False), ("legacy", False), ("Legacy", False), ('"HR$1"', False),
])
def test_which_spellings_are_a_different_schema_to_oracle(written, lookalike):
    assert quoted_lookalike(written) is lookalike


def test_the_map_never_gives_a_quoted_lookalike_its_upper_case_twins_target():
    schema_map = validate_schema_map(MAP)
    assert target_for(schema_map, "LEGACY") == target_for(schema_map, '"LEGACY"') == "public"
    assert target_for(schema_map, "Legacy") == "public"                       # unquoted: folds to LEGACY
    assert target_for(schema_map, '"Legacy"') is None and target_for(schema_map, '"legacy"') is None
    assert target_for(schema_map, '"Hr"') is None


def test_a_quoted_lookalike_cannot_be_a_map_key():
    with pytest.raises(SchemaMapError) as refused:
        validate_schema_map({"legacy": "public", '"Hr"': "hr_target"})
    assert refused.value.problems == [
        '"Hr" is a quoted, case-sensitive Oracle schema name: Oracle keeps it apart from HR, and PixelVyne cannot '
        "tell the two apart, so it cannot be mapped. Use the unquoted name for the schema Oracle calls HR."]


@pytest.mark.parametrize("oracle", [
    'SELECT x FROM "Legacy".t',
    'SELECT x FROM "legacy".t',
    'SELECT t.x FROM legacy.t t JOIN "Hr".emp e ON e.id = t.id',
    'SELECT "Legacy".s.NEXTVAL FROM dual',
    'SELECT "Hr".emp.salary FROM hr.emp',
    'SELECT "Legacy".calc(1) FROM dual',
    'INSERT INTO "Legacy".t (x) VALUES (1)',
    'UPDATE "Hr".emp SET salary = 1',
])
def test_the_translator_never_maps_a_quoted_lookalike(oracle):
    result = translate_sql(oracle, schema_map=MAP, known_functions={"calc"})
    assert not result.successful
    assert any("a quoted, case-sensitive name, which Oracle keeps apart from" in p
               for p in result.unsupported_features), result.unsupported_features


@pytest.mark.parametrize("oracle, postgres", [
    ('SELECT x FROM "LEGACY".t', "SELECT x FROM public.t"),
    ('SELECT x FROM "HR".emp', "SELECT x FROM hr_target.emp"),
    ("SELECT x FROM Legacy.t", "SELECT x FROM public.t"),
    ('SELECT "LEGACY"."EmpSeq".NEXTVAL FROM dual', "SELECT NEXTVAL('public.\"EmpSeq\"')"),
])
def test_the_upper_case_spellings_of_a_mapped_schema_still_map(oracle, postgres):
    result = translate_sql(oracle, schema_map=MAP)
    assert result.successful and result.target_sql == postgres


def test_anchored_types_and_plsql_bodies_never_map_a_quoted_lookalike():
    with schema_map_in_use(MAP):
        assert translate_type('"HR".emp.salary%TYPE', {"hr.emp.salary": "NUMBER"})[0] == "hr_target.emp.salary%TYPE"
        with pytest.raises(ValueError, match='"Hr": a quoted, case-sensitive name'):
            translate_type('"Hr".emp.salary%TYPE')
        body = translate_plsql(
            'CREATE OR REPLACE PROCEDURE p AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM "Legacy".t; END;',
            kind="procedure", name="p")
    assert any('"Legacy"' in p for p in body.unsupported)


QUOTED = {"a.sql": """CREATE TABLE t (x NUMBER);
CREATE OR REPLACE FUNCTION quoted_mixed RETURN NUMBER AS v NUMBER; BEGIN SELECT x INTO v FROM "Legacy".t; RETURN v; END;
/
CREATE OR REPLACE FUNCTION quoted_upper RETURN NUMBER AS v NUMBER; BEGIN SELECT x INTO v FROM "LEGACY".t; RETURN v; END;
/
CREATE OR REPLACE FUNCTION quoted_hr RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM "Hr".emp; RETURN v; END;
/
CREATE OR REPLACE FUNCTION real_gap RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM nothing_here; RETURN v; END;
/
"""}


def test_readiness_names_the_identity_problem_and_stops_the_object():
    analysis = analysed(QUOTED)
    assert findings_for(analysis, "function:legacy.quoted_mixed") == [(
        "EXTERNAL_REFERENCE",
        'requires a decision: refers to "Legacy".t, in Oracle schema "Legacy": a quoted, case-sensitive name, which '
        "Oracle keeps apart from LEGACY. PixelVyne cannot tell the two apart, so it never maps one to the other")]
    assert "Oracle keeps apart from HR" in findings_for(analysis, "function:legacy.quoted_hr")[0][1]
    assert findings_for(analysis, "function:legacy.quoted_upper") == []          # "LEGACY".t is legacy.t
    assert findings_for(analysis, "function:legacy.real_gap") == [               # a real gap keeps its message
        ("UNRESOLVED_REFERENCE", "refers to legacy.nothing_here, which is in no uploaded file")]
    stopped = {o.object_id for o in analysis.readiness.objects if not o.can_proceed}
    assert stopped == {"function:legacy.quoted_mixed", "function:legacy.quoted_hr", "function:legacy.real_gap"}


def test_creating_in_a_quoted_lookalike_schema_is_still_refused():
    with pytest.raises(AmbiguousSchemaError):
        parse_sources_detailed({"a.sql": 'CREATE TABLE t (x NUMBER);\nCREATE TABLE "Legacy".u (x NUMBER);\n'})


# ================================================================== F2 views

VIEWS = {"t.sql": "CREATE TABLE t (id NUMBER PRIMARY KEY, bonus NUMBER);\n", "a.sql": """
CREATE OR REPLACE FUNCTION cnt RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM t; RETURN v; END;
/
CREATE OR REPLACE FUNCTION bonus RETURN NUMBER AS BEGIN RETURN 3; END;
/
CREATE OR REPLACE FUNCTION total RETURN NUMBER AS BEGIN RETURN 9; END;
/
CREATE OR REPLACE FUNCTION scaled(p NUMBER) RETURN NUMBER AS BEGIN RETURN p * 2; END;
/
CREATE OR REPLACE VIEW v_call AS SELECT id, cnt AS how_many FROM t;
CREATE OR REPLACE VIEW v_column AS SELECT id, bonus FROM t;
CREATE OR REPLACE VIEW v_alias AS SELECT x FROM (SELECT 1 AS cnt, 2 AS x FROM t) ORDER BY cnt;
CREATE OR REPLACE VIEW v_total (id, total) AS SELECT id, bonus FROM t;
CREATE OR REPLACE VIEW v_reads AS SELECT id, total FROM v_total;
CREATE OR REPLACE FUNCTION reads_view RETURN NUMBER AS v NUMBER; BEGIN SELECT SUM(total) INTO v FROM v_total; RETURN v; END;
/
CREATE OR REPLACE FUNCTION two_statements RETURN NUMBER AS v NUMBER; BEGIN
  SELECT 1 AS cnt INTO v FROM t; v := v + cnt; RETURN v; END;
/
"""}


@pytest.fixture(scope="module")
def views():
    parsed = parse_sources_detailed(VIEWS)
    return {o.name: o for o in parsed.objects}, build_contexts(parsed.objects)


def _view(views, name: str) -> str:
    from app.migration.converter import _translate_view

    objects, contexts = views
    result = _translate_view(objects[name], contexts[objects[name].object_id])
    assert not result.unsupported, result.unsupported
    return result.code


def test_a_view_calls_a_parameterless_function_written_without_brackets(views):
    assert _view(views, "v_call") == "CREATE OR REPLACE VIEW v_call AS SELECT id, CNT() AS how_many FROM t;\n"
    objects, _ = views
    assert "function:legacy.cnt" in objects["v_call"].depends_on


def test_in_a_view_columns_aliases_and_view_columns_win_over_a_function(views):
    assert "SELECT id, bonus FROM t" in _view(views, "v_column")                        # a table column
    assert "ORDER BY cnt" in _view(views, "v_alias") and "CNT()" not in _view(views, "v_alias")   # an alias
    assert "SELECT id, total FROM v_total" in _view(views, "v_reads")                  # another view's column
    objects, _ = views
    assert objects["v_column"].depends_on == ["table:legacy.t"]
    assert objects["v_alias"].depends_on == ["table:legacy.t"]
    assert objects["v_reads"].depends_on == ["view:legacy.v_total"]


def test_routines_reading_a_views_column_do_not_call_the_function(views):
    objects, contexts = views
    obj = objects["reads_view"]
    code = translate_plsql(obj.source_code, kind="function", name="reads_view", context=contexts[obj.object_id]).code
    assert "SUM(total)" in code and "TOTAL()" not in code
    assert obj.depends_on == ["view:legacy.v_total"]


def test_an_alias_hides_a_function_only_in_its_own_statement(views):
    objects, contexts = views
    obj = objects["two_statements"]
    code = translate_plsql(obj.source_code, kind="function", name="two_statements",
                           context=contexts[obj.object_id]).code
    assert "v := v + CNT();" in code
    assert "function:legacy.cnt" in obj.depends_on


def test_functions_with_parameters_are_never_called_bare(views):
    _, contexts = views
    assert "scaled" not in next(iter(contexts.values())).bare_functions


# ================================================================== F3 and D1 the scripts

MULTI = ROOT / "samples" / "multi_schema" / "oracle"


def _script(name: str):
    spec = importlib.util.spec_from_file_location(f"corrections_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    return module


class _Cursor:
    def __init__(self, log: list):
        self.log = log

    def execute(self, sql, **binds):
        self.log.append(" ".join(sql.split()))

    def fetchone(self):
        return (1,)          # the disposable-copy marker is there; any sampled row is (1,)

    def fetchall(self):
        return []


class _Conn:
    def __init__(self):
        self.log, self.call_timeout, self.version, self.thin = [], 0, "23.0", True

    def cursor(self):
        return _Cursor(self.log)

    def rollback(self):
        pass

    def close(self):
        pass


class _Stop(Exception):
    pass


TWIN_TABLES = {
    "hr.sql": "CREATE TABLE hr.employees (emp_id NUMBER(6) PRIMARY KEY, salary NUMBER(10,2));\n",
    "legacy.sql": "CREATE TABLE employees (emp_id NUMBER(6) PRIMARY KEY, full_name VARCHAR2(60));\n",
    "code.sql": """CREATE OR REPLACE FUNCTION hr_salary(p_emp IN NUMBER) RETURN NUMBER AS v NUMBER;
BEGIN SELECT salary INTO v FROM hr.employees WHERE emp_id = p_emp; RETURN v; END;
/
CREATE OR REPLACE FUNCTION local_name(p_emp IN NUMBER) RETURN VARCHAR2 AS v VARCHAR2(60);
BEGIN SELECT full_name INTO v FROM employees WHERE emp_id = p_emp; RETURN v; END;
/
""",
}


def _record(monkeypatch, tmp_path, schema_map: dict | None, folder: Path = MULTI):
    import oracledb

    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")
    m = _script("record_generic")
    conn = _Conn()
    monkeypatch.setattr(oracledb, "connect", lambda **_kw: conn)
    seen = {}

    def stop(objects, columns, data, **_kw):          # after sampling: what was read, and from where
        seen["data"], seen["objects"] = data, {o.object_id for o in objects}
        seen["watched"] = m.watched_tables(objects)
        raise _Stop

    monkeypatch.setattr(m.generic, "generate", stop)
    argv = [str(folder), "-o", str(tmp_path / "out.json")]
    if schema_map is not None:
        (tmp_path / "map.json").write_text(json.dumps(schema_map), encoding="utf-8")
        argv += ["--schema-map", str(tmp_path / "map.json")]
    with pytest.raises(_Stop):
        m.main(argv)
    return conn.log, seen


def test_record_generic_samples_each_employees_table_in_its_own_schema(monkeypatch, tmp_path):
    folder = tmp_path / "twins"
    folder.mkdir()
    for name, text in TWIN_TABLES.items():
        (folder / name).write_text(text, encoding="utf-8")
    log, seen = _record(monkeypatch, tmp_path, MAP, folder)
    reads = [q for q in log if q.startswith("SELECT DISTINCT emp_id")]
    # hr_salary's key is HR's employees.emp_id, local_name's LEGACY's: one sample each, never mixed.
    assert sorted({q.split(" FROM ")[1].split(" ")[0] for q in reads}) == ["EMPLOYEES", "HR.EMPLOYEES"], reads
    assert set(seen["data"].values) == {"employees.emp_id", "hr.employees.emp_id"}
    assert not any("PUBLIC." in q.upper() for q in log)                 # Oracle is never asked for public.x
    assert seen["watched"] == ["employees", "hr.employees"]


def test_record_generic_reads_the_scenarios_hr_tables_from_hr(monkeypatch, tmp_path):
    log, seen = _record(monkeypatch, tmp_path, MAP)
    reads = [q for q in log if q.startswith("SELECT DISTINCT")]
    assert reads and all(" FROM HR.DEPARTMENTS " in f" {q} " for q in reads), reads
    assert seen["watched"] == ["employees", "hr.departments", "hr.employees", "payroll"]    # FINANCE not watched


def test_record_generic_without_a_map_keeps_the_single_schema_default(monkeypatch, tmp_path):
    folder = tmp_path / "twins"
    folder.mkdir()
    for name, text in TWIN_TABLES.items():
        (folder / name).write_text(text, encoding="utf-8")
    _, seen = _record(monkeypatch, tmp_path, None, folder)
    assert seen["watched"] == ["employees"]                   # only the upload schema is mapped by default


def test_record_generic_skips_routines_using_a_table_that_cannot_be_migrated(monkeypatch, tmp_path, capsys):
    """Without a map, legacy.employees references HR, which is unmapped: it is not watched, so an answer
    recorded for a routine using it would silently miss its row changes (28 Dec)."""
    _, seen = _record(monkeypatch, tmp_path, None)
    assert seen["watched"] == []
    assert "function:legacy.local_count" not in seen["objects"]
    out = capsys.readouterr().out
    assert "Not recorded: function:legacy.local_count uses table:legacy.employees" in out
    assert "hr.employees, in Oracle schema hr, which is not in the project's schema map" in out


def test_record_generic_skips_what_reaches_a_table_that_cannot_be_migrated(monkeypatch, tmp_path, capsys):
    """The run blocks these too, so their answers could never be used (review of PR 58, finding 7): a caller of
    a routine using emp, what fires a trigger writing it, a %ROWTYPE and a delete that cascades to it."""
    folder = tmp_path / "indirect"
    folder.mkdir()
    (folder / "1.sql").write_text(
        "CREATE TABLE lone (id NUMBER(4) PRIMARY KEY);\nCREATE TABLE logs (id NUMBER(4) PRIMARY KEY);\n"
        "CREATE TABLE emp (id NUMBER(4) PRIMARY KEY, x XMLTYPE, l NUMBER(4) REFERENCES lone (id) ON DELETE CASCADE);\n",
        encoding="utf-8")
    bodies = {"uses": ("n NUMBER;", "SELECT COUNT(*) INTO n FROM emp;"), "calls": ("n NUMBER;", "n := uses();"),
              "fires": ("", "INSERT INTO logs (id) VALUES (1);"), "typed": ("n emp%ROWTYPE;", "NULL;"),
              "purges": ("", "DELETE FROM lone;"), "fine": ("n NUMBER;", "SELECT COUNT(*) INTO n FROM logs;")}
    (folder / "2.sql").write_text(
        "CREATE OR REPLACE TRIGGER trg AFTER INSERT ON logs FOR EACH ROW BEGIN INSERT INTO emp (id) VALUES (:NEW.id); "
        "END;\n/\n" + "".join(f"CREATE OR REPLACE FUNCTION {name} RETURN NUMBER AS {declare} BEGIN {body} RETURN 0; "
                              "END;\n/\n" for name, (declare, body) in bodies.items()), encoding="utf-8")
    import oracledb

    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")
    m = _script("record_generic")
    monkeypatch.setattr(oracledb, "connect", lambda **_kw: _Conn())
    seen = {}

    def stop(objects, columns, data, **_kw):
        seen["routines"] = {o.name for o in objects if o.type.value == "function"}
        raise _Stop

    monkeypatch.setattr(m.generic, "generate", stop)
    with pytest.raises(_Stop):
        m.main([str(folder), "-o", str(tmp_path / "out.json")])
    assert seen["routines"] == {"fine"}
    out = capsys.readouterr().out
    assert "Not recorded: function:legacy.calls uses table:legacy.emp (through function:legacy.uses)" in out


def test_record_generic_refuses_a_bad_map_before_connecting(monkeypatch, tmp_path, capsys):
    import oracledb

    m = _script("record_generic")
    monkeypatch.setattr(oracledb, "connect", lambda **_kw: pytest.fail("connected with a refused map"))
    (tmp_path / "map.json").write_text(json.dumps({"hr": "hr_target"}), encoding="utf-8")
    assert m.main([str(MULTI), "--schema-map", str(tmp_path / "map.json")]) == 2
    assert "was refused: The upload schema legacy must be in the map" in capsys.readouterr().out


def test_load_schema_map(tmp_path):
    from app.schema.cli import SchemaMapFileError, load_schema_map

    assert load_schema_map(None) == {"legacy": "public"}
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"LEGACY": "public", "HR": "hr_target"}), encoding="utf-8")
    assert load_schema_map(good) == MAP
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(SchemaMapFileError, match="is not valid JSON"):
        load_schema_map(bad)
    with pytest.raises(SchemaMapFileError, match="cannot be read"):
        load_schema_map(tmp_path / "missing.json")


def test_migrate_refuses_a_bad_map_before_anything_runs(tmp_path, capsys):
    m = _script("migrate")
    (tmp_path / "map.json").write_text(json.dumps({"legacy": "public", '"Hr"': "hr_target"}), encoding="utf-8")
    assert m.main([str(MULTI), "--schema-map", str(tmp_path / "map.json")]) == m.EXIT_NOT_RUN
    out = capsys.readouterr().out
    assert "quoted, case-sensitive Oracle schema name" in out and "Nothing was run." in out


def test_no_script_or_module_lists_tables_by_bare_name():
    """Audit guard (F3): table lists are built by key (stages._tables), never by object name alone."""
    pattern = "o.name.lower() for o in objects if o.type == ObjectType.TABLE"
    offenders = [str(p.relative_to(ROOT)) for folder in (ROOT / "scripts", ROOT / "backend" / "app")
                 for p in folder.rglob("*.py") if pattern in p.read_text(encoding="utf-8")]
    assert offenders == []


# ================================================================== D2 no object in the upload schema

def test_an_upload_without_the_upload_schema_is_warned_about_not_reinterpreted():
    analysis = analysed({"hr.sql": "CREATE TABLE hr.emp (id NUMBER PRIMARY KEY);\n"
                                   "CREATE TABLE hr.dept (id NUMBER PRIMARY KEY);\n"})
    warnings = [(f.object_id, f.detail) for f in analysis.readiness.findings if f.code.value == "ANALYSIS_INCOMPLETE"]
    assert warnings == [("table:hr.dept", "no uploaded object is in the upload schema LEGACY (from ORACLE_USER); every "
                         "object is in HR. PixelVyne does not treat another schema as the upload schema: check "
                         "ORACLE_USER, or map those schemas in the project's schema map")]
    assert {o.object_id for o in analysis.objects} == {"table:hr.emp", "table:hr.dept"}       # HR stays HR


def test_a_normal_upload_has_no_such_warning():
    analysis = analysed({"a.sql": "CREATE TABLE t (id NUMBER PRIMARY KEY);\nCREATE TABLE hr.emp (id NUMBER);\n"})
    assert not [f for f in analysis.readiness.findings if "upload schema" in f.detail]


# ================================================================== D3 invoker rights

INVOKER = ("CREATE OR REPLACE FUNCTION inv RETURN NUMBER AUTHID CURRENT_USER AS v NUMBER; "
           "BEGIN SELECT COUNT(*) INTO v FROM t; RETURN v; END;")


def _invoker_findings(source: str, references: list[str], schema_map, packages=None, package=None):
    with schema_map_in_use(schema_map):
        report = detect_features(source, references=references, packages=packages, package=package)
    return [f for f in report.findings if f.feature == INVOKER_RIGHTS and f.handling is Handling.REVIEW]


def test_invoker_rights_go_to_review_when_several_schemas_are_in_play():
    assert _invoker_findings(INVOKER, ["function:legacy.inv", "table:legacy.t"], MAP)
    assert _invoker_findings(INVOKER, ["function:legacy.inv", "table:hr.t"], {"legacy": "public"})


def test_invoker_rights_in_a_single_schema_project_are_unchanged():
    assert _invoker_findings(INVOKER, ["function:legacy.inv", "table:legacy.t"], {"legacy": "public"}) == []
    plain = INVOKER.replace(" AUTHID CURRENT_USER", "")
    assert _invoker_findings(plain, ["function:legacy.inv", "table:legacy.t"], MAP) == []


def test_a_packages_invoker_rights_apply_to_its_members():
    from app.migration.features import analyze_package

    spec = ("CREATE OR REPLACE PACKAGE pay AUTHID CURRENT_USER AS\n  FUNCTION f RETURN NUMBER;\nEND pay;\n/\n"
            "CREATE OR REPLACE PACKAGE BODY pay AS\n  FUNCTION f RETURN NUMBER IS\n  BEGIN\n    RETURN 1;\n"
            "  END f;\nEND pay;\n/\n")
    member = "FUNCTION f RETURN NUMBER IS BEGIN RETURN 1; END f;"
    packages = {"pay": analyze_package(spec)}
    assert packages["pay"].invoker_rights
    assert _invoker_findings(member, ["function:legacy.pay.f"], MAP, packages, "pay")


def test_the_whole_analysis_routes_an_invoker_rights_routine_to_review():
    analysis = analysed({"a.sql": "CREATE TABLE t (id NUMBER);\n" + INVOKER + "\n/\n"})
    assert analysis.routes["function:legacy.inv"].value == "review"


# ================================================================== synonyms and schema/package clashes

NOTES = {"hr.sql": "CREATE TABLE hr.emp (id NUMBER PRIMARY KEY);\n", "a.sql": """
CREATE TABLE emp (id NUMBER PRIMARY KEY);
CREATE OR REPLACE SYNONYM staff FOR emp;
CREATE OR REPLACE PUBLIC SYNONYM everyone FOR hr.emp;
CREATE OR REPLACE PACKAGE hr AS
  FUNCTION f RETURN NUMBER;
END hr;
/
CREATE OR REPLACE PACKAGE BODY hr AS
  FUNCTION f RETURN NUMBER IS
  BEGIN
    RETURN 2;
  END f;
END hr;
/
CREATE OR REPLACE FUNCTION via_synonym RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM staff; RETURN v; END;
/
CREATE OR REPLACE FUNCTION via_public RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM everyone; RETURN v; END;
/
CREATE OR REPLACE FUNCTION clash RETURN NUMBER AS BEGIN RETURN hr.f(); END;
/
"""}


def test_synonyms_are_not_followed_and_readiness_says_so():
    analysis = analysed(NOTES)
    assert findings_for(analysis, "function:legacy.via_synonym") == [(
        "EXTERNAL_REFERENCE", "requires a decision: refers to legacy.staff, which the upload defines as a synonym "
        "for emp: synonyms are not supported, so PixelVyne does not follow it to its target")]
    assert "a synonym for hr.emp" in findings_for(analysis, "function:legacy.via_public")[0][1]
    deps = {o.object_id: o.depends_on for o in analysis.objects}
    assert deps["function:legacy.via_synonym"] == ["unresolved:legacy.staff"]      # never linked to emp


def test_a_name_that_is_both_a_schema_and_a_package_is_not_guessed():
    analysis = analysed(NOTES)
    assert findings_for(analysis, "function:legacy.clash") == [(
        "EXTERNAL_REFERENCE", "requires a decision: refers to hr.f: hr is both an uploaded schema and a package here, "
        "and which one Oracle takes is not verified, so PixelVyne does not guess")]
    result = translate_sql("SELECT hr.f() FROM dual", schema_map=MAP, known_functions={"hr.f"})
    assert not result.successful and "both a schema in the map and an uploaded package" in result.unsupported_features[0]


def test_harness_ordering_and_link_helpers_never_fold_a_quoted_lookalike():
    from app.contracts import IRObject, ObjectType
    from app.orchestration.run_order import _written
    from app.parsers.dependency_analyzer import _place
    from app.validation.table_names import check_key, key_of_reference

    assert key_of_reference('"HR".emp') == "hr.emp" and key_of_reference('"Hr".emp') == '"Hr".emp'
    with pytest.raises(ValueError, match="Unsafe table name"):
        check_key(key_of_reference('"Hr".emp'))
    obj = IRObject(object_id="procedure:legacy.p", type=ObjectType.PROCEDURE, name="p", source_file="a.sql",
                   source_code="x")
    assert _written(obj, '"Hr".emp') == ('"Hr"', "emp") and _written(obj, "HR.emp") == ("hr", "emp")
    assert _place('"Hr".emp', "legacy") == ('"Hr"', "emp") and _place("HR.EMP", "legacy") == ("hr", "emp")


# ================================================================== quoted, case-sensitive table names (17 Dec)

QUOTED_TABLE = {
    "t.sql": 'CREATE TABLE "Emp" (emp_id NUMBER PRIMARY KEY, salary NUMBER);\n'
             'CREATE TABLE "DEPT" (dept_id NUMBER PRIMARY KEY);\n'
             'CREATE SEQUENCE "EmpSeq";\n',
    "c.sql": """CREATE OR REPLACE FUNCTION pay(p_emp IN NUMBER) RETURN NUMBER AS v NUMBER;
BEGIN SELECT salary INTO v FROM "Emp" WHERE emp_id = p_emp; RETURN v; END;
/
CREATE OR REPLACE PROCEDURE raise_all AS BEGIN UPDATE "Emp" SET salary = salary + 1; END;
/
CREATE OR REPLACE FUNCTION unquoted RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM emp; RETURN v; END;
/
CREATE OR REPLACE FUNCTION next_id RETURN NUMBER AS BEGIN RETURN "EmpSeq".NEXTVAL; END;
/
CREATE OR REPLACE FUNCTION depts RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM "DEPT"; RETURN v; END;
/
""",
}


def test_quoted_case_names_are_found_and_upper_case_quoted_names_are_not():
    from app.migration.features import quoted_case_names

    objects = parse_sources_detailed(QUOTED_TABLE).objects
    assert quoted_case_names(objects) == {"table:legacy.emp": '"Emp"', "sequence:legacy.empseq": '"EmpSeq"'}


def test_the_harness_never_samples_seeds_or_watches_a_quoted_case_table():
    from app.migration.prepared_target import oracle_tables
    from app.orchestration.stages import _tables
    from app.validation.fixtures import allowed_columns
    from app.validation.generic import columns_of, key_columns, sample_columns

    objects = parse_sources_detailed(QUOTED_TABLE).objects
    pay = next(o for o in objects if o.name == "pay")
    assert list(oracle_tables([QUOTED_TABLE["t.sql"]])) == ["dept"]            # "DEPT" is DEPT: kept
    assert "emp" not in columns_of(objects) and "emp" not in allowed_columns(objects)
    assert key_columns(pay, columns_of(objects)) == {} and ("emp", "emp_id") not in sample_columns(objects)
    with schema_map_in_use({"legacy": "public"}):
        assert _tables(objects) == ["dept"]


def test_users_of_a_quoted_case_table_or_sequence_go_to_review_with_the_reason():
    analysis = analysed(QUOTED_TABLE, {"legacy": "public"})
    routes = {k: v.value for k, v in analysis.routes.items()}
    assert routes["function:legacy.pay"] == routes["procedure:legacy.raise_all"] == "review"
    assert routes["function:legacy.next_id"] == "review" and routes["function:legacy.depts"] == "rules"
    assert ("REVIEW_FEATURE", 'QUOTED_NAME: it is declared as "Emp", a quoted, case-sensitive name. PixelVyne\'s '
            "target checks, schema plans and test data fold names to lower case, so it cannot check or test this "
            "safely: quoted mixed-case names are not supported yet") in findings_for(analysis, "table:legacy.emp")
    assert findings_for(analysis, "function:legacy.unquoted") == [(
        "EXTERNAL_REFERENCE", 'requires a decision: refers to emp, but the upload declares "Emp": to Oracle a quoted, '
        "case-sensitive name and an unquoted one are different objects, so PixelVyne does not link them")]


def test_a_run_never_trusts_a_target_check_of_a_quoted_case_table():
    from app.contracts import ConversionResult, ConversionTool
    from tests.test_pipeline_engine import FakeStages, run, statuses

    class RoutingStages(FakeStages):
        def convert(self, obj, feedback=None, *, context=None, run_id=None):
            from app.migration.features import quoted_case_names

            report = detect_features(obj.source_code, references=[obj.object_id, *obj.depends_on],
                                     unsupported=quoted_case_names(objects))
            if report.handling is Handling.REVIEW:
                return ConversionResult(object_id=obj.object_id, version=1, tool=ConversionTool.SQLGLOT,
                                        target_code="", compiled_ok=False, compile_error=report.review_reason(),
                                        needs_review=True, failure_code="review_required")
            return super().convert(obj, feedback, context=context, run_id=run_id)

    objects = parse_sources_detailed(QUOTED_TABLE).objects
    stages = RoutingStages()
    with schema_map_in_use({"legacy": "public"}):
        result = run(QUOTED_TABLE, stages=stages)          # the fake migrator says every table is present
    got = statuses(result)
    assert result.status.value == "completed" and result.problems == []
    assert got["table:legacy.emp"] == "needs_human" and got["sequence:legacy.empseq"] == "needs_human"
    emp = next(o for o in result.schema_result.objects if o.object_id == "table:legacy.emp")
    assert emp.status.value == "missing" and "quoted, case-sensitive" in emp.reason
    assert got["table:legacy.dept"] == "passed" and got["function:legacy.depts"] == "passed"
    for user in ("function:legacy.pay", "procedure:legacy.raise_all", "function:legacy.next_id"):
        assert got[user] == "not_converted", (user, got[user])
    assert {"function:legacy.pay", "procedure:legacy.raise_all"}.isdisjoint(stages.converted)


def test_record_generic_skips_routines_using_a_quoted_case_table(monkeypatch, tmp_path, capsys):
    folder = tmp_path / "quoted"
    folder.mkdir()
    for name, text in QUOTED_TABLE.items():
        (folder / name).write_text(text, encoding="utf-8")
    import oracledb

    monkeypatch.setenv("PV_ORACLE_NON_PRODUCTION", "true")
    m = _script("record_generic")
    conn = _Conn()
    monkeypatch.setattr(oracledb, "connect", lambda **_kw: conn)
    seen = {}

    def stop(objects, columns, data, **_kw):
        seen["objects"] = {o.object_id for o in objects}
        raise _Stop

    monkeypatch.setattr(m.generic, "generate", stop)
    with pytest.raises(_Stop):
        m.main([str(folder), "-o", str(tmp_path / "out.json")])
    assert {"function:legacy.pay", "procedure:legacy.raise_all", "function:legacy.next_id"}.isdisjoint(seen["objects"])
    assert "function:legacy.depts" in seen["objects"]
    out = capsys.readouterr().out
    assert 'Not recorded: function:legacy.pay uses table:legacy.emp, declared as "Emp"' in out
    assert not any('"Emp"' in q or " EMP " in f" {q} " for q in conn.log)       # never read as EMP


# ================================================================== the CLI scripts and --schema-map

def _no_database(monkeypatch):
    import oracledb
    import psycopg

    monkeypatch.setattr(oracledb, "connect", lambda *a, **k: pytest.fail("connected to Oracle"))
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: pytest.fail("connected to PostgreSQL"))


def test_migrate_uses_the_default_map_or_the_files_and_refuses_before_any_connection(monkeypatch, tmp_path, capsys):
    from app.schema.active import active_schema_map

    m = _script("migrate")
    _no_database(monkeypatch)
    monkeypatch.setattr(m, "environment", lambda *a, **k: pytest.fail("read the target environment"))
    (tmp_path / "bad.json").write_text("[1]", encoding="utf-8")
    assert m.main([str(MULTI), "--schema-map", str(tmp_path / "bad.json")]) == m.EXIT_NOT_RUN
    assert "Nothing was run." in capsys.readouterr().out
    seen = []
    monkeypatch.setattr(m, "_migrate", lambda args, dialect: seen.append(active_schema_map()) or 0)
    (tmp_path / "good.json").write_text(json.dumps(MAP), encoding="utf-8")
    assert m.main([str(MULTI)]) == 0 and m.main([str(MULTI), "--schema-map", str(tmp_path / "good.json")]) == 0
    assert seen == [{"legacy": "public"}, MAP]
    assert active_schema_map() == {"legacy": "public"}                     # nothing left in force afterwards


@pytest.mark.parametrize("script", ["run_repair", "run_edge_cases"])
def test_sample_only_scripts_refuse_the_option_rather_than_ignore_it(script, monkeypatch, capsys):
    m = _script(script)
    _no_database(monkeypatch)
    monkeypatch.setattr(sys, "argv", [f"{script}.py", "all", "--schema-map", "x.json"])
    with pytest.raises(SystemExit) as stopped:
        m.main() if script == "run_repair" else m.main(["all", "--schema-map", "x.json"])
    assert stopped.value.code == 2 and "unrecognized arguments: --schema-map" in capsys.readouterr().err


def test_run_validation_refuses_extra_arguments(monkeypatch, capsys):
    m = _script("run_validation")
    _no_database(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["run_validation.py", "all", "--schema-map", "x.json"])
    assert m.main() == 2


def test_the_sample_only_scripts_watch_the_samples_tables_by_key():
    from app.orchestration.stages import _tables

    sample = {p.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "samples" / "oracle").glob("*.sql"))}
    objects = parse_sources_detailed(sample).objects
    with schema_map_in_use({"legacy": "public"}):
        keys = _tables(objects)
    assert keys == sorted(o.name for o in objects if o.type.value == "table")   # single schema: keys = names


# ================================================================== invoker rights, single schema

def test_a_single_schema_invoker_rights_routine_is_converted_only_with_sign_off():
    from app.migration.plsql_translator import INVOKER_RIGHTS_REVIEW

    with schema_map_in_use({"legacy": "public"}):
        result = translate_plsql(INVOKER.replace("FROM t", "FROM dual"), kind="function", name="inv")
    assert result.unsupported == [] and result.review_reasons == [INVOKER_RIGHTS_REVIEW]
    definer = translate_plsql(INVOKER.replace("CURRENT_USER", "DEFINER").replace("FROM t", "FROM dual"),
                              kind="function", name="inv")
    assert definer.review_reasons == [] and any("AUTHID ignored" in w for w in definer.warnings)


def test_members_of_an_invoker_rights_package_need_the_same_sign_off():
    from app.migration.plsql_translator import INVOKER_RIGHTS_REVIEW

    parsed = parse_sources_detailed({"p.sql": (
        "CREATE OR REPLACE PACKAGE pay AUTHID CURRENT_USER AS\n  FUNCTION f RETURN NUMBER;\nEND pay;\n/\n"
        "CREATE OR REPLACE PACKAGE BODY pay AS\n  FUNCTION f RETURN NUMBER IS\n  BEGIN\n    RETURN 1;\n"
        "  END f;\nEND pay;\n/\n")})
    member = next(o for o in parsed.objects if o.object_id == "function:legacy.pay.f")
    context = build_contexts(parsed.objects)[member.object_id]
    assert context.invoker_rights
    result = translate_plsql(member.source_code, kind="function", name="f", context=context)
    assert INVOKER_RIGHTS_REVIEW in result.review_reasons


# ================================================================== final review (17 Dec): bypasses closed

def test_the_m3a_plan_never_creates_a_quoted_case_table_under_its_folded_name():
    from app.schema.ddl import plan_schema

    ddl = ('CREATE TABLE "Emp" (emp_id NUMBER PRIMARY KEY);\nCREATE SEQUENCE "EmpSeq";\n'
           'CREATE TABLE "DEPT" (id NUMBER PRIMARY KEY);\n'
           'CREATE TABLE pay (id NUMBER PRIMARY KEY, emp_id NUMBER REFERENCES "Emp");\n')
    plan = plan_schema([ddl], expected_tables=["table:legacy.emp", "table:legacy.dept", "table:legacy.pay"],
                       expected_sequences=["sequence:legacy.empseq"], schema_map={"legacy": "public"})
    assert [t.object_id for t in plan.tables] == ["table:legacy.dept"] and plan.sequences == []
    assert 'declared as "Emp"' in plan.refused["table:legacy.emp"]
    assert 'declared as "EmpSeq"' in plan.refused["sequence:legacy.empseq"]
    assert plan.refused["table:legacy.pay"] == "references a table that is not created: table:legacy.emp"
    assert not any(" public.emp " in f" {s} " or "public.empseq" in s for s in plan.statements)


def test_a_human_fix_for_a_quoted_case_object_or_its_user_is_refused():
    from types import SimpleNamespace

    from app.contracts import MigrationOptions
    from app.orchestration.human_fix import FixRefused, verify_fix
    from app.orchestration.oracle_dialect import ORACLE

    sources = [SourceFile.of(n, t) for n, t in QUOTED_TABLE.items()]
    for object_id, words in (("function:legacy.pay", 'uses table:legacy.emp, declared as "Emp"'),
                             ("table:legacy.emp", 'is table:legacy.emp, declared as "Emp"')):
        run = SimpleNamespace(run_id="r", options=MigrationOptions(), sources=sources, objects=[],
                              tickets=[SimpleNamespace(ticket_id="t1", object_id=object_id)])
        with schema_map_in_use({"legacy": "public"}):
            with pytest.raises(FixRefused, match=words):
                verify_fix(run, "t1", "CREATE FUNCTION x() ...", sources=sources, env=None,
                           engine=SimpleNamespace(dialect=ORACLE))


def test_a_single_schema_invoker_rights_routine_leaves_the_converter_needing_review():
    from tests.test_converter import FakeDeployer

    from app.migration.converter import OracleToPostgresConverter
    from app.migration.plsql_translator import INVOKER_RIGHTS_REVIEW

    objects = parse_sources_detailed({"a.sql": INVOKER.replace("FROM t", "FROM dual") + "\n/\n"}).objects
    with schema_map_in_use({"legacy": "public"}):
        result = OracleToPostgresConverter(FakeDeployer(), objects).convert(objects[0])
    assert result.needs_review and f"Needs review: {INVOKER_RIGHTS_REVIEW}" in result.warnings


psycopg_for_target = pytest.importorskip("psycopg")


def test_db_a_missing_quoted_case_table_never_stops_the_run_or_passes_by_its_folded_name():
    import uuid

    from app.migration.prepared_target import PreparedTargetSchema
    from app.migration.target_roles import ensure_roles
    from tests.target_pg import DEPLOYER_PASSWORD, RUNNER_PASSWORD, _admin_connect
    from tests.test_prepared_target import environment

    try:
        server = _admin_connect()
    except psycopg_for_target.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    name = f"pv_q_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    try:
        with _admin_connect(name) as admin:
            admin.execute("CREATE TABLE public.dept (dept_id numeric PRIMARY KEY)")
            admin.autocommit = False
            ensure_roles(admin, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
            admin.commit()
        ddl = [SourceFile.of("t.sql", 'CREATE TABLE "Emp" (emp_id NUMBER PRIMARY KEY);\n'
                                      "CREATE TABLE dept (dept_id NUMBER PRIMARY KEY);\n")]
        with schema_map_in_use({"legacy": "public"}):
            missing = PreparedTargetSchema().migrate(ddl, environment(name), expected_tables=[
                "table:legacy.emp", "table:legacy.dept"], expected_sequences=[])
            with _admin_connect(name) as admin:          # now a folded twin exists: still never "present"
                admin.execute("CREATE TABLE public.emp (emp_id numeric PRIMARY KEY)")
                admin.execute("GRANT SELECT, REFERENCES, TRIGGER ON public.emp TO pv_deployer")
                admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.emp TO pv_runner")
            twin = PreparedTargetSchema().migrate(ddl, environment(name), expected_tables=[
                "table:legacy.emp", "table:legacy.dept"], expected_sequences=[])
        for result in (missing, twin):
            got = {o.object_id: o for o in result.objects}
            assert result.problems == []
            assert got["table:legacy.emp"].status.value == "missing"
            assert 'declared as "Emp"' in got["table:legacy.emp"].reason
            assert got["table:legacy.dept"].status.value == "present"
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


# ================================================================== 21 Dec: independent validation findings

FK_TO_QUOTED = {
    "t.sql": 'CREATE TABLE "Emp" (emp_id NUMBER PRIMARY KEY);\n'
             'CREATE TABLE ok_t (id NUMBER PRIMARY KEY, emp_id NUMBER REFERENCES "Emp");\n'
             "CREATE TABLE ok_t2 (id NUMBER PRIMARY KEY, ok_id NUMBER REFERENCES ok_t);\n"
             "CREATE TABLE plain (id NUMBER PRIMARY KEY);\n",
    "v.sql": 'CREATE OR REPLACE VIEW v_emp AS SELECT emp_id FROM "Emp";\n/\n',
    "c.sql": """CREATE OR REPLACE FUNCTION f_view RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM v_emp; RETURN v; END;
/
CREATE OR REPLACE FUNCTION f_direct RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM "Emp"; RETURN v; END;
/
CREATE OR REPLACE FUNCTION f_calls RETURN NUMBER AS BEGIN RETURN f_direct(); END;
/
CREATE OR REPLACE FUNCTION f_dyn RETURN NUMBER AS v NUMBER; BEGIN EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM "Emp"' INTO v; RETURN v; END;
/
CREATE OR REPLACE FUNCTION f_plain RETURN NUMBER AS v NUMBER; BEGIN SELECT COUNT(*) INTO v FROM plain; RETURN v; END;
/
""",
}


def _fk_objects():
    with schema_map_in_use({"legacy": "public"}):
        return parse_sources_detailed(FK_TO_QUOTED).objects


def test_tables_whose_foreign_keys_lead_to_a_quoted_table_are_found_directly_or_not():
    from app.migration.features import quoted_case_names, quoted_case_referrers

    objects = _fk_objects()
    assert quoted_case_referrers(objects, quoted_case_names(objects)) == {
        "table:legacy.ok_t": "table:legacy.emp", "table:legacy.ok_t2": "table:legacy.emp"}


def test_a_table_referencing_a_quoted_table_is_missing_with_the_reason_and_never_stops_the_run():
    from app.contracts.schema_defs import ColumnDef, SchemaMigrationResult, SchemaObjectOutcome, TableDef
    from app.orchestration.pipeline import _cannot_migrate
    from app.orchestration.stages import _tables

    objects = _fk_objects()
    ids = ["table:legacy.emp", "table:legacy.ok_t", "table:legacy.ok_t2", "table:legacy.plain"]
    present = SchemaMigrationResult(mode="prepared", migrator="m", database="d", problems=[], objects=[
        SchemaObjectOutcome(object_id=i, status="present", reason="found", definition=TableDef(
            object_id=i, target_name=i.rsplit(".", 1)[1],
            columns=[ColumnDef(name="id", oracle_type="NUMBER", pg_type="numeric")])) for i in ids])
    with schema_map_in_use({"legacy": "public"}):
        result, affected = _cannot_migrate(present, objects)
        assert _tables(objects) == ["plain"]          # neither "Emp" nor its referrers are watched
    got = {o.object_id: o for o in result.objects}
    assert affected == {"table:legacy.emp", "table:legacy.ok_t", "table:legacy.ok_t2"}
    assert got["table:legacy.ok_t"].status.value == "missing"
    assert got["table:legacy.ok_t2"].reason.startswith('it references legacy.emp, which is declared as "Emp"')
    assert got["table:legacy.plain"].status.value == "present"


def test_dynamic_sql_naming_a_quoted_table_goes_to_review_with_the_reason():
    from app.migration.features import QUOTED_NAME, quoted_case_names

    objects = _fk_objects()
    dyn = next(o for o in objects if o.name == "f_dyn")
    plain = next(o for o in objects if o.name == "f_plain")
    with schema_map_in_use({"legacy": "public"}):
        quoted = quoted_case_names(objects)
        report = detect_features(dyn.source_code, references=[dyn.object_id, *dyn.depends_on], unsupported=quoted)
        clean = detect_features(plain.source_code, references=[plain.object_id], unsupported=quoted)
    found = [f for f in report.findings if f.feature == QUOTED_NAME]
    assert found and found[0].handling is Handling.REVIEW
    assert "a string in it (dynamic SQL) names legacy.emp" in found[0].detail
    assert not [f for f in clean.findings if f.feature == QUOTED_NAME]


@pytest.mark.parametrize("name, words", [
    ("f_view", "uses view:legacy.v_emp, which uses table:legacy.emp"),
    ("f_calls", "uses function:legacy.f_direct, which uses table:legacy.emp"),
    ("f_dyn", "has a string naming table:legacy.emp"),
    ("ok_t2", "uses table:legacy.ok_t, which uses table:legacy.emp"),
])
def test_a_human_fix_for_an_indirect_or_dynamic_user_of_a_quoted_name_is_refused(name, words):
    from types import SimpleNamespace

    from app.contracts import MigrationOptions
    from app.orchestration.human_fix import FixRefused, verify_fix
    from app.orchestration.oracle_dialect import ORACLE

    sources = [SourceFile.of(n, t) for n, t in FK_TO_QUOTED.items()]
    object_id = next(o.object_id for o in _fk_objects() if o.name == name)
    run = SimpleNamespace(run_id="r", options=MigrationOptions(), sources=sources, objects=[],
                          tickets=[SimpleNamespace(ticket_id="t1", object_id=object_id)])
    with schema_map_in_use({"legacy": "public"}):
        with pytest.raises(FixRefused, match=words):
            verify_fix(run, "t1", "CREATE FUNCTION x() ...", sources=sources, env=None,
                       engine=SimpleNamespace(dialect=ORACLE))


def test_a_human_fix_for_an_invoker_rights_routine_keeps_its_sign_off():
    from app.migration.postgres_deployer import DeployResult
    from app.orchestration.human_fix import HumanFix

    class Base:
        def __init__(self, objects):
            self.objects = {o.object_id: o for o in objects}
            self.deployer = SimpleDeployer()

        def target_for(self, obj):
            return "target", None

    class SimpleDeployer:
        def deploy(self, code, target):
            return DeployResult(ok=True)

    pkg = ("CREATE OR REPLACE PACKAGE pk AUTHID CURRENT_USER AS\n  FUNCTION m RETURN NUMBER;\nEND pk;\n/\n"
           "CREATE OR REPLACE PACKAGE BODY pk AS\n  FUNCTION m RETURN NUMBER IS\n  BEGIN\n    RETURN 1;\n"
           "  END m;\nEND pk;\n/\n")
    with schema_map_in_use({"legacy": "public", "hr": "hr_t"}):
        objects = parse_sources_detailed({"t.sql": "CREATE TABLE t (id NUMBER PRIMARY KEY);\n",
                                          "c.sql": INVOKER + "\n/\n", "p.sql": pkg}).objects
    by_name = {o.name: o for o in objects}
    base = Base(objects)
    for name, expected in (("inv", True), ("m", True), ("t", False)):
        result = HumanFix(base, by_name[name], "code").convert(by_name[name])
        assert result.compiled_ok and result.needs_review is expected, name


def test_the_gemini_route_says_when_invoker_rights_are_a_reason_for_review():
    from tests.test_converter_gemini import FakeDeployer as GeminiDeployer, FakeGenerate

    from app.config import settings
    from app.migration.converter import OracleToPostgresConverter
    from app.migration.llm_fallback import GeminiFallback
    from app.migration.plsql_translator import INVOKER_RIGHTS_REVIEW

    reply = json.dumps({"postgresql": "CREATE OR REPLACE FUNCTION public.{n}() RETURNS numeric LANGUAGE sql AS "
                                      "$$ SELECT 1 $$", "explanation": "e", "warnings": [], "unsupported": [],
                        "requires_human_review": False})
    old, settings.GEMINI_MODEL = settings.GEMINI_MODEL, "fake-model"
    try:
        for name, authid, expected in (("invl", " AUTHID CURRENT_USER", True), ("defl", "", False)):
            source = (f"CREATE OR REPLACE FUNCTION {name} RETURN NUMBER{authid} AS v NUMBER; BEGIN "
                      "SELECT COUNT(*) INTO v FROM t CONNECT BY PRIOR id = id; RETURN v; END;\n/\n")
            with schema_map_in_use({"legacy": "public"}):
                objects = parse_sources_detailed({"t.sql": "CREATE TABLE t (id NUMBER PRIMARY KEY);\n",
                                                  "c.sql": source}).objects
                fn = next(o for o in objects if o.name == name)
                converter = OracleToPostgresConverter(GeminiDeployer(), objects,
                                                      llm=GeminiFallback(FakeGenerate(reply.replace("{n}", name))))
                result = converter.convert(fn)
            assert result.tool.value == "gemini" and result.compiled_ok and result.needs_review, name
            assert (f"Needs review: {INVOKER_RIGHTS_REVIEW}" in result.warnings) is expected, name
    finally:
        settings.GEMINI_MODEL = old


def test_db_a_table_referencing_a_quoted_table_is_missing_and_the_rest_is_checked():
    import uuid

    from app.migration.prepared_target import PreparedTargetSchema
    from app.migration.target_roles import ensure_roles
    from tests.target_pg import DEPLOYER_PASSWORD, RUNNER_PASSWORD, _admin_connect
    from tests.test_prepared_target import environment

    try:
        server = _admin_connect()
    except psycopg_for_target.OperationalError as exc:
        pytest.skip(f"PostgreSQL for target tests not reachable ({type(exc).__name__})")
    name = f"pv_q_{uuid.uuid4().hex[:8]}"
    server.execute(f'CREATE DATABASE "{name}"')
    ddl = [SourceFile.of("t.sql", FK_TO_QUOTED["t.sql"])]
    expected = ["table:legacy.emp", "table:legacy.ok_t", "table:legacy.ok_t2", "table:legacy.plain"]
    try:
        with _admin_connect(name) as admin:
            admin.execute("CREATE TABLE public.plain (id numeric PRIMARY KEY)")
            admin.autocommit = False
            ensure_roles(admin, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
            admin.commit()
        results = []
        with schema_map_in_use({"legacy": "public"}):
            results.append(PreparedTargetSchema().migrate(ddl, environment(name), expected_tables=expected,
                                                          expected_sequences=[]))
            with _admin_connect(name) as admin:      # folded twins: still never checked or "present"
                admin.execute("CREATE TABLE public.emp (emp_id numeric PRIMARY KEY); "
                              "CREATE TABLE public.ok_t (id numeric PRIMARY KEY, emp_id numeric REFERENCES public.emp)")
                admin.execute("GRANT SELECT, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA public TO pv_deployer")
                admin.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO pv_runner")
            results.append(PreparedTargetSchema().migrate(ddl, environment(name), expected_tables=expected,
                                                          expected_sequences=[]))
        for result in results:
            got = {o.object_id: o for o in result.objects}
            assert result.problems == []
            assert got["table:legacy.ok_t"].status.value == "missing"
            assert 'it references legacy.emp, which is declared as "Emp"' in got["table:legacy.ok_t"].reason
            assert got["table:legacy.ok_t2"].status.value == "missing"
            assert got["table:legacy.plain"].status.value == "present"
    finally:
        server.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                       "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
        server.execute(f'DROP DATABASE IF EXISTS "{name}"')
        server.close()


@pytest.mark.parametrize("dynamic", [
    "EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM \"Em' || 'p\"' INTO v",
    "EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM ' || CHR(34) || 'Emp' || CHR(34) INTO v",
    "EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM ' || DBMS_ASSERT.ENQUOTE_NAME('Emp', FALSE) INTO v",
    "OPEN rc FOR 'SELECT 1 FROM dual'; CLOSE rc; v := 1",
    "v := DBMS_XMLGEN.GETXML('SELECT * FROM ' || CHR(34) || 'Emp' || CHR(34))",
    "DBMS_UTILITY.EXEC_DDL_STATEMENT(v_sql); v := 1",
    "OPEN \"Rc\" FOR v_sql; CLOSE \"Rc\"; v := 1",
])
def test_a_fix_for_any_dynamic_sql_routine_is_refused_while_quoted_names_are_uploaded(dynamic):
    # Names built at run time are not found in the strings (21 Dec recheck): any dynamic SQL is counted
    from app.orchestration.human_fix import _quoted_reach

    code = (f"CREATE OR REPLACE FUNCTION f_built RETURN NUMBER AS v NUMBER; rc SYS_REFCURSOR; BEGIN {dynamic}; "
            "RETURN v; END;\n/\nCREATE OR REPLACE FUNCTION f_caller RETURN NUMBER AS BEGIN RETURN f_built(); END;\n/\n")
    with schema_map_in_use({"legacy": "public"}):
        objects = parse_sources_detailed({**FK_TO_QUOTED, "d.sql": code}).objects
        plain_upload = parse_sources_detailed({"t.sql": "CREATE TABLE plain (id NUMBER PRIMARY KEY);\n",
                                               "d.sql": code}).objects
    reach = _quoted_reach(objects)
    assert reach["function:legacy.f_built"].startswith(("has dynamic SQL", "has a string naming table:legacy.emp"))
    assert reach["function:legacy.f_caller"].startswith("uses function:legacy.f_built, which has ")
    assert "function:legacy.f_plain" not in reach
    assert _quoted_reach(plain_upload) == {}            # no quoted names uploaded: nothing changes


@pytest.mark.parametrize("cursor", [
    "OPEN rc FOR SELECT id FROM plain",
    "OPEN rc FOR\n      SELECT id\n        FROM plain",
    "OPEN rc FOR  /* rows */  SELECT id FROM plain",
    "OPEN rc FOR\n  WITH w AS (SELECT id FROM plain) SELECT id FROM w",
])
def test_a_static_cursor_is_never_counted_as_dynamic_sql(cursor):
    # 21 Dec recheck: a static OPEN ... FOR on its own lines was wrongly counted as dynamic
    from app.orchestration.human_fix import _quoted_reach

    code = (f"CREATE OR REPLACE FUNCTION f_static RETURN NUMBER AS rc SYS_REFCURSOR; BEGIN {cursor}; CLOSE rc; "
            "RETURN 1; END;\n/\n")
    with schema_map_in_use({"legacy": "public"}):
        objects = parse_sources_detailed({**FK_TO_QUOTED, "d.sql": code}).objects
    assert "function:legacy.f_static" not in _quoted_reach(objects)


def test_the_quoted_name_walks_stay_fast_on_dense_graphs():
    # 21 Dec recheck: the first versions took tens of seconds at depth 12 (fan-out 3); now one linear walk
    import time
    from types import SimpleNamespace

    from app.migration.features import quoted_case_referrers
    from app.orchestration.human_fix import _quoted_reach

    def node(object_id, kind, deps, source="BEGIN NULL; END;"):
        return SimpleNamespace(object_id=object_id, type=SimpleNamespace(value=kind), depends_on=deps,
                               source_code=source)

    def layers(kind, depth=14, fan=4):
        objects, below = [node(f"{kind}:legacy.q", kind, [], 'CREATE TABLE "Qx" (id NUMBER);')], ["table:legacy.q"]
        for level in range(depth):
            here = [f"{kind}:legacy.n{level}_{i}" for i in range(fan)]
            objects += [node(i, kind, list(below)) for i in here]
            below = here
        return objects

    tables = layers("table")
    tables[0] = node("table:legacy.q", "table", [], 'CREATE TABLE "Qx" (id NUMBER);')
    started = time.perf_counter()
    found = quoted_case_referrers(tables, {"table:legacy.q": '"Qx"'})
    routines = [tables[0], *(node(o.object_id.replace("table:", "function:"), "function",
                                  [d.replace("table:", "function:") if d != "table:legacy.q" else d
                                   for d in o.depends_on]) for o in tables[1:])]
    reach = _quoted_reach(routines)
    # The case the first versions were slow in: nothing reaches the quoted table (fan-out 3, depth 11 took
    # about 10 s; each layer about 3 times more)
    unreached = [node("function:legacy.q", "table", [], 'CREATE TABLE "Qx" (id NUMBER);')]
    below = []
    for level in range(11):
        here = [f"function:legacy.u{level}_{i}" for i in range(3)]
        unreached += [node(i, "function", list(below)) for i in here]
        below = here
    nothing = _quoted_reach(unreached)
    fk_nothing = quoted_case_referrers([node(o.object_id.replace("function:", "table:"), "table",
                                             [d.replace("function:", "table:") for d in o.depends_on])
                                        for o in unreached[1:]], {"table:legacy.q": '"Qx"'})
    assert time.perf_counter() - started < 2
    assert len(found) == 14 * 4 and len(reach) == 14 * 4 + 1
    assert set(nothing) == {"function:legacy.q"} and fk_nothing == {}


# ================================================================== 24 Dec: final round

def test_parsing_many_parameterless_functions_compiles_each_name_once_and_stays_fast():
    # #52's bare-call checks compiled new patterns for every routine and name pair: 160 parameterless
    # functions took 18 s against 0.2 s on main (24 Dec). Patterns are now compiled once per name, and a
    # name a routine never mentions is skipped before any regex.
    import time

    import app.parsers.oracle_parser as parser

    funcs = "".join(f"CREATE OR REPLACE FUNCTION f{i} RETURN NUMBER AS\nBEGIN\n  RETURN {i};\nEND;\n/\n"
                    for i in range(160))
    calls = "".join(f"CREATE OR REPLACE FUNCTION g{i} RETURN NUMBER AS\n  v NUMBER;\nBEGIN\n  v := g{i - 1} + 1;"
                    "\n  RETURN v;\nEND;\n/\n" for i in range(1, 160))
    calls = "CREATE OR REPLACE FUNCTION g0 RETURN NUMBER AS\nBEGIN\n  RETURN 0;\nEND;\n/\n" + calls
    parser._name_patterns.cache_clear()
    started = time.perf_counter()
    with schema_map_in_use({"legacy": "public"}):
        plain = parse_sources_detailed({"f.sql": funcs}).objects
        chain = parse_sources_detailed({"g.sql": calls}).objects
    elapsed = time.perf_counter() - started
    assert parser._name_patterns.cache_info().misses <= 320          # once per name, never per pair
    assert all(not o.depends_on for o in plain)
    by_name = {o.name: o for o in chain}
    assert by_name["g7"].depends_on == ["function:legacy.g6"]       # bare calls still found
    assert by_name["g0"].depends_on == []
    assert elapsed < 2, f"parsing took {elapsed:.1f} s"


def test_the_bare_call_lookback_matches_the_old_prefix_search():
    # _previous_token replaces regex searches over code[:at] (24 Dec): same answers on the edge cases
    from app.parsers.oracle_parser import _called_bare, _called_with_semicolon

    cases = [("BEGIN F; END;", True, True), ("v := F;", True, True), ("F NUMBER; BEGIN v := F; END;", False, False),
             ("FUNCTION F RETURN NUMBER", False, False), ("x AS F", False, False), ("x$AS F + 1", False, False),
             ("THIS F + 1", True, False), ("RETURN F + 1;", True, False), ("pkg.F;", False, False),
             ("SELECT 1 AS F FROM dual ORDER BY F;", False, False), ("ELSE\n   F;", True, True),
             ("END F;", False, True), ("v := 1;\n\n  F;", True, True)]   # answers of the old code (8a99159)
    for code, bare, semicolon in cases:
        assert _called_bare(code, "F") is bare, code
        assert _called_with_semicolon(code, "F") is semicolon, code


def _with_routine(body, declare="v NUMBER; rc SYS_REFCURSOR; v_sql VARCHAR2(400);"):
    code = f"CREATE OR REPLACE FUNCTION f_x RETURN NUMBER AS {declare} BEGIN {body}; RETURN 1; END;\n/\n"
    with schema_map_in_use({"legacy": "public"}):
        return parse_sources_detailed({**FK_TO_QUOTED, "x.sql": code}).objects


@pytest.mark.parametrize("body, what", [
    ("v := DBMS_XMLSAVE.NEWCONTEXT(INITCAP('emp'))", "DBMS_XMLSAVE"),
    ("DBMS_PARALLEL_EXECUTE.RUN_TASK('t', sql_stmt => v_sql, language_flag => 1)", "DBMS_PARALLEL_EXECUTE"),
    ("v := APEX_EXEC.OPEN_QUERY_CONTEXT(p_sql_query => v_sql)", "APEX_EXEC"),
    ("v := \"DBMS_SQL\".OPEN_CURSOR", "DBMS_SQL"),
    ("v := SYS.\"DBMS_SQL\".OPEN_CURSOR", "DBMS_SQL"),
    ("UTL_HTTP.SET_TRANSFER_TIMEOUT(5)", "UTL_HTTP"),                 # not examined: counts
    ("OPEN rc FOR (v_sql); CLOSE rc", "OPEN ... FOR a string or variable"),
    ("\"SYS\".\"DBMS_UTILITY\".\"EXEC_DDL_STATEMENT\"(v_sql)", "DBMS_UTILITY.EXEC_DDL_STATEMENT"),
    ("DBMS_UTILITY.ANALYZE_SCHEMA(v_sql, 'COMPUTE')", "DBMS_UTILITY.ANALYZE_SCHEMA"),
    ("OWA_UTIL.CELLSPRINT(v_sql)", "OWA_UTIL"),
    ("v := CTX_QUERY.COUNT_HITS(v_sql, 'x')", "CTX_QUERY"),
    ("IF DBMS_ASSERT.SQL_OBJECT_NAME(v_sql) IS NULL THEN NULL; END IF", "DBMS_ASSERT.SQL_OBJECT_NAME"),
])
def test_a_fix_is_refused_for_any_package_or_form_that_can_run_sql_text(body, what):
    # 24 Dec: DBMS_XMLSAVE, DBMS_PARALLEL_EXECUTE and APEX_EXEC fixes were verified against public.emp
    from app.orchestration.human_fix import _quoted_reach

    reach = _quoted_reach(_with_routine(body))
    assert f"({what})" in reach["function:legacy.f_x"]


@pytest.mark.parametrize("body", [
    "DBMS_OUTPUT.PUT_LINE('Emp count: ' || 1)",
    "RAISE_APPLICATION_ERROR(-20001, '\"Emp\" not found')",
    "v := DBMS_UTILITY.GET_TIME; DBMS_OUTPUT.PUT_LINE(DBMS_UTILITY.FORMAT_ERROR_BACKTRACE)",
    "v := DBMS_LOB.GETLENGTH(EMPTY_CLOB()) + DBMS_RANDOM.VALUE",
    "OPEN rc FOR ((SELECT id FROM plain)); CLOSE rc",
    "DBMS_APPLICATION_INFO.SET_ACTION('Emp load'); DBMS_OUTPUT.PUT('\"Emp\": ' || TO_CHAR(1))",
    "DECLARE f UTL_FILE.FILE_TYPE; BEGIN NULL; END",
])
def test_harmless_code_mentioning_a_quoted_name_is_neither_refused_nor_sent_to_review(body):
    # 24 Dec: a message naming "Emp" in code that cannot run SQL text cannot reach the table
    from app.migration.features import QUOTED_NAME, quoted_case_names
    from app.orchestration.human_fix import _quoted_reach

    objects = _with_routine(body)
    f_x = next(o for o in objects if o.name == "f_x")
    assert "function:legacy.f_x" not in _quoted_reach(objects)
    with schema_map_in_use({"legacy": "public"}):
        report = detect_features(f_x.source_code, references=[f_x.object_id, *f_x.depends_on],
                                 unsupported=quoted_case_names(objects))
    assert not [f for f in report.findings if f.feature == QUOTED_NAME]


@pytest.mark.parametrize("body", [
    "v_sql := '\n  SELECT COUNT(*) FROM \"Emp\"'; OPEN rc FOR v_sql; CLOSE rc",       # string starts with a newline
    "v_sql := 'SELECT COUNT(*) FROM \"Em' || 'p\"'; OPEN rc FOR v_sql; CLOSE rc",     # split name
    "OPEN rc FOR v_sql; CLOSE rc",                                                    # nothing visible at all
])
def test_a_cursor_opened_for_sql_text_goes_to_review_while_quoted_names_are_uploaded(body):
    # 24 Dec: these went to the Gemini route
    from app.orchestration.run_result import routes_for

    with schema_map_in_use({"legacy": "public"}):
        objects = _with_routine(body)
        routes = routes_for(objects)
        plain = parse_sources_detailed({"t.sql": "CREATE TABLE plain (id NUMBER PRIMARY KEY);\n",
                                        "x.sql": f"CREATE OR REPLACE FUNCTION f_x RETURN NUMBER AS v NUMBER; "
                                                 f"rc SYS_REFCURSOR; v_sql VARCHAR2(400); BEGIN {body}; RETURN 1; "
                                                 "END;\n/\n"}).objects
        without_quoted = routes_for(plain)
    assert routes["function:legacy.f_x"].value == "review"
    assert without_quoted["function:legacy.f_x"].value == "gemini"      # no quoted names: unchanged


def test_a_newline_first_string_is_seen():
    from app.migration.features import quoted_names_in_strings

    assert quoted_names_in_strings("v := '\n SELECT * FROM \"Emp\"';", {"table:legacy.emp": '"Emp"'}) == [
        "table:legacy.emp"]


def test_the_packages_that_never_count_are_the_documented_few():
    from app.migration.features import SQL_SAFE_PACKAGES

    assert set(SQL_SAFE_PACKAGES) == {"DBMS_OUTPUT", "DBMS_LOB", "DBMS_RANDOM", "DBMS_LOCK", "DBMS_APPLICATION_INFO",
                                      "DBMS_ASSERT", "DBMS_CRYPTO", "DBMS_UTILITY", "UTL_RAW", "UTL_ENCODE", "UTL_I18N",
                                      "UTL_FILE", "UTL_SMTP", "UTL_MAIL"}
    assert {"EXEC_DDL_STATEMENT", "ANALYZE_SCHEMA", "EXPAND_SQL_TEXT"}.isdisjoint(SQL_SAFE_PACKAGES["DBMS_UTILITY"])
    assert "SQL_OBJECT_NAME" not in SQL_SAFE_PACKAGES["DBMS_ASSERT"]
    text = open(Path(__file__).resolve().parents[2] / "docs" / "schema-map.md").read()
    assert all(f"`{p}`" in text for p in SQL_SAFE_PACKAGES)


def test_the_name_pre_filter_never_hides_a_call_in_non_ascii_code():
    # 24 Dec, final review: (?i) folds ı and ſ to I and S, str.lower() does not; such code skips the filter
    code = ("CREATE OR REPLACE FUNCTION fin_total RETURN NUMBER AS BEGIN RETURN 1; END;\n/\n"
            "CREATE OR REPLACE FUNCTION f_use RETURN NUMBER AS BEGIN RETURN fın_total + 1; END;\n/\n")
    with schema_map_in_use({"legacy": "public"}):
        objects = parse_sources_detailed({"f.sql": code}).objects
    f_use = next(o for o in objects if o.name == "f_use")
    import re as _re

    from app.parsers.oracle_parser import name_regex
    if _re.search(name_regex("FIN_TOTAL"), "fın_total"):       # this Python folds ı: the call must be found
        assert f_use.depends_on == ["function:legacy.fin_total"]


@pytest.mark.parametrize("body", [
    "util_pkg.exec_sql('DELETE FROM \"Emp\" WHERE 1 = 0')",            # a runner outside the upload
    "v_sql := 'SELECT COUNT(*) FROM \"Emp\"'",                          # kept for a caller to run
    "v := LENGTH(DBMS_ASSERT.ENQUOTE_NAME('Emp', FALSE))",              # the bare name builds "Emp"
    "DBMS_OUTPUT.PUT_LINE(util_pkg.run('SELECT 1 FROM \"Emp\"'))",      # inside a message, but another call
])
def test_a_string_naming_a_quoted_table_still_refuses_a_fix_outside_messages(body):
    # 24 Dec, final review: narrowing the string rule to code that runs SQL text itself let these through
    from app.orchestration.human_fix import _quoted_reach

    assert _quoted_reach(_with_routine(body))["function:legacy.f_x"].startswith(
        "has a string naming table:legacy.emp")


# ================================================================== 28 Dec: OPEN ... FOR with no space

@pytest.mark.parametrize("cursor", [
    "OPEN rc FOR(v_sql)",                    # no space: missed at 754cce6
    "OPEN rc FOR'SELECT COUNT(*) FROM plain'",
    "OPEN rc FOR\"V_SQL\"",
    "OPEN rc FOR\n(v_sql)",
    "OPEN rc FOR\t(v_sql)",
    "OPEN rc FOR/* dynamic */(v_sql)",
    "OPEN rc FOR -- dynamic\n v_sql",
    "OPEN rc FOR v_sql",
])
def test_a_cursor_opened_for_sql_text_counts_however_it_is_spaced(cursor):
    from app.migration.features import runs_sql_text
    from app.orchestration.human_fix import _quoted_reach
    from app.orchestration.run_result import routes_for

    body = f"v_sql := UPPER('select 1 from dual'); {cursor}; CLOSE rc"
    assert runs_sql_text(f"BEGIN {body}; END;") == "OPEN ... FOR a string or variable"
    objects = _with_routine(body)
    assert _quoted_reach(objects)["function:legacy.f_x"].startswith("has dynamic SQL (OPEN ... FOR")
    with schema_map_in_use({"legacy": "public"}):
        assert routes_for(objects)["function:legacy.f_x"].value == "review"


@pytest.mark.parametrize("cursor", [
    "OPEN rc FOR(SELECT id FROM plain)",
    "OPEN rc FOR((SELECT id FROM plain))",
    "OPEN rc FOR/* rows */SELECT id FROM plain",
    "OPEN rc FOR\n\tWITH w AS (SELECT id FROM plain) SELECT id FROM w",
])
def test_a_static_cursor_with_no_space_after_for_never_counts(cursor):
    from app.migration.features import runs_sql_text
    from app.orchestration.human_fix import _quoted_reach

    assert runs_sql_text(f"BEGIN {cursor}; CLOSE rc; END;") is None
    assert "function:legacy.f_x" not in _quoted_reach(_with_routine(f"{cursor}; CLOSE rc"))


@pytest.mark.parametrize("statement", [
    "OPEN rc FOR/*c*/v_sql",                 # the parser deleted the comment: "FORv_sql" (now a space)
    "OPEN rc/*c*/FOR v_sql",                 # "rcFOR v_sql"
    "OPEN/*c*/rc FOR v_sql",                 # "OPENrc FOR v_sql"
    "EXECUTE/*c*/IMMEDIATE v_sql",           # "EXECUTEIMMEDIATE v_sql"
    "EXECUTE IMMEDIATE/*c*/v_sql",           # "IMMEDIATEv_sql"
    "OPEN/*c*/rc/*c*/FOR/*c*/v_sql",         # two comments in one word: missed at 233623f
    "OPEN rc/*c*/FOR/*c*/v_sql",
    "EXECUTE/*a*/IMMEDIATE/*b*/v_sql",
    "OPEN \"Rc\"FOR(v_sql)",
    "OPEN\"RC\" FOR v_sql",
])
def test_sql_text_counts_when_a_comment_or_quote_leaves_no_space(statement):
    # 28 Dec, recheck of 621f746: these went to the Gemini route and their fixes were verified
    from app.orchestration.human_fix import _quoted_reach
    from app.orchestration.run_result import routes_for

    body = f"v_sql := UPPER('select 1 from dual'); {statement}"
    objects = _with_routine(body, declare='v NUMBER; rc SYS_REFCURSOR; "Rc" SYS_REFCURSOR; v_sql VARCHAR2(400);')
    assert _quoted_reach(objects)["function:legacy.f_x"].startswith("has dynamic SQL (")
    with schema_map_in_use({"legacy": "public"}):
        assert routes_for(objects)["function:legacy.f_x"].value == "review"


@pytest.mark.parametrize("statement, declare", [
    ("OPEN rc FOR/*c*/SELECT id FROM plain; CLOSE rc", "rc SYS_REFCURSOR;"),
    ("OPEN rc FOR(/*c*/SELECT id FROM plain); CLOSE rc", "rc SYS_REFCURSOR;"),
    ("OPEN c_forecast; CLOSE c_forecast", "CURSOR c_forecast IS SELECT id FROM plain;"),
    ("OPEN rc_for FOR SELECT id FROM plain; CLOSE rc_for", "rc_for SYS_REFCURSOR;"),
    ("OPEN cur_for FOR\n  SELECT id FROM plain; CLOSE cur_for", "cur_for SYS_REFCURSOR;"),
    ("IF c%ISOPEN THEN CLOSE c; END IF", "CURSOR c IS SELECT id FROM plain;"),
    ("BEGIN/*c*/DBMS_OUTPUT.PUT_LINE('done'); END", "v NUMBER;"),
    ("OPEN c FOR SELECT id FROM plain FOR UPDATE; CLOSE c", "c SYS_REFCURSOR;"),
    ("opened_for := 1", "opened_for NUMBER;"),
    ("OPEN rc_for FOR/*c*/SELECT id FROM plain; CLOSE rc_for", "rc_for SYS_REFCURSOR;"),   # counted at 233623f
    ("OPEN rc_for/*c*/FOR/*c*/(/*c*/SELECT id FROM plain); CLOSE rc_for", "rc_for SYS_REFCURSOR;"),
])
def test_a_static_or_explicit_cursor_never_counts_however_comments_fall(statement, declare):
    from app.orchestration.human_fix import _quoted_reach

    assert "function:legacy.f_x" not in _quoted_reach(_with_routine(statement, declare=declare))


@pytest.mark.parametrize("statement, declare", [
    ("DECLARE CURSOR c1 IS SELECT id FROM plain; BEGIN OPEN c1; CLOSE c1; END; "
     "DECLARE c1 SYS_REFCURSOR; BEGIN OPEN c1 FOR v_sql; CLOSE c1; END", "v_sql VARCHAR2(400);"),   # name reused
    ("IF v_sql IS NOT NULL THEN/*c*/EXECUTE IMMEDIATE v_sql; END IF", "v_sql VARCHAR2(400);"),
    ("BEGIN/*c*/EXECUTE IMMEDIATE v_sql; END", "v_sql VARCHAR2(400);"),
    ("FOR i IN 1..2 LOOP/*c*/EXECUTE IMMEDIATE v_sql; END LOOP", "v_sql VARCHAR2(400);"),
    ("IF v_sql IS NOT NULL THEN/*c*/OPEN rc FOR v_sql; CLOSE rc; END IF", "rc SYS_REFCURSOR; v_sql VARCHAR2(400);"),
    ("BEGIN/*c*/OPEN rc FOR v_sql; CLOSE rc; END", "rc SYS_REFCURSOR; v_sql VARCHAR2(400);"),
    ("BEGIN/*c*/DBMS_SQL.CLOSE_CURSOR(v); END", "v NUMBER;"),
])
def test_sql_text_counts_with_a_reused_cursor_name_or_a_comment_glued_to_a_keyword(statement, declare):
    # 28 Dec, recheck of e095338: these fixes were verified against public.emp
    from app.orchestration.human_fix import _quoted_reach

    assert _quoted_reach(_with_routine(statement, declare=declare))["function:legacy.f_x"].startswith(
        "has dynamic SQL (")


@pytest.mark.parametrize("statement", [
    "v_sql := /*c*/'DELETE FROM \"Emp\"'/*c*/; EXECUTE IMMEDIATE v_sql",
    "v_sql := q'[it's -- \"Emp\"]'; EXECUTE IMMEDIATE v_sql",          # unreadable at 233623f (closed)
    "v_sql := q'{DELETE /* x */ FROM \"Emp\"}'; util_exec(v_sql)",
])
def test_a_string_naming_a_quoted_table_still_counts_beside_comments(statement):
    # remove_comments keeps strings, q-quoted ones included, exactly as written (28 Dec)
    from app.orchestration.human_fix import _quoted_reach
    from app.orchestration.run_result import routes_for

    objects = _with_routine(statement)
    assert _quoted_reach(objects)["function:legacy.f_x"].startswith("has a string naming table:legacy.emp")
    with schema_map_in_use({"legacy": "public"}):
        assert routes_for(objects)["function:legacy.f_x"].value == "review"


def test_the_cursor_check_stays_linear_on_one_huge_statement():
    # 28 Dec, recheck of e095338: one 1 MB statement full of "for" took 23.6 s
    import time

    from app.migration.features import runs_sql_text

    big = "BEGIN OPEN rc FOR SELECT " + ", ".join(["format_code"] * 70_000) + " FROM t; v := v_for; END;"
    many = "BEGIN " + "OPEN c_forecast; " * 40_000 + "END;"
    started = time.perf_counter()
    assert runs_sql_text(big) is None                                   # static: nothing to count
    assert runs_sql_text(many) is None
    assert time.perf_counter() - started < 3


@pytest.mark.parametrize("statement, declare", [
    ("IF open_mode = 1 THEN OPEN rc FOR v_sql; CLOSE rc; END IF", "open_mode NUMBER; rc SYS_REFCURSOR;"),
    ("IF opened THEN OPEN rc FOR v_sql; CLOSE rc; END IF", "opened BOOLEAN; rc SYS_REFCURSOR;"),
    ("CASE open_mode WHEN 1 THEN OPEN rc FOR v_sql; CLOSE rc; END CASE", "open_mode NUMBER; rc SYS_REFCURSOR;"),
    ("IF open_ok(1) THEN OPEN rc FOR v_sql; CLOSE rc; END IF", "rc SYS_REFCURSOR;"),
    ("SELECT/*c*/DBMS_XMLGEN.GETXML(v_sql) INTO v_x FROM dual", "v_x CLOB;"),
    ("WHILE/*c*/DBMS_SQL.FETCH_ROWS(c) > 0 LOOP NULL; END LOOP", "c INTEGER;"),
    ("NULL", "c INTEGER DEFAULT/*c*/DBMS_SQL.OPEN_CURSOR;"),
    ("OPEN rc" + "\n" * 420 + "FOR v_sql; CLOSE rc", "rc SYS_REFCURSOR;"),           # a long comment before FOR
])
def test_sql_text_counts_after_an_open_word_or_glued_select_while_default(statement, declare):
    # 28 Dec, recheck of 5b2ae51: an earlier "open..." word hid the real OPEN; fixes were verified
    from app.orchestration.human_fix import _quoted_reach

    objects = _with_routine(statement, declare=f"v_sql VARCHAR2(400); {declare}")
    assert _quoted_reach(objects)["function:legacy.f_x"].startswith("has dynamic SQL (")


def test_sql_text_in_a_package_member_or_trigger_with_an_open_word_counts():
    from app.orchestration.human_fix import _quoted_reach

    pkg = ("CREATE OR REPLACE PACKAGE rpt2 AS\n  PROCEDURE run(p_sql VARCHAR2);\nEND rpt2;\n/\n"
           "CREATE OR REPLACE PACKAGE BODY rpt2 AS\n  PROCEDURE run(p_sql VARCHAR2) IS\n    rc SYS_REFCURSOR;\n"
           "    open_flag NUMBER := 1;\n  BEGIN\n    IF open_flag = 1 THEN OPEN rc FOR p_sql; CLOSE rc; END IF;\n"
           "  END run;\nEND rpt2;\n/\n")
    trg = ("CREATE OR REPLACE TRIGGER trg_p BEFORE INSERT ON plain FOR EACH ROW\nDECLARE rc SYS_REFCURSOR; "
           "v_sql VARCHAR2(100) := UPPER('select 1 from dual');\nBEGIN IF :NEW.id > 0 THEN/*c*/OPEN rc FOR v_sql; "
           "CLOSE rc; END IF; END;\n/\n")
    with schema_map_in_use({"legacy": "public"}):
        objects = parse_sources_detailed({**FK_TO_QUOTED, "p.sql": pkg, "trg.sql": trg}).objects
    reach = _quoted_reach(objects)
    assert [i for i in reach if "rpt2" in i] and all(reach[i].startswith(("has dynamic SQL (", "uses "))
                                                     for i in reach if "rpt2" in i)
    assert reach["trigger:legacy.trg_p"].startswith("has dynamic SQL (")
