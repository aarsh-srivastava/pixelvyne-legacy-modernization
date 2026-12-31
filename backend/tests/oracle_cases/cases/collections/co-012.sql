-- id: co-012
-- category: collections
-- title: Schema-level nested table type used in TABLE()
-- why: Collections and bulk operations have no rule (Gemini route); with Gemini off they are not converted. CREATE
-- why: TYPE is not an object kind the product discovers; the function using it must not be converted.
-- uncertain: CREATE TYPE is not reported as an object at all; whether that counts as a silent drop is a product question
-- expect function:legacy.sum_of_list: stop
CREATE OR REPLACE TYPE num_list AS TABLE OF NUMBER;
/
CREATE OR REPLACE FUNCTION sum_of_list(p_list IN num_list) RETURN NUMBER IS
  v NUMBER;
BEGIN
  SELECT SUM(COLUMN_VALUE) INTO v FROM TABLE(p_list);
  RETURN v;
END sum_of_list;
/
