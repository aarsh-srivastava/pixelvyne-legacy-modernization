-- id: rt-010
-- category: routines
-- title: Basic LOOP with EXIT WHEN
-- why: Doubling from 1 until the value exceeds p_limit: for 100 the loop stops at 128.
-- expect function:legacy.next_power_of_two: pass
-- test: {"id": "rt-010-a", "object": "function:legacy.next_power_of_two", "inputs": {"p_limit": 100}, "oracle": {"return": 128}}
CREATE OR REPLACE FUNCTION next_power_of_two(p_limit IN NUMBER) RETURN NUMBER IS
  v NUMBER := 1;
BEGIN
  LOOP
    EXIT WHEN v > p_limit;
    v := v * 2;
  END LOOP;
  RETURN v;
END next_power_of_two;
/
