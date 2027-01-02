-- id: ex-010
-- category: exceptions
-- title: SQLCODE inside WHEN OTHERS
-- why: SQLCODE is the Oracle error number: -1476 for a division by zero. PostgreSQL's SQLSTATE is '22012'.
-- why: PixelVyne has no rule for it yet and says so: a coverage gap, stopped like every other missing rule.
-- expect function:legacy.error_number: stop
-- test: {"id": "ex-010-a", "object": "function:legacy.error_number", "inputs": {"p_b": 0}, "oracle": {"return": -1476}}
-- test: {"id": "ex-010-b", "object": "function:legacy.error_number", "inputs": {"p_b": 2}, "oracle": {"return": 0}}
CREATE OR REPLACE FUNCTION error_number(p_b IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  v := 1 / p_b;
  RETURN 0;
EXCEPTION
  WHEN OTHERS THEN
    RETURN SQLCODE;
END error_number;
/
