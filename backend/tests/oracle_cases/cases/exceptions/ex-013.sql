-- id: ex-013
-- category: exceptions
-- title: Handler inside a loop lets the loop continue
-- why: For i = -2 .. 2, 10 / i fails only at i = 0; the inner handler counts the failure and the loop goes on: 4
-- why: successes.
-- expect function:legacy.count_ok: pass
-- test: {"id": "ex-013-a", "object": "function:legacy.count_ok", "inputs": {"p_dummy": 0}, "oracle": {"return": 4}}
CREATE OR REPLACE FUNCTION count_ok(p_dummy IN NUMBER) RETURN NUMBER IS
  v_ok NUMBER := 0;
  v    NUMBER;
BEGIN
  FOR i IN -2 .. 2 LOOP
    BEGIN
      v := 10 / i;
      v_ok := v_ok + 1;
    EXCEPTION
      WHEN ZERO_DIVIDE THEN
        NULL;
    END;
  END LOOP;
  RETURN v_ok;
END count_ok;
/
