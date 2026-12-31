-- id: co-002
-- category: collections
-- title: Associative array indexed by VARCHAR2
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted. String
-- why: keys iterate in sort order (FIRST/NEXT), which depends on the NLS sort.
-- expect function:legacy.first_key: stop
CREATE OR REPLACE FUNCTION first_key(p_dummy IN NUMBER) RETURN VARCHAR2 IS
  TYPE rate_map IS TABLE OF NUMBER INDEX BY VARCHAR2(10);
  m rate_map;
BEGIN
  m('beta') := 2;
  m('Alpha') := 1;
  RETURN m.FIRST;
END first_key;
/
