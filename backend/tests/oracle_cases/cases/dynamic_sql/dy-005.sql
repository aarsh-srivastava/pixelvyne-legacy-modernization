-- id: dy-005
-- category: dynamic_sql
-- title: OPEN FOR a query string
-- why: Dynamic SQL is a D5 review feature: what it runs is only known at run time, so it is never converted. OPEN
-- why: rc FOR v_sql runs SQL given as text.
-- expect function:legacy.open_dynamic: stop
CREATE OR REPLACE FUNCTION open_dynamic(p_where IN VARCHAR2) RETURN SYS_REFCURSOR IS
  rc    SYS_REFCURSOR;
  v_sql VARCHAR2(400);
BEGIN
  v_sql := 'SELECT ename FROM emp WHERE ' || p_where;
  OPEN rc FOR v_sql;
  RETURN rc;
END open_dynamic;
/
