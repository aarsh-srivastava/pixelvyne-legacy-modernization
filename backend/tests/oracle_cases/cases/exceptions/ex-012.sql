-- id: ex-012
-- category: exceptions
-- title: An error in the declarations is not handled by the same block
-- why: v NUMBER(2) := p_x raises VALUE_ERROR while the declarations are elaborated; the block's own handler does
-- why: not catch it, so the caller gets ORA-06502 for 100. For 5 the function returns 5. PixelVyne has no rule for
-- why: it yet and says so: a coverage gap, stopped like every other missing rule.
-- expect function:legacy.two_digits: stop
-- test: {"id": "ex-012-a", "object": "function:legacy.two_digits", "inputs": {"p_x": 100}, "oracle": {"error": {"code": "ORA-06502"}}}
-- test: {"id": "ex-012-b", "object": "function:legacy.two_digits", "inputs": {"p_x": 5}, "oracle": {"return": 5}}
CREATE OR REPLACE FUNCTION two_digits(p_x IN NUMBER) RETURN NUMBER IS
  v NUMBER(2) := p_x;
BEGIN
  RETURN v;
EXCEPTION
  WHEN VALUE_ERROR THEN
    RETURN -1;
END two_digits;
/
