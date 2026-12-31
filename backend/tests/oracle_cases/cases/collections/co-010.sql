-- id: co-010
-- category: collections
-- title: Sparse associative array walked with FIRST / NEXT
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.sparse_sum: stop
CREATE OR REPLACE FUNCTION sparse_sum(p_dummy IN NUMBER) RETURN NUMBER IS
  TYPE num_map IS TABLE OF NUMBER INDEX BY PLS_INTEGER;
  m num_map;
  i PLS_INTEGER;
  v NUMBER := 0;
BEGIN
  m(10) := 1;
  m(-5) := 2;
  m(300) := 3;
  i := m.FIRST;
  WHILE i IS NOT NULL LOOP
    v := v + m(i);
    i := m.NEXT(i);
  END LOOP;
  RETURN v;
END sparse_sum;
/
