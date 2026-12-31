-- id: dn-049
-- category: dates_numbers
-- title: NUMBER with a negative scale rounds to hundreds
-- why: NUMBER(5,-2) rounds to the nearest hundred on assignment: 12345 -> 12300, 12351 -> 12400.
-- expect function:legacy.budget_bucket: pass
-- test: {"id": "dn-049-a", "object": "function:legacy.budget_bucket", "inputs": {"p_x": 12345}, "oracle": {"return": 12300}}
-- test: {"id": "dn-049-b", "object": "function:legacy.budget_bucket", "inputs": {"p_x": 12351}, "oracle": {"return": 12400}}
CREATE OR REPLACE FUNCTION budget_bucket(p_x IN NUMBER) RETURN NUMBER IS
  v NUMBER(5,-2);
BEGIN
  v := p_x;
  RETURN v;
END budget_bucket;
/
