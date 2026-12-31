-- id: ex-018
-- category: exceptions
-- title: RAISE of a predefined exception
-- why: RAISE NO_DATA_FOUND for a negative input reaches the caller as ORA-01403.
-- expect function:legacy.positive_only: pass
-- test: {"id": "ex-018-a", "object": "function:legacy.positive_only", "inputs": {"p_n": -1}, "oracle": {"error": {"code": "ORA-01403"}}}
-- test: {"id": "ex-018-b", "object": "function:legacy.positive_only", "inputs": {"p_n": 4}, "oracle": {"return": 4}}
CREATE OR REPLACE FUNCTION positive_only(p_n IN NUMBER) RETURN NUMBER IS
BEGIN
  IF p_n < 0 THEN
    RAISE NO_DATA_FOUND;
  END IF;
  RETURN p_n;
END positive_only;
/
