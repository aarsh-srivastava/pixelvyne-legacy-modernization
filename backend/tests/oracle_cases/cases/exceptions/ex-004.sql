-- id: ex-004
-- category: exceptions
-- title: WHEN OTHERS swallows every error
-- why: WHEN OTHERS THEN RETURN 0 hides any error: division by zero gives 0.
-- expect function:legacy.ratio_or_zero: pass
-- test: {"id": "ex-004-a", "object": "function:legacy.ratio_or_zero", "inputs": {"p_a": 3, "p_b": 0}, "oracle": {"return": 0}}
CREATE OR REPLACE FUNCTION ratio_or_zero(p_a IN NUMBER, p_b IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_a / p_b;
EXCEPTION
  WHEN OTHERS THEN
    RETURN 0;
END ratio_or_zero;
/
