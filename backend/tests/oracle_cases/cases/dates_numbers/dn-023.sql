-- id: dn-023
-- category: dates_numbers
-- title: INTEGER parameters divide as NUMBER
-- why: INTEGER is NUMBER(38) in Oracle, so p_a / p_b is a decimal division: 7 / 2 = 3.5 returned as NUMBER.
-- expect function:legacy.ratio: pass
-- test: {"id": "dn-023-a", "object": "function:legacy.ratio", "inputs": {"p_a": 7, "p_b": 2}, "oracle": {"return": 3.5}}
-- test: {"id": "dn-023-b", "object": "function:legacy.ratio", "inputs": {"p_a": 1, "p_b": 4}, "oracle": {"return": 0.25}}
CREATE OR REPLACE FUNCTION ratio(p_a IN INTEGER, p_b IN INTEGER) RETURN NUMBER IS
BEGIN
  RETURN p_a / p_b;
END ratio;
/
