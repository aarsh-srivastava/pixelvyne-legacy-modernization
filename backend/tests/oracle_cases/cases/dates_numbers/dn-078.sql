-- id: dn-078
-- category: dates_numbers
-- title: A PLS_INTEGER return type rounds the returned value
-- why: RETURN p_a / 2 from a function RETURN PLS_INTEGER converts 3.5 to the return type, which rounds to 4.
-- expect function:legacy.half_ret: pass
-- test: {"id": "dn-078-a", "object": "function:legacy.half_ret", "inputs": {"p_a": 7}, "oracle": {"return": 4}}
CREATE OR REPLACE FUNCTION half_ret(p_a IN NUMBER) RETURN PLS_INTEGER IS
BEGIN
  RETURN p_a / 2;
END half_ret;
/
