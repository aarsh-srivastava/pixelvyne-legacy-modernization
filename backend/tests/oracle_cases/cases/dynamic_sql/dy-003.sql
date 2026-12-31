-- id: dy-003
-- category: dynamic_sql
-- title: EXECUTE IMMEDIATE ... INTO
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted.
-- expect function:legacy.count_rows_of: stop
CREATE OR REPLACE FUNCTION count_rows_of(p_table IN VARCHAR2) RETURN NUMBER IS
  v NUMBER;
BEGIN
  EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM ' || p_table INTO v;
  RETURN v;
END count_rows_of;
/
