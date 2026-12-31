-- id: co-009
-- category: collections
-- title: Collection of records
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted.
-- expect function:legacy.rec_list_total: stop
CREATE OR REPLACE FUNCTION rec_list_total(p_dummy IN NUMBER) RETURN NUMBER IS
  TYPE line_t IS RECORD (qty NUMBER, price NUMBER);
  TYPE lines_t IS TABLE OF line_t INDEX BY PLS_INTEGER;
  l lines_t;
  v NUMBER := 0;
BEGIN
  l(1).qty := 2;
  l(1).price := 10;
  l(2).qty := 1;
  l(2).price := 5;
  FOR i IN 1 .. l.COUNT LOOP
    v := v + l(i).qty * l(i).price;
  END LOOP;
  RETURN v;
END rec_list_total;
/
