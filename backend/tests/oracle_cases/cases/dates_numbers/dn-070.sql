-- id: dn-070
-- category: dates_numbers
-- title: Rounding money with ROUND(x, 2) on a product of decimals
-- why: ROUND(19.99 * 0.075, 2): 19.99 * 0.075 = 1.49925 exactly (decimal), which rounds to 1.50.
-- expect function:legacy.sales_tax: pass
-- test: {"id": "dn-070-a", "object": "function:legacy.sales_tax", "inputs": {"p_amount": 19.99}, "oracle": {"return": 1.5}}
CREATE OR REPLACE FUNCTION sales_tax(p_amount IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN ROUND(p_amount * 0.075, 2);
END sales_tax;
/
