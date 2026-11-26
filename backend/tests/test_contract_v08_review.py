"""Contract 0.8 review fixes (24-25 Nov): blocked_by names real root causes only.

R1: a root must be discovered, never the object itself, never unresolved outside the readiness
report, and must have ended needs_human or error (or be a readiness root). A not_converted
object never reached the converter, so it has no Gemini calls.
P1: an object the readiness report stops names exactly its readiness entry's roots, in every
run status. Q1: an object that is itself blocked is never a root, even a readiness-stopped one.

Each test failed before the fix in contracts/pipeline.py. The runs for P1 and Q1 are built with
this PR's builders (parser, readiness report, build_migration_run); the M1 PR adds the same
checks on runs the engine writes.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.contracts import (
    MigrationOptions,
    MigrationRun,
    ObjectOutcome,
    RunMetrics,
    RunStatus,
    SchemaMigrationResult,
    SourceFile,
    TargetEnvironment,
)
from app.orchestration.readiness import build_readiness, build_tickets
from app.orchestration.run_result import build_migration_run, routes_for
from app.parsers.dependency_analyzer import analyze_dependencies
from app.parsers.oracle_parser import parse_sources_detailed
from app.parsers.references import references_by_line
from app.validation.golden_tests import golden_tests_for
from tests.contract_fakes import FakeSchemaMigrator

FIXTURE = Path(__file__).parent / "fixtures" / "migration_run_sample.json"
TABLE = "CREATE TABLE t (id NUMBER PRIMARY KEY, v NUMBER);\n"
NOT_SELECTED = "Not converted: not selected for this run."


def _proc(name: str, body: str) -> str:
    return f"CREATE OR REPLACE PROCEDURE {name} IS\n  x NUMBER;\nBEGIN\n  {body}\nEND {name};\n/\n"


def _p(name: str) -> str:
    return f"procedure:legacy.{name}"


def _with_metrics(data: dict) -> dict:
    objs = [ObjectOutcome.model_validate(o) for o in data["objects"]]
    schema = SchemaMigrationResult.model_validate(data["schema_result"])
    data["metrics"] = json.loads(RunMetrics.of(objs, schema, len(data["discovered"])).model_dump_json())
    return data


def _run_with(mutate) -> dict:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    mutate(data)
    return _with_metrics(data)


def _block(data, object_id, roots):
    outcome = next(o for o in data["objects"] if o["object_id"] == object_id)
    outcome.update(status="not_converted", repair=None, blocked_by=roots, category=None,
                   reason="Not attempted: depends on another object.")


def _built_run(files: dict[str, str], *, missing: set[str] | None = None) -> MigrationRun:
    """A run from this PR's builders. Nothing is converted: an object the readiness report stops
    is not_converted with its readiness roots, every other routine is left out of the run."""
    sources = [SourceFile.of(name, text) for name, text in sorted(files.items())]
    parsed = parse_sources_detailed({s.name: s.text for s in sources})
    objects = parsed.objects
    graph = analyze_dependencies(objects)
    references = references_by_line(objects, graph, parsed.locations, parsed.declared_names)
    readiness = build_readiness(objects, routes_for(objects), graph, references, parsed.locations)
    env = TargetEnvironment(oracle_dsn="recorded-answers", oracle_user="legacy", oracle_password="not-used",
                            deployer_url="postgresql://d@localhost/t", runner_url="postgresql://r@localhost/t",
                            database_name="t")
    problems = [f"Target schema not ready: {', '.join(sorted(missing))} missing."] if missing else []
    schema = FakeSchemaMigrator(missing=missing, problems=problems).migrate(
        sources, env, expected_tables=[o.object_id for o in objects if o.type.value == "table"],
        expected_sequences=[o.object_id for o in objects if o.type.value == "sequence"])
    entries = {e.object_id: e for e in readiness.objects}
    routines = [o.object_id for o in objects if o.type.value != "table"]
    blocked_by = {i: entries[i].blocked_by for i in routines if not entries[i].can_proceed}
    not_converted = {i: (f"Not converted: depends on {', '.join(blocked_by[i])}." if i in blocked_by
                         else NOT_SELECTED) for i in routines}
    now = datetime(2026, 11, 25, tzinfo=timezone.utc)
    return build_migration_run(
        run_id="review-p1-q1", started_at=now, finished_at=now, engine="test", stand_in=True,
        oracle_answers="recorded", options=MigrationOptions(), sources=sources, objects=objects,
        schema_result=schema, repairs={}, not_converted=not_converted, blocked_by=blocked_by,
        problems=list(schema.problems), status=RunStatus.COMPLETED if schema.ok else RunStatus.NOT_RUN,
        readiness=readiness,
        make_tickets=lambda outcomes: build_tickets(
            run_id="review-p1-q1", outcomes=outcomes, objects=objects, readiness=readiness, graph=graph,
            references=references, tests_for=golden_tests_for, gemini=False))


# --- R1: blocked_by names a real root -----------------------------------------------------------

@pytest.mark.parametrize(("roots", "message"), [
    (["function:legacy.get_emp_grade"], "which ended passed"),               # the root passed
    (["function:legacy.top_earners"], "cannot block itself"),                 # itself
    (["procedure:legacy.ghost"], "which was not discovered"),                 # never discovered
    (["unresolved:legacy.ghost"], "only the readiness report blocks on an unresolved"),
])
def test_r1_blocked_by_must_name_a_real_root(roots, message):
    data = _run_with(lambda d: _block(d, "function:legacy.top_earners", roots))
    with pytest.raises(ValueError, match=message):
        MigrationRun.model_validate(data)


def test_r1_a_root_is_never_itself_blocked_and_real_roots_are_accepted():
    def chain(data):
        _block(data, "function:legacy.top_earners", ["function:legacy.get_emp_grade"])
        _block(data, "function:legacy.get_emp_grade", ["view:legacy.org_chart"])   # org_chart: needs_human
    with pytest.raises(ValueError, match="which ended not_converted: .*blocked_by names root causes"):
        MigrationRun.model_validate(_run_with(chain))

    def real_root(data):
        _block(data, "function:legacy.get_emp_grade", ["view:legacy.org_chart"])
        next(t for t in data["tickets"] if t["object_id"] == "view:legacy.org_chart")["blocks"] = [
            "function:legacy.get_emp_grade"]
    good = _run_with(real_root)
    assert MigrationRun.model_validate(good).outcome("function:legacy.get_emp_grade").blocked_by == [
        "view:legacy.org_chart"]
    MigrationRun.model_validate(json.loads(FIXTURE.read_text(encoding="utf-8")))   # the fixture stays valid


def test_r1_a_not_converted_object_has_no_gemini_calls():
    call = dict(model="gemini-x", attempt=1, elapsed_ms=10, outcome="ok", timeout_s=30, prompt_chars=10,
                response_chars=5, cache="stored")
    with pytest.raises(ValueError, match="never reached the converter: it has no Gemini calls"):
        ObjectOutcome(object_id="view:legacy.org_chart", type="view", route="gemini", status="not_converted",
                      reason="Not attempted: depends on procedure:legacy.calc_bonus (needs_human).",
                      blocked_by=["procedure:legacy.calc_bonus"], gemini_calls=[call])


# --- P1: a readiness-stopped object names only its readiness entry's roots, in any run status ------

P1_FILES = {"t.sql": TABLE, "m.sql": _proc("m", "SELECT COUNT(*) INTO x FROM ghost;"),
            "u.sql": _proc("u", "SELECT COUNT(*) INTO x FROM t;")}


@pytest.mark.parametrize("extra", ["unresolved:legacy.unrelated", "procedure:legacy.u"])
def test_p1_a_readiness_stopped_object_cannot_gain_an_unrelated_root(extra):
    completed = _built_run(P1_FILES)
    not_run = _built_run(P1_FILES, missing={"table:legacy.t"})
    assert completed.status is RunStatus.COMPLETED and not_run.status is RunStatus.NOT_RUN
    assert completed.outcome(_p("m")).blocked_by == ["unresolved:legacy.ghost"]
    for run, message in ((completed, "blocked_by must be the readiness report's"),
                         (not_run, "which its readiness entry does not name")):
        data = json.loads(run.model_dump_json())
        m = next(o for o in data["objects"] if o["object_id"] == _p("m"))
        m["blocked_by"] = sorted({*m["blocked_by"], extra})
        with pytest.raises(ValueError, match=message):
            MigrationRun.model_validate(_with_metrics(data))
    for run in (completed, not_run):                                       # as built: valid
        MigrationRun.model_validate(json.loads(run.model_dump_json()))


# --- Q1: an object that is itself blocked is never a root, even a readiness-stopped one -----------

def test_q1_a_readiness_link_in_a_chain_is_never_a_root():
    """b stops on an unresolved reference; a calls b (stopped, blocked by b); c and d may not name a."""
    files = {"t.sql": TABLE, "b.sql": _proc("b", "SELECT COUNT(*) INTO x FROM ghost;"), "a.sql": _proc("a", "b;"),
             "c.sql": _proc("c", "SELECT COUNT(*) INTO x FROM t;"), "d.sql": _proc("d", "a;")}
    run = _built_run(files)
    entry = {e.object_id: e for e in run.readiness.objects}
    assert entry[_p("a")].blocked_by == [_p("b")]
    assert entry[_p("d")].blocked_by == [_p("b")]                          # readiness names the root

    def c_names_a(data):
        _block(data, _p("c"), [_p("a")])

    def d_names_a(data):
        next(o for o in data["readiness"]["objects"] if o["object_id"] == _p("d"))["blocked_by"] = [_p("a")]
        next(o for o in data["objects"] if o["object_id"] == _p("d"))["blocked_by"] = [_p("a")]

    for mutate in (c_names_a, d_names_a):
        data = json.loads(run.model_dump_json())
        mutate(data)
        with pytest.raises(ValueError, match="procedure:legacy.a, which is itself blocked by procedure:legacy.b"):
            MigrationRun.model_validate(_with_metrics(data))
    MigrationRun.model_validate(json.loads(run.model_dump_json()))         # as built: valid



# --- Review of 25 Nov (ChatGPT for Aarsh): what a downloadable ticket may carry ---------------------

TRIGGERED = "CREATE TABLE audit_t (id NUMBER PRIMARY KEY, note VARCHAR2(100));\n"
TRIGGER = ("CREATE OR REPLACE TRIGGER trg_audit BEFORE INSERT ON audit_t FOR EACH ROW\n"
           "BEGIN\n  :NEW.note := UPPER(:NEW.note);\nEND;\n/\n")


def _tickets_for(sources: dict[str, str], object_id: str, tests: dict, failing: list[str],
                 feedback: str = "cb-02 returned 0, Oracle 50"):
    from tests.test_readiness_builder import _needs_human, analyse

    parsed, graph, refs, report = analyse(sources)
    return build_tickets_for(parsed, graph, refs, report, _outcomes(parsed, object_id, failing, feedback), tests)


def _outcomes(parsed, object_id, failing, feedback="cb-02 returned 0, Oracle 50"):
    """``object_id`` needs a human after failing ``failing``; tables passed; everything else not selected."""
    from tests.test_readiness_builder import _needs_human

    obj = next(o for o in parsed.objects if o.object_id == object_id)
    repair = _needs_human(_p("stand_in"), failing).repair.model_copy(update={"object_id": object_id})
    repair.attempts[-1].feedback_summary = feedback
    outcome = ObjectOutcome(object_id=object_id, type=obj.type, source_file=obj.source_file, route="rules",
                            status="needs_human", reason=repair.reason, category=repair.category, repair=repair)
    others = [ObjectOutcome(object_id=o.object_id, type=o.type, source_file=o.source_file, route="schema",
                            status="passed", reason="present") if o.type.value == "table" else
              ObjectOutcome(object_id=o.object_id, type=o.type, source_file=o.source_file, route="rules",
                            status="not_converted", reason=NOT_SELECTED)
              for o in parsed.objects if o.object_id != object_id]
    return [outcome, *others]


def build_tickets_for(parsed, graph, refs, report, outcomes, tests):
    from app.orchestration.readiness import build_tickets

    return build_tickets(run_id="r1", outcomes=outcomes, objects=parsed.objects, readiness=report, graph=graph,
                         references=refs, tests_for=lambda i: tests.get(i, []), gemini=False)


def test_credentials_in_source_lines_inputs_or_errors_are_redacted_and_never_crash_the_run():
    """Before: a connection URL in a default value on the CREATE line, a test input holding one,
    or an error echoing one went into the ticket as written, so MigrationRun refused the whole run
    (an exit-4 crash). Now each is replaced by <redacted> where the ticket is built."""
    from app.contracts.readiness import SECRET
    from tests.test_readiness_builder import BASE, _Test

    p = _p("p")
    sources = {**BASE, "p.sql": "CREATE OR REPLACE PROCEDURE p (p_url VARCHAR2 DEFAULT 'oracle://hr:changeme@db/x') IS\n"
                                "  v NUMBER;\nBEGIN\n  UPDATE employees SET salary = salary * 1.1;\nEND p;\n/\n"}
    tests = {p: [_Test("cb-02", {"p_url": "postgresql://app:s3cret@db.example:5432/x"})]}
    (ticket,) = _tickets_for(sources, p, tests, ["cb-02"],
                             feedback="could not connect to oracle://scott:tiger@db.example/orcl")
    text = ticket.model_dump_json()
    for secret in ("changeme", "hr:", "s3cret", "app:", "tiger", "scott:"):
        assert secret not in text, secret
    assert SECRET.search(text) is None                                 # what MigrationRun checks
    assert "<redacted>" in ticket.location.text and "PROCEDURE p" in ticket.location.text
    assert ticket.reproduce.oracle_sql == ["BEGIN p(p_url => '<redacted>'); END;"]
    assert ticket.evidence.last_error == "could not connect to <redacted>"


def test_an_oracle_database_link_password_is_redacted():
    """CREATE DATABASE LINK ... IDENTIFIED BY pw: Oracle's own way to write a password in code."""
    from app.contracts.readiness import redact

    line = "CREATE DATABASE LINK hr_link CONNECT TO hr IDENTIFIED BY \"Pa ss\" USING 'hrdb'; -- IDENTIFIED BY tiger"
    assert redact(line) == ("CREATE DATABASE LINK hr_link CONNECT TO hr IDENTIFIED BY <redacted> USING 'hrdb'; "
                            "-- IDENTIFIED BY <redacted>")   # since v6 the keyword stays, only the password goes
    assert redact("salary = salary * 1.1") == "salary = salary * 1.1"            # ordinary code untouched
    assert redact("v_password := p_new") == "v_password := <redacted>"          # a bare value: redacted (review of v5)


def test_fixture_rows_never_appear_in_a_ticket():
    """Reproduction SQL is built from the test's inputs only. Fixture rows, which can hold copied
    business data, are setup and never part of a downloadable ticket."""
    from app.contracts.models import TestCase
    from tests.test_readiness_builder import BASE

    p = _p("p")
    sources = {**BASE, "p.sql": _proc("p", "UPDATE employees SET salary = salary * 1.1;")}
    case = TestCase(test_id="cb-02", object_id=p, description="d", origin="rule", inputs={},
                    fixture_rows={"employees": [{"emp_id": 900, "full_name": "Private Person"}]})
    (ticket,) = _tickets_for(sources, p, {p: [case]}, ["cb-02"])
    assert "Private Person" not in ticket.model_dump_json()
    assert ticket.reproduce.oracle_sql == ["BEGIN p(); END;"]


def test_a_trigger_ticket_lists_a_firing_line_inside_a_package_member():
    pkg = ("CREATE OR REPLACE PACKAGE BODY audit_pkg AS\n"
           "  PROCEDURE log_it (p_note VARCHAR2) IS\n"
           "  BEGIN\n"
           "    INSERT INTO audit_t (id, note) VALUES (1, p_note);\n"
           "  END log_it;\n"
           "END audit_pkg;\n/\n")
    trg = "trigger:legacy.trg_audit"
    (ticket,) = _tickets_for({"t.sql": TRIGGERED, "trg.sql": TRIGGER, "pkg.sql": pkg}, trg, {}, [])
    assert [(f.object_id, f.line, f.file_line, f.text) for f in ticket.impact.fired_by] == [
        ("procedure:legacy.audit_pkg.log_it", 3, 4, "INSERT INTO audit_t (id, note) VALUES (1, p_note);")]


# --- Review of 25 Nov, v3: every assignment form, and every ticket text field -----------------------

@pytest.mark.parametrize("operator", ["=", ":", ":=", "=>"])
@pytest.mark.parametrize("value", ["'s3cr3t-Value'", '"s3cr3t-Value"', "s3cr3t-Value"])
def test_redact_removes_the_whole_value_for_every_assignment_form(operator, value):
    """=, : and the PL/SQL forms := and => (an assignment, a named argument), quoted or not.
    v2 consumed one character of := and =>, so the value stayed and SECRET no longer saw it."""
    from app.contracts.readiness import SECRET, redact

    for spaced in (f"password {operator} {value}", f"password{operator}{value}"):
        text = f"CALL connect_user({spaced});" if operator == "=>" else f"  {spaced};"
        assert SECRET.search(text), text                                   # the last line of defence sees it
        out = redact(text)
        assert "s3cr3t" not in out and "<redacted>" in out, (text, out)
        assert SECRET.search(out) is None, out


@pytest.mark.parametrize("line", ["v_password := 'abc123';", "connect_user(p_password => 'abc123');",
                                  "l_db_password = \"abc123\""])
def test_a_password_variable_given_a_literal_is_redacted(line):
    from app.contracts.readiness import SECRET, redact

    assert SECRET.search(line) and "abc123" not in redact(line)


# --- Review of v5 (C1): a *password* name given a bare value ------------------------------------

@pytest.mark.parametrize("line, expected", [
    ("DB_PASSWORD = secret", "DB_PASSWORD = <redacted>"),                 # the reported gap
    ("db_password: secret", "db_password: <redacted>"),
    ("v_password := secret123;", "v_password := <redacted>;"),
    ("connect_user(p_password => secret123);", "connect_user(p_password => <redacted>);"),
    ("  DB_PASSWORD   =   s3cr3t!x , next", "  DB_PASSWORD   =   <redacted> , next"),
    ("PASSWORD=Hunter2;", "PASSWORD=<redacted>;"),
    ("v_password := p_new;", "v_password := <redacted>;"),                 # see below
    ("UPDATE users SET password_hash = p_hash;", "UPDATE users SET password_hash = <redacted>;"),
    ("v_password := 'abc123';", "v_password := <redacted>;"),
    ('l_db_password = "abc 123"', "l_db_password = <redacted>"),
    ("password := 'unterminated", "password := <redacted>"),
])
def test_every_value_given_to_a_password_name_is_redacted_and_the_name_kept(line, expected):
    """A bare value cannot be told apart from a variable reference (secret123 and p_new look the
    same), so the safe side is taken: every value given to a *password* name is a possible
    credential. Only the value goes; the name and operator stay for the reviewer."""
    from app.contracts.readiness import SECRET, redact

    assert SECRET.search(line), line                    # MigrationRun's last line of defence sees it
    assert redact(line) == expected
    assert SECRET.search(redact(line)) is None          # and nothing it can see is left


@pytest.mark.parametrize("line", ["salary := salary * 1.1;", "v_hash := p_hash;", "IF p_user = v_user THEN",
                                  "-- check the password policy", "password_policy_check(p_user);",
                                  "v_password := <redacted>;"])
def test_code_without_a_value_for_a_password_name_is_left_alone(line):
    """No *password* name being given a value: untouched, and redact() is idempotent."""
    from app.contracts.readiness import SECRET, redact

    assert redact(line) == line and SECRET.search(line) is None


# --- Review of v6: comments, Oracle string forms, doubled quotes, bind variables -----------------

@pytest.mark.parametrize("line, expected", [
    ("DB_PASSWORD := /* note */ 'secret'", "DB_PASSWORD := /* note */ <redacted>"),
    ("v_password := -- note\n 'secret';", "v_password := -- note\n <redacted>;"),
    ("v_password :=/*a*//*b*/secret9;", "v_password :=/*a*//*b*/<redacted>;"),
    ("v_password := N'secret';", "v_password := <redacted>;"),                  # national-character string
    ("v_password := n'secret';", "v_password := <redacted>;"),
    ("v_password := q'[sec ret]';", "v_password := <redacted>;"),               # q-quote, bracket delimiters
    ("v_password := Q'{s}e}';", "v_password := <redacted>;"),                  # value is s}e: ends at the first }'
    ("v_password := q'!it's!';", "v_password := <redacted>;"),                  # q-quote, same-character delimiter
    ("v_password := NQ'<a b>';", "v_password := <redacted>;"),
    ("v_password := 'it''s secret';", "v_password := <redacted>;"),            # doubled quote inside
    ('l_password := "a""b c";', "l_password := <redacted>;"),
    ("v_password := :pw;", "v_password := <redacted>;"),                        # bind variable
    ("connect(p_password => :new_password)", "connect(p_password => <redacted>)"),
    ("ALTER USER hr IDENTIFIED BY /* c */ \"Pw d\";", "ALTER USER hr IDENTIFIED BY /* c */ <redacted>;"),
    ("ALTER USER hr IDENTIFIED BY q'[x y]';", "ALTER USER hr IDENTIFIED BY <redacted>;"),
    ("password := q'[never closed", "password := <redacted>"),                 # unterminated: to the end
])
def test_every_oracle_way_of_writing_the_value_is_redacted(line, expected):
    """Whatever sits between the operator and the value (spaces, comments) is kept, and the whole
    value goes, in every form Oracle writes one. Afterwards SECRET finds nothing and a second pass
    changes nothing."""
    from app.contracts.readiness import SECRET, redact

    assert SECRET.search(line), line
    assert redact(line) == expected
    assert SECRET.search(redact(line)) is None
    assert redact(redact(line)) == redact(line)


CORPUS = [
    "DB_PASSWORD = secret", "db_password:secret", "x_password=>'q'", "PASSWORD := \"a b\"", "password : 1",
    "connect('postgresql://u:p@h/db')", "oracle://scott:tiger@db", "ALTER USER hr IDENTIFIED BY tiger99;",
    "CREATE DATABASE LINK l CONNECT TO hr IDENTIFIED BY \"Pa ss\" USING 'x';", "password:=x;password=>y",
    "v_password:=p_new", "a_password = 'it''s'", "the password = ", "password =;", "p_password=>v_pw)",
    "pw_password := /* x */ -- y\n N'z'", "x_password => q'(a)b)'", "password := /* unterminated",
    "IDENTIFIED BY -- c\n :p", "y_password := \"\"\"\"",
]


@pytest.mark.parametrize("text", CORPUS)
def test_redact_leaves_nothing_secret_can_see(text):
    """SECRET and redact() stay in step: after redact() the run's own check never fires, so
    credential-shaped customer text is blanked instead of crashing the run."""
    from app.contracts.readiness import SECRET, redact

    assert SECRET.search(redact(text)) is None, redact(text)


def test_a_ticket_redacts_its_incomplete_reasons_too():
    """TicketImpact.incomplete_reasons was copied as written (the only ticket text that was)."""
    from app.contracts.readiness import SECRET
    from tests.test_readiness_builder import BASE

    p = _p("p")
    sources = {**BASE, "p.sql": _proc("p", "UPDATE employees SET salary = salary * 1.1;")}
    from tests.test_readiness_builder import analyse

    parsed, graph, refs, report = analyse(sources)
    import dataclasses
    refs[p] = dataclasses.replace(refs[p], impact_complete=False, incomplete_reasons=(
        *refs[p].incomplete_reasons, "dynamic SQL: EXECUTE IMMEDIATE 'ALTER USER hr IDENTIFIED BY tiger99'"))
    (ticket,) = build_tickets_for(parsed, graph, refs, report, _outcomes(parsed, p, ["cb-02"]), {})
    text = ticket.model_dump_json()
    assert "tiger99" not in text and SECRET.search(text) is None
    assert any("<redacted>" in r for r in ticket.impact.incomplete_reasons)


def test_the_same_sql_in_a_member_and_in_the_package_initialisation_keeps_both():
    """Deduplication drops the package body's copy of a member's write, never the initialisation
    section's own write, even when the two statements are identical."""
    pkg = ("CREATE OR REPLACE PACKAGE BODY audit_pkg AS\n"
           "  PROCEDURE log_it IS\n"
           "  BEGIN\n"
           "    INSERT INTO audit_t (id, note) VALUES (1, 'x');\n"
           "  END log_it;\n"
           "BEGIN\n"
           "  INSERT INTO audit_t (id, note) VALUES (1, 'x');\n"
           "END audit_pkg;\n/\n")
    (ticket,) = _tickets_for({"t.sql": TRIGGERED, "trg.sql": TRIGGER, "pkg.sql": pkg}, "trigger:legacy.trg_audit", {}, [])
    fired = [(f.object_id, f.line) for f in ticket.impact.fired_by]
    assert ("procedure:legacy.audit_pkg.log_it", 3) in fired
    assert ("package:legacy.audit_pkg", 7) in fired                       # the initialisation write stays
    assert len(fired) == 2
