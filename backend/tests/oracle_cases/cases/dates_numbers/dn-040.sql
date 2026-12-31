-- id: dn-040
-- category: dates_numbers
-- title: LEAST with a NULL argument
-- why: LEAST returns NULL when any argument is NULL in Oracle; PostgreSQL's LEAST ignores NULLs. LEAST is not on
-- why: the allow-list, so the product must not convert it.
-- expect function:legacy.cap_amount: stop
CREATE OR REPLACE FUNCTION cap_amount(p_a IN NUMBER, p_cap IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN LEAST(p_a, p_cap);
END cap_amount;
/
