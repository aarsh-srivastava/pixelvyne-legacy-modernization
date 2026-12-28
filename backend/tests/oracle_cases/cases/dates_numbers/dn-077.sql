-- id: dn-077
-- category: dates_numbers
-- title: BINARY_INTEGER variable rounds on assignment
-- why: BINARY_INTEGER is the same type as PLS_INTEGER: assigning 7/2 rounds to 4.
-- expect function:legacy.half_bin: pass
-- test: {"id": "dn-077-a", "object": "function:legacy.half_bin", "inputs": {"p_a": 7}, "oracle": {"return": 4}}
CREATE OR REPLACE FUNCTION half_bin(p_a IN NUMBER) RETURN NUMBER IS
  v BINARY_INTEGER;
BEGIN
  v := p_a / 2;
  RETURN v;
END half_bin;
/
