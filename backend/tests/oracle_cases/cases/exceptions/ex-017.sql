-- id: ex-017
-- category: exceptions
-- title: A non-numeric string assigned to NUMBER raises VALUE_ERROR in PL/SQL
-- why: In PL/SQL (not SQL) the failed conversion of 'abc' to NUMBER raises VALUE_ERROR (ORA-06502 character to
-- why: number conversion error), so the VALUE_ERROR handler returns -1. PixelVyne has no rule for it yet and says
-- why: so: a coverage gap, stopped like every other missing rule.
-- expect function:legacy.parse_or_minus1: stop
-- test: {"id": "ex-017-a", "object": "function:legacy.parse_or_minus1", "inputs": {"p_s": "abc"}, "oracle": {"return": -1}}
-- test: {"id": "ex-017-b", "object": "function:legacy.parse_or_minus1", "inputs": {"p_s": "12"}, "oracle": {"return": 12}}
CREATE OR REPLACE FUNCTION parse_or_minus1(p_s IN VARCHAR2) RETURN NUMBER IS
  v NUMBER;
BEGIN
  v := p_s;
  RETURN v;
EXCEPTION
  WHEN VALUE_ERROR THEN
    RETURN -1;
END parse_or_minus1;
/
