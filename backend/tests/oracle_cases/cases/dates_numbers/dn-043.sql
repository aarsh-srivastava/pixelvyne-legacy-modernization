-- id: dn-043
-- category: dates_numbers
-- title: MOD is not on the allow-list
-- why: MOD(-7, 3) is -1 in Oracle (sign of the dividend). MOD is not on the allow-list, so the product fails closed
-- why: (G3).
-- expect function:legacy.remainder_of: stop
-- finding function:legacy.remainder_of: UNKNOWN_CONSTRUCT
CREATE OR REPLACE FUNCTION remainder_of(p_a IN NUMBER, p_b IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN MOD(p_a, p_b);
END remainder_of;
/
