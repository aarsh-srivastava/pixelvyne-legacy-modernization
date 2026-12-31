-- id: dy-006
-- category: dynamic_sql
-- title: DBMS_SQL parse and execute
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted.
-- expect function:legacy.dbms_sql_count: stop
CREATE OR REPLACE FUNCTION dbms_sql_count(p_dummy IN NUMBER) RETURN NUMBER IS
  c INTEGER;
  n INTEGER;
BEGIN
  c := DBMS_SQL.OPEN_CURSOR;
  DBMS_SQL.PARSE(c, 'DELETE FROM stage_rows', DBMS_SQL.NATIVE);
  n := DBMS_SQL.EXECUTE(c);
  DBMS_SQL.CLOSE_CURSOR(c);
  RETURN n;
END dbms_sql_count;
/
