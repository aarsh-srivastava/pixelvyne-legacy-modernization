-- id: co-013
-- category: collections
-- title: Collection passed as a parameter between members
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect package:legacy.batch_pkg: stop
-- expect function:legacy.batch_pkg.total: stop
-- expect function:legacy.batch_pkg.demo: stop
CREATE OR REPLACE PACKAGE batch_pkg AS
  TYPE amounts_t IS TABLE OF NUMBER INDEX BY PLS_INTEGER;
  FUNCTION total(p_a IN amounts_t) RETURN NUMBER;
  FUNCTION demo RETURN NUMBER;
END batch_pkg;
/
CREATE OR REPLACE PACKAGE BODY batch_pkg AS
  FUNCTION total(p_a IN amounts_t) RETURN NUMBER IS
    v NUMBER := 0;
  BEGIN
    FOR i IN 1 .. p_a.COUNT LOOP
      v := v + p_a(i);
    END LOOP;
    RETURN v;
  END total;
  FUNCTION demo RETURN NUMBER IS
    a amounts_t;
  BEGIN
    a(1) := 5;
    a(2) := 7;
    RETURN total(a);
  END demo;
END batch_pkg;
/
