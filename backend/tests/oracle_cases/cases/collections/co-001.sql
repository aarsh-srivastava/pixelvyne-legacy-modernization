-- id: co-001
-- category: collections
-- title: Associative array indexed by PLS_INTEGER
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.sum_squares: stop
-- route function:legacy.sum_squares: gemini
CREATE OR REPLACE FUNCTION sum_squares(p_n IN NUMBER) RETURN NUMBER IS
  TYPE num_map IS TABLE OF NUMBER INDEX BY PLS_INTEGER;
  m num_map;
  v NUMBER := 0;
BEGIN
  FOR i IN 1 .. p_n LOOP
    m(i) := i * i;
  END LOOP;
  FOR i IN 1 .. p_n LOOP
    v := v + m(i);
  END LOOP;
  RETURN v;
END sum_squares;
/
