-- id: rt-008
-- category: routines
-- title: Numeric FOR loop sum
-- why: FOR i IN 1 .. p_n adds 1 + 2 + ... + n: 10 gives 55; for n = 0 the loop does not run and 0 is returned.
-- expect function:legacy.triangle: pass
-- test: {"id": "rt-008-a", "object": "function:legacy.triangle", "inputs": {"p_n": 10}, "oracle": {"return": 55}}
-- test: {"id": "rt-008-b", "object": "function:legacy.triangle", "inputs": {"p_n": 0}, "oracle": {"return": 0}}
CREATE OR REPLACE FUNCTION triangle(p_n IN NUMBER) RETURN NUMBER IS
  v_total NUMBER := 0;
BEGIN
  FOR i IN 1 .. p_n LOOP
    v_total := v_total + i;
  END LOOP;
  RETURN v_total;
END triangle;
/
