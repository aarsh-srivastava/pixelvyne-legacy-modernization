-- id: dn-060
-- category: dates_numbers
-- title: EXTRACT of the year
-- why: EXTRACT(YEAR FROM date) is standard SQL; it is not on the product's allow-list, so the product fails closed.
-- expect function:legacy.year_of: stop
CREATE OR REPLACE FUNCTION year_of(p_d IN DATE) RETURN NUMBER IS
BEGIN
  RETURN EXTRACT(YEAR FROM p_d);
END year_of;
/
