-- id: dn-063
-- category: dates_numbers
-- title: SUBSTR with a negative start
-- why: SUBSTR('PIXELVYNE', -4) is 'VYNE' in Oracle. SUBSTR is not on the allow-list, so the product fails closed.
-- expect function:legacy.tail4: stop
CREATE OR REPLACE FUNCTION tail4(p_s IN VARCHAR2) RETURN VARCHAR2 IS
BEGIN
  RETURN SUBSTR(p_s, -4);
END tail4;
/
