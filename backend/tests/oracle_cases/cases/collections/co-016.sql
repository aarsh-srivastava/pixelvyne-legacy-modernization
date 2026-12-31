-- id: co-016
-- category: collections
-- title: Reading an element that does not exist
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted. Oracle
-- why: raises NO_DATA_FOUND for a missing index of an associative array, and SUBSCRIPT_BEYOND_COUNT for a nested
-- why: table.
-- expect function:legacy.missing_elem: stop
CREATE OR REPLACE FUNCTION missing_elem(p_i IN NUMBER) RETURN NUMBER IS
  TYPE num_map IS TABLE OF NUMBER INDEX BY PLS_INTEGER;
  m num_map;
BEGIN
  m(1) := 10;
  RETURN m(p_i);
END missing_elem;
/
