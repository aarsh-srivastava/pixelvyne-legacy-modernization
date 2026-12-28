-- id: rt-012
-- category: routines
-- title: Recursive function
-- why: fact(5) = 120 and fact(0) = 1.
-- expect function:legacy.fact: pass
-- test: {"id": "rt-012-a", "object": "function:legacy.fact", "inputs": {"p_n": 5}, "oracle": {"return": 120}}
-- test: {"id": "rt-012-b", "object": "function:legacy.fact", "inputs": {"p_n": 0}, "oracle": {"return": 1}}
CREATE OR REPLACE FUNCTION fact(p_n IN NUMBER) RETURN NUMBER IS
BEGIN
  IF p_n <= 1 THEN
    RETURN 1;
  END IF;
  RETURN p_n * fact(p_n - 1);
END fact;
/
