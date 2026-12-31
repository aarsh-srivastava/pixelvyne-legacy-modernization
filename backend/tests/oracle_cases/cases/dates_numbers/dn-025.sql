-- id: dn-025
-- category: dates_numbers
-- title: ROUND to tens and hundreds (negative places)
-- why: ROUND(1250, -2) = 1300 and ROUND(1249, -2) = 1200; ROUND(-1250, -2) = -1300.
-- expect function:legacy.to_hundreds: pass
-- test: {"id": "dn-025-a", "object": "function:legacy.to_hundreds", "inputs": {"p_x": 1250}, "oracle": {"return": 1300}}
-- test: {"id": "dn-025-b", "object": "function:legacy.to_hundreds", "inputs": {"p_x": 1249}, "oracle": {"return": 1200}}
-- test: {"id": "dn-025-c", "object": "function:legacy.to_hundreds", "inputs": {"p_x": -1250}, "oracle": {"return": -1300}}
CREATE OR REPLACE FUNCTION to_hundreds(p_x IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN ROUND(p_x, -2);
END to_hundreds;
/
