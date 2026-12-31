-- id: dn-054
-- category: dates_numbers
-- title: Division by zero raises ZERO_DIVIDE
-- why: p_a / 0 raises ORA-01476 (divisor is equal to zero).
-- expect function:legacy.per_unit: pass
-- test: {"id": "dn-054-a", "object": "function:legacy.per_unit", "inputs": {"p_a": 10, "p_b": 0}, "oracle": {"error": {"code": "ORA-01476"}}}
-- test: {"id": "dn-054-b", "object": "function:legacy.per_unit", "inputs": {"p_a": 10, "p_b": 4}, "oracle": {"return": 2.5}}
CREATE OR REPLACE FUNCTION per_unit(p_a IN NUMBER, p_b IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p_a / p_b;
END per_unit;
/
