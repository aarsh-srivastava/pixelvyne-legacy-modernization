-- id: dn-076
-- category: dates_numbers
-- title: INTEGER variable rounds on assignment
-- why: INTEGER is NUMBER(38): assigning 7/2 rounds to 4, -7/2 to -4.
-- expect function:legacy.half_int: pass
-- test: {"id": "dn-076-a", "object": "function:legacy.half_int", "inputs": {"p_a": 7}, "oracle": {"return": 4}}
-- test: {"id": "dn-076-b", "object": "function:legacy.half_int", "inputs": {"p_a": -7}, "oracle": {"return": -4}}
CREATE OR REPLACE FUNCTION half_int(p_a IN NUMBER) RETURN NUMBER IS
  v INTEGER;
BEGIN
  v := p_a / 2;
  RETURN v;
END half_int;
/
