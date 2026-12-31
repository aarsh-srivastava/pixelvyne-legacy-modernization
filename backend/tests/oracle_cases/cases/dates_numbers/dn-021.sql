-- id: dn-021
-- category: dates_numbers
-- title: NUMBER(3) overflow raises a value error
-- why: 999.5 rounds to 1000, which does not fit NUMBER(3): Oracle raises ORA-06502 (numeric or value error: number
-- why: precision too large).
-- expect function:legacy.small_qty: pass
-- test: {"id": "dn-021-a", "object": "function:legacy.small_qty", "inputs": {"p_x": 999.4}, "oracle": {"return": 999}}
-- test: {"id": "dn-021-b", "object": "function:legacy.small_qty", "inputs": {"p_x": 999.5}, "oracle": {"error": {"code": "ORA-06502"}}}
CREATE OR REPLACE FUNCTION small_qty(p_x IN NUMBER) RETURN NUMBER IS
  v NUMBER(3);
BEGIN
  v := p_x;
  RETURN v;
END small_qty;
/
