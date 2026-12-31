-- id: ex-020
-- category: exceptions
-- title: An error raised inside a handler escapes
-- why: The ZERO_DIVIDE handler itself raises NO_DATA_FOUND; handlers of the same block do not catch it, so the
-- why: caller gets ORA-01403.
-- expect function:legacy.handler_fails: pass
-- test: {"id": "ex-020-a", "object": "function:legacy.handler_fails", "inputs": {"p_b": 0}, "oracle": {"error": {"code": "ORA-01403"}}}
CREATE OR REPLACE FUNCTION handler_fails(p_b IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  v := 1 / p_b;
  RETURN v;
EXCEPTION
  WHEN ZERO_DIVIDE THEN
    RAISE NO_DATA_FOUND;
  WHEN NO_DATA_FOUND THEN
    RETURN -99;
END handler_fails;
/
