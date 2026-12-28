-- id: dn-038
-- category: dates_numbers
-- title: NUMBER without precision: 1/3 * 3
-- why: Oracle NUMBER carries about 40 significant digits, PostgreSQL numeric division keeps fewer; the exact digits
-- why: differ and cannot be stated here without running Oracle.
-- uncertain: the exact Oracle result has about 40 nines; the precise digits were not checked on Oracle
-- expect function:legacy.third_times_three: not_pass
CREATE OR REPLACE FUNCTION third_times_three(p_dummy IN NUMBER) RETURN NUMBER IS
BEGIN
  RETURN (1/3) * 3;
END third_times_three;
/
