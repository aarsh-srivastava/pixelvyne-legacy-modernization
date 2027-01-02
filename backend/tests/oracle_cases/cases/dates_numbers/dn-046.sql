-- id: dn-046
-- category: dates_numbers
-- title: TO_CHAR of a date with a format
-- why: TO_CHAR(date, 'YYYY-MM') is not on the allow-list; the product fails closed.
-- expect function:legacy.period_key: stop
CREATE OR REPLACE FUNCTION period_key(p_d IN DATE) RETURN VARCHAR2 IS
BEGIN
  RETURN TO_CHAR(p_d, 'YYYY-MM');
END period_key;
/
