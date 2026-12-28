-- id: dn-045
-- category: dates_numbers
-- title: TO_DATE with an explicit format
-- why: TO_DATE is not on the allow-list (format models have no tested rule), so the product fails closed.
-- expect function:legacy.parse_day: stop
CREATE OR REPLACE FUNCTION parse_day(p_s IN VARCHAR2) RETURN DATE IS
BEGIN
  RETURN TO_DATE(p_s, 'DD-MM-YYYY');
END parse_day;
/
