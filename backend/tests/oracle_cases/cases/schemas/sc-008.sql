-- id: sc-008
-- category: schemas
-- title: A PUBLIC synonym style reference
-- why: dual_rates is not uploaded anywhere; in Oracle it might be a PUBLIC synonym. Never guessed: stop.
-- expect function:legacy.rate_lookup: stop
-- blocked: function:legacy.rate_lookup
CREATE OR REPLACE FUNCTION rate_lookup(p_code IN VARCHAR2) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT rate INTO v FROM dual_rates WHERE code = p_code;
  RETURN v;
END;
/
