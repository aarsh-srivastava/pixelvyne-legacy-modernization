-- id: dn-035
-- category: dates_numbers
-- title: NVL with a string default for a number
-- why: NVL(number, '0') converts the second argument to the first argument's type: NULL gives the number 0.
-- expect function:legacy.qty_or_zero: pass
-- test: {"id": "dn-035-a", "object": "function:legacy.qty_or_zero", "inputs": {"p_q": null}, "oracle": {"return": 1}}
-- test: {"id": "dn-035-b", "object": "function:legacy.qty_or_zero", "inputs": {"p_q": 4}, "oracle": {"return": 5}}
CREATE OR REPLACE FUNCTION qty_or_zero(p_q IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN NVL(p_q, '0') + 1;
END qty_or_zero;
/
