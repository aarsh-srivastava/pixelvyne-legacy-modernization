"""Decision 3, the %TYPE half: the parser keeps a parameter's anchor as declared, and the
generator reads it from the IR instead of searching the source."""

from __future__ import annotations

from app.parsers.oracle_parser import parse_sources
from app.validation import generic
from tests.test_pipeline_engine import SAMPLE

SRC = ("CREATE OR REPLACE PROCEDURE p (p_sal IN employees.base_salary%TYPE, p_id legacy.employees.emp_id % TYPE,\n"
       "  p_x OUT NUMBER(10,2), p_r employees%ROWTYPE, p_d DATE DEFAULT SYSDATE) IS\nBEGIN\n  NULL;\nEND p;\n/\n")


def _p():
    objects = parse_sources({**SAMPLE, "p.sql": SRC})
    return objects, next(o for o in objects if o.name == "p")


def test_anchored_parameter_types_are_kept_whole():
    _, p = _p()
    assert [(q.name, q.oracle_type, q.mode.value) for q in p.params] == [
        ("p_sal", "EMPLOYEES.BASE_SALARY%TYPE", "in"), ("p_id", "LEGACY.EMPLOYEES.EMP_ID%TYPE", "in"),
        ("p_x", "NUMBER(10,2)", "out"), ("p_r", "EMPLOYEES%ROWTYPE", "in"), ("p_d", "DATE", "in")]
    assert p.params[4].default_expr == "SYSDATE"


def test_the_generator_reads_the_anchor_from_the_ir_not_the_source():
    objects, p = _p()
    columns = generic.columns_of(objects)
    blind = p.model_copy(update={"source_code": "-- the source no longer says anything"})
    assert generic.param_type(blind, p.params[0], columns).upper().startswith("NUMBER")
    assert generic.param_type(blind, p.params[1], columns).upper().startswith("NUMBER")
    assert generic.param_type(blind, p.params[3], columns) == "EMPLOYEES%ROWTYPE"   # a row type: not a column


def test_the_sample_parses_exactly_as_before():
    """The sample has %TYPE only on local variables: no parameter type in it changes."""
    for obj in parse_sources(SAMPLE):
        for param in obj.params:
            assert "%" not in param.oracle_type and "." not in param.oracle_type
