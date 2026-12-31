-- id: co-011
-- category: collections
-- title: DELETE of an element and EXISTS
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.after_delete: stop
CREATE OR REPLACE FUNCTION after_delete(p_dummy IN NUMBER) RETURN NUMBER IS
  TYPE num_map IS TABLE OF NUMBER INDEX BY PLS_INTEGER;
  m num_map;
BEGIN
  m(1) := 1;
  m(2) := 2;
  m.DELETE(1);
  IF m.EXISTS(1) THEN
    RETURN -1;
  END IF;
  RETURN m.COUNT;
END after_delete;
/
