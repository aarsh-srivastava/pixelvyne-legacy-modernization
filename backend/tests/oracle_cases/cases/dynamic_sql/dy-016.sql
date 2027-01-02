-- id: dy-016
-- category: dynamic_sql
-- title: DBMS_SQL with bind variables in a package
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted.
-- expect package:legacy.dyn_pkg: stop
-- expect procedure:legacy.dyn_pkg.purge: stop
CREATE OR REPLACE PACKAGE dyn_pkg AS
  PROCEDURE purge(p_days IN NUMBER);
END dyn_pkg;
/
CREATE OR REPLACE PACKAGE BODY dyn_pkg AS
  PROCEDURE purge(p_days IN NUMBER) IS
    c INTEGER := DBMS_SQL.OPEN_CURSOR;
    n INTEGER;
  BEGIN
    DBMS_SQL.PARSE(c, 'DELETE FROM stage_rows WHERE loaded_at < SYSDATE - :d', DBMS_SQL.NATIVE);
    DBMS_SQL.BIND_VARIABLE(c, ':d', p_days);
    n := DBMS_SQL.EXECUTE(c);
    DBMS_SQL.CLOSE_CURSOR(c);
  END purge;
END dyn_pkg;
/
