-- id: ex-003
-- category: exceptions
-- title: WHEN ZERO_DIVIDE
-- why: Division by zero raises ZERO_DIVIDE; the handler returns NULL.
-- expect function:legacy.safe_ratio: pass
-- test: {"id": "ex-003-a", "object": "function:legacy.safe_ratio", "inputs": {"p_a": 1, "p_b": 0}, "oracle": {"return": null}}
-- test: {"id": "ex-003-b", "object": "function:legacy.safe_ratio", "inputs": {"p_a": 1, "p_b": 8}, "oracle": {"return": 0.125}}
CREATE OR REPLACE FUNCTION safe_ratio(p_a IN NUMBER, p_b IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_a / p_b;
EXCEPTION
  WHEN ZERO_DIVIDE THEN
    RETURN NULL;
END safe_ratio;
/
