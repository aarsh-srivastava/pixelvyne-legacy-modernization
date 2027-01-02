-- id: dn-020
-- category: dates_numbers
-- title: NUMBER(5,2) variable rounds on assignment
-- why: Assigning to NUMBER(5,2) rounds to 2 decimals, half away from zero: 3.14159 -> 3.14, 2.675 -> 2.68 (Oracle
-- why: NUMBER is decimal, so 2.675 is exact).
-- expect function:legacy.to_cents: pass
-- test: {"id": "dn-020-a", "object": "function:legacy.to_cents", "inputs": {"p_x": 3.14159}, "oracle": {"return": 3.14}}
-- test: {"id": "dn-020-b", "object": "function:legacy.to_cents", "inputs": {"p_x": 2.675}, "oracle": {"return": 2.68}}
-- test: {"id": "dn-020-c", "object": "function:legacy.to_cents", "inputs": {"p_x": -2.675}, "oracle": {"return": -2.68}}
CREATE OR REPLACE FUNCTION to_cents(p_x IN NUMBER) RETURN NUMBER IS
  v NUMBER(5,2);
BEGIN
  v := p_x;
  RETURN v;
END to_cents;
/
