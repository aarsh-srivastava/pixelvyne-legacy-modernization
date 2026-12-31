-- id: hi-007
-- category: hierarchical
-- title: CONNECT BY LEVEL row generator
-- why: CONNECT BY has no deterministic rule (Gemini route); with Gemini off it is not converted. CONNECT BY LEVEL
-- why: <= n FROM dual generates n rows.
-- expect function:legacy.sum_to_n: stop
CREATE OR REPLACE FUNCTION sum_to_n(p_n IN NUMBER) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT SUM(LEVEL) INTO v FROM dual CONNECT BY LEVEL <= p_n;
  RETURN v;
END sum_to_n;
/
