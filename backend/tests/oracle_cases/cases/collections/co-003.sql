-- id: co-003
-- category: collections
-- title: Nested table with EXTEND
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.nt_count: stop
CREATE OR REPLACE FUNCTION nt_count(p_n IN NUMBER) RETURN NUMBER IS
  TYPE id_list IS TABLE OF NUMBER;
  ids id_list := id_list();
BEGIN
  FOR i IN 1 .. p_n LOOP
    ids.EXTEND;
    ids(ids.LAST) := i;
  END LOOP;
  RETURN ids.COUNT;
END nt_count;
/
