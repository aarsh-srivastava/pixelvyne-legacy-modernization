-- id: dn-024
-- category: dates_numbers
-- title: ROUND of numbers rounds half away from zero
-- why: ROUND on NUMBER rounds half away from zero: ROUND(2.5) = 3, ROUND(-2.5) = -3, ROUND(1.005, 2) = 1.01.
-- expect function:legacy.round2: pass
-- test: {"id": "dn-024-a", "object": "function:legacy.round2", "inputs": {"p_x": 2.5, "p_places": 0}, "oracle": {"return": 3}}
-- test: {"id": "dn-024-b", "object": "function:legacy.round2", "inputs": {"p_x": -2.5, "p_places": 0}, "oracle": {"return": -3}}
-- test: {"id": "dn-024-c", "object": "function:legacy.round2", "inputs": {"p_x": 1.005, "p_places": 2}, "oracle": {"return": 1.01}}
CREATE OR REPLACE FUNCTION round2(p_x IN NUMBER, p_places IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN ROUND(p_x, p_places);
END round2;
/
