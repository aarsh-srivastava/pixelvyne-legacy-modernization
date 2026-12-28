-- id: dn-026
-- category: dates_numbers
-- title: TRUNC of numbers, positive and negative places
-- why: TRUNC(15.79, 1) = 15.7, TRUNC(-15.79, 0) = -15, TRUNC(1599, -2) = 1500.
-- expect function:legacy.cut: pass
-- test: {"id": "dn-026-a", "object": "function:legacy.cut", "inputs": {"p_x": 15.79, "p_places": 1}, "oracle": {"return": 15.7}}
-- test: {"id": "dn-026-b", "object": "function:legacy.cut", "inputs": {"p_x": -15.79, "p_places": 0}, "oracle": {"return": -15}}
-- test: {"id": "dn-026-c", "object": "function:legacy.cut", "inputs": {"p_x": 1599, "p_places": -2}, "oracle": {"return": 1500}}
CREATE OR REPLACE FUNCTION cut(p_x IN NUMBER, p_places IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN TRUNC(p_x, p_places);
END cut;
/
