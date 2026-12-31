-- id: dn-038
-- category: dates_numbers
-- title: NUMBER division keeps at least 38 significant digits
-- why: Oracle NUMBER keeps at least 38 significant digits, so (1/3) * 3 differs from 1 by less than 1e-37 and is
-- why: above 0.999999999999999999999999999999 (30 nines): 'precise'. PostgreSQL's numeric division keeps about 20
-- why: digits.
-- expect function:legacy.third_precision: pass
-- test: {"id": "dn-038-a", "object": "function:legacy.third_precision", "inputs": {"p_one": 1}, "oracle": {"return": "precise"}}
CREATE OR REPLACE FUNCTION third_precision(p_one IN NUMBER) RETURN VARCHAR2 IS
BEGIN
  IF (p_one / 3) * 3 > 0.999999999999999999999999999999 THEN
    RETURN 'precise';
  END IF;
  RETURN 'coarse';
END third_precision;
/
