-- id: co-015
-- category: collections
-- title: TRIM on a VARRAY
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.trimmed: stop
CREATE OR REPLACE FUNCTION trimmed(p_dummy IN NUMBER) RETURN NUMBER IS
  TYPE v5 IS VARRAY(5) OF NUMBER;
  v v5 := v5(1, 2, 3);
BEGIN
  v.TRIM;
  RETURN v.COUNT;
END trimmed;
/
