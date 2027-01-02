-- id: dn-064
-- category: dates_numbers
-- title: TO_NUMBER of a string
-- why: TO_NUMBER is not on the allow-list; the product fails closed.
-- expect function:legacy.as_number: stop
CREATE OR REPLACE FUNCTION as_number(p_s IN VARCHAR2) RETURN NUMBER IS
BEGIN
  RETURN TO_NUMBER(p_s);
END as_number;
/
