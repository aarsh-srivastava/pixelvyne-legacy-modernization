-- id: co-014
-- category: collections
-- title: MULTISET UNION of nested tables
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.union_count: stop
CREATE OR REPLACE FUNCTION union_count(p_dummy IN NUMBER) RETURN NUMBER IS
  TYPE nl IS TABLE OF NUMBER;
  a nl := nl(1, 2);
  b nl := nl(2, 3);
  c nl;
BEGIN
  c := a MULTISET UNION DISTINCT b;
  RETURN c.COUNT;
END union_count;
/
