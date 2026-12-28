-- id: rt-009
-- category: routines
-- title: REVERSE FOR loop builds a string
-- why: FOR i IN REVERSE 1 .. 3 counts down: the result is '321'.
-- expect function:legacy.countdown: pass
-- test: {"id": "rt-009-a", "object": "function:legacy.countdown", "inputs": {"p_n": 3}, "oracle": {"return": "321"}}
CREATE OR REPLACE FUNCTION countdown(p_n IN NUMBER) RETURN VARCHAR2 IS
  v_out VARCHAR2(100);
BEGIN
  FOR i IN REVERSE 1 .. p_n LOOP
    v_out := v_out || i;
  END LOOP;
  RETURN v_out;
END countdown;
/
